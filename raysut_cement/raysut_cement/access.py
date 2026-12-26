# Copyright (c) 2026, sammish and contributors
# For license information, please see license.txt

"""Who sees what: the Attendance Manager and Attendance HR roles, and the Missed Punch workflow.

Attendance Manager (the people who look after the clocks at each site): dashboard, reports,
attendance and punches, and adding a missing punch, for their own company / site only.
Attendance HR: the same, and the final approval of missed punch requests for their company.

A user's company and site come from their User Permissions on Company and Branch. Employee already
carries both fields; Attendance, Employee Checkin, Missed Punch Request and Leave Application are
limited here through the employee they belong to. setup() runs after every migrate.
"""

import frappe
from frappe.permissions import add_permission, update_permission_property

MANAGER = "Attendance Manager"
HR = "Attendance HR"
UNRESTRICTED = {"System Manager", "Administrator", "HR Manager"}

# doctype -> rights; both roles get these
COMMON = {
	"Employee": ("read", "report"),
	"Employee Checkin": ("read", "write", "create", "report", "export"),
	"Attendance": ("read", "report", "export", "print"),
	"Leave Application": ("read", "report"),
	"Shift Type": ("read",),
	"Shift Assignment": ("read", "report"),
	"Holiday List": ("read",),
	"Company": ("read",),
	"Branch": ("read",),
	"Department": ("read",),
	"Designation": ("read",),
	"CrossChex Log": ("read", "report"),
	"Missed Punch Request": ("read", "write", "create", "report", "print"),
	"Shift Roster": ("read", "report", "print"),
}
HR_ONLY = {"Missed Punch Request": ("submit", "cancel"), "Shift Roster": ("write", "create", "delete", "export")}
# a reporting manager (HOD) is usually a plain Employee user: enough to open and act on a request
HOD_RIGHTS = {"Missed Punch Request": ("read", "write")}

SCOPED = ("Attendance", "Employee Checkin", "Missed Punch Request", "Leave Application")

WORKFLOW = "Missed Punch Approval"
STATES = [  # state, docstatus, who may edit it, style
	("Draft", 0, MANAGER, ""),
	("Pending HOD", 0, HR, "Warning"),
	("Pending HR", 0, HR, "Primary"),
	("Approved", 1, HR, "Success"),
	("Rejected", 0, HR, "Danger"),
]
TRANSITIONS = [  # from, action, to, role, condition
	("Draft", "Send for Approval", "Pending HOD", MANAGER, "doc.hod_user"),
	("Draft", "Send for Approval", "Pending HR", MANAGER, "not doc.hod_user"),
	("Draft", "Send for Approval", "Pending HOD", HR, "doc.hod_user"),
	("Draft", "Send for Approval", "Pending HR", HR, "not doc.hod_user"),
	# the employee's reporting manager (HOD) approves first, whatever their role
	("Pending HOD", "Approve", "Pending HR", "All", "doc.hod_user == frappe.session.user"),
	("Pending HOD", "Reject", "Rejected", "All", "doc.hod_user == frappe.session.user"),
	("Pending HR", "Approve", "Approved", HR, None),
	("Pending HR", "Reject", "Rejected", HR, None),
]


def setup():
	"""Roles, their permissions and the workflow; safe to run again (after_migrate)."""
	for role in (MANAGER, HR):
		if not frappe.db.exists("Role", role):
			frappe.get_doc({"doctype": "Role", "role_name": role, "desk_access": 1}).insert(ignore_permissions=True)
	for role in (MANAGER, HR):
		grants = {**COMMON}
		if role == HR:
			grants = {dt: rights + HR_ONLY.get(dt, ()) for dt, rights in COMMON.items()}
		for doctype, rights in grants.items():
			if not frappe.db.exists("DocType", doctype):
				continue
			add_permission(doctype, role, 0)
			for right in rights:
				update_permission_property(doctype, role, 0, right, 1, validate=False)
	for doctype, rights in HOD_RIGHTS.items():
		if frappe.db.exists("DocType", doctype) and frappe.db.exists("Role", "Employee"):
			add_permission(doctype, "Employee", 0)
			for right in rights:
				update_permission_property(doctype, "Employee", 0, right, 1, validate=False)
	setup_workflow()


def setup_workflow():
	if not frappe.db.exists("DocType", "Missed Punch Request"):
		return
	for state, _docstatus, _role, style in STATES:
		if not frappe.db.exists("Workflow State", state):
			frappe.get_doc({"doctype": "Workflow State", "workflow_state_name": state, "style": style}).insert(ignore_permissions=True)
	for action in {t[1] for t in TRANSITIONS}:
		if not frappe.db.exists("Workflow Action Master", action):
			frappe.get_doc({"doctype": "Workflow Action Master", "workflow_action_name": action}).insert(ignore_permissions=True)
	workflow = frappe.get_doc("Workflow", WORKFLOW) if frappe.db.exists("Workflow", WORKFLOW) else frappe.new_doc("Workflow")
	workflow.update({
		"workflow_name": WORKFLOW,
		"document_type": "Missed Punch Request",
		"workflow_state_field": "workflow_state",
		"is_active": 1,
		"send_email_alert": 0,
	})
	workflow.set("states", [
		{"state": s, "doc_status": str(d), "allow_edit": r, "update_field": "status", "update_value": s}
		for s, d, r, _style in STATES
	])
	workflow.set("transitions", [
		{"state": f, "action": a, "next_state": n, "allowed": r, "condition": c or "", "allow_self_approval": 1}
		for f, a, n, r, c in TRANSITIONS
	])
	workflow.save(ignore_permissions=True)


# ---------------------------------------------------------------- company / site scope


def scope(user=None):
	"""(companies, branches) a user is limited to; (None, None) when unrestricted."""
	user = user or frappe.session.user
	if user == "Administrator" or UNRESTRICTED & set(frappe.get_roles(user)):
		return None, None
	from frappe.core.doctype.user_permission.user_permission import get_user_permissions

	permissions = get_user_permissions(user)

	def allowed(doctype):
		return [p.get("doc") for p in permissions.get(doctype, []) if p.get("applicable_for") in (None, "", "Employee")]

	return allowed("Company") or None, allowed("Branch") or None


def employee_condition(user=None):
	companies, branches = scope(user)
	if not companies and not branches:
		return ""
	parts = []
	if companies:
		parts.append("company in ({})".format(", ".join(frappe.db.escape(c) for c in companies)))
	if branches:
		parts.append("branch in ({})".format(", ".join(frappe.db.escape(b) for b in branches)))
	return "select name from `tabEmployee` where " + " and ".join(parts)


def query_conditions(doctype):
	def conditions(user=None, **kwargs):
		user = user or frappe.session.user
		roles = set(frappe.get_roles(user))
		if user == "Administrator" or UNRESTRICTED & roles:
			return ""
		own = f"`tab{doctype}`.hod_user = {frappe.db.escape(user)}" if doctype == "Missed Punch Request" else None
		if not {MANAGER, HR} & roles:
			# not an attendance role: a reporting manager sees only the requests waiting for them
			return own or ""
		subquery = employee_condition(user)
		if not subquery:
			return ""
		condition = f"`tab{doctype}`.employee in ({subquery})"
		return f"({condition} or {own})" if own else condition

	return conditions


attendance_query = query_conditions("Attendance")
checkin_query = query_conditions("Employee Checkin")
missed_punch_query = query_conditions("Missed Punch Request")
leave_query = query_conditions("Leave Application")


def has_permission(doc, ptype=None, user=None, **kwargs):
	"""A record of an employee outside the user's company / site is off limits (also for create).

	True leaves the decision to the standard rules. Never None: Frappe 16 takes it as a denial."""
	user = user or frappe.session.user
	roles = set(frappe.get_roles(user))
	if user == "Administrator" or UNRESTRICTED & roles:
		return True  # standard rules decide
	if doc.doctype == "Missed Punch Request":
		if doc.get("hod_user") == user:
			return True
		if not {MANAGER, HR} & roles:
			return False
	subquery = employee_condition(user)
	if not subquery or not doc.get("employee"):
		return True
	return bool(frappe.db.sql(f"select 1 from ({subquery}) e where e.name = %s", doc.employee))


# ---------------------------------------------------------------- users


@frappe.whitelist(methods=["POST"])
def setup_user(email, full_name, employee_number=None, roles=None, companies=None, branches=None, send_welcome_email=0):
	"""Create or update an attendance user: roles added (none taken away), the employee linked, and
	the user limited to exactly these companies and branches (none = every company and site)."""
	frappe.only_for("System Manager")
	email = email.strip().lower()
	companies = frappe.parse_json(companies or "[]")
	branches = frappe.parse_json(branches or "[]")
	result = {"user": email, "done": []}
	employee = None

	if frappe.db.exists("User", email):
		user = frappe.get_doc("User", email)
	else:
		first, _, last = full_name.strip().partition(" ")
		user = frappe.get_doc({
			"doctype": "User", "email": email, "first_name": first, "last_name": last,
			"user_type": "System User", "send_welcome_email": frappe.utils.cint(send_welcome_email),
		}).insert(ignore_permissions=True)
		result["done"].append("created")
	if employee_number:
		employee = frappe.db.get_value("Employee", {"employee_number": str(employee_number)}, ["name", "user_id"], as_dict=True)
		if not employee:
			result["done"].append(f"employee {employee_number} not found")
		elif employee.user_id != email:
			if frappe.db.exists("Employee", {"user_id": email, "name": ("!=", employee.name)}):
				result["done"].append(f"{email} is already linked to another employee")
			else:
				frappe.db.set_value("Employee", employee.name, "user_id", email)
				result["done"].append(f"linked to {employee.name}")
		if employee and "Employee" not in frappe.parse_json(roles or "[]"):
			# an attendance user must not be limited to their own employee record, which ERPNext
			# adds when the employee is saved with this box ticked
			frappe.db.set_value("Employee", employee.name, "create_user_permission", 0)
			for name in frappe.get_all("User Permission", {"user": email, "allow": "Employee"}, pluck="name"):
				frappe.delete_doc("User Permission", name, ignore_permissions=True)

	# roles after the employee link: ERPNext drops the Employee role from a user with no employee
	user.reload()
	missing = [r for r in frappe.parse_json(roles or "[]") if r not in [d.role for d in user.roles]]
	if missing:
		user.add_roles(*missing)
		result["done"].append("roles " + ", ".join(missing))

	for doctype, values in (("Company", companies), ("Branch", branches)):
		existing = {p.for_value: p.name for p in frappe.get_all("User Permission", {"user": email, "allow": doctype}, ["name", "for_value"])}
		for value, name in existing.items():
			if value not in values:
				frappe.delete_doc("User Permission", name, ignore_permissions=True)
				result["done"].append(f"removed {doctype} {value}")
		for i, value in enumerate(values):
			if value in existing:
				continue
			frappe.get_doc({
				"doctype": "User Permission", "user": email, "allow": doctype, "for_value": value,
				"apply_to_all_doctypes": 1, "is_default": 1 if i == 0 and doctype == "Company" else 0,
			}).insert(ignore_permissions=True)
			result["done"].append(f"{doctype} {value}")
	return result
