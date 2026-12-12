# Copyright (c) 2026, sammish and contributors
# For license information, please see license.txt

"""Permanently delete employees and everything recorded against them (old TAMS records, temporary
staff). Their attendance, punches and leaves go too. Cannot be undone: take a backup first.

Send it with scripts/delete_employees.py; without confirm it only counts.
"""

import frappe

# doctype, the field holding the employee
LINKED = [
	("Employee Checkin", "employee"),
	("Attendance", "employee"),
	("Missed Punch Request", "employee"),
	("Shift Assignment", "employee"),
	("Attendance Request", "employee"),
	("Leave Allocation", "employee"),
	("Holiday List Assignment", "assigned_to"),
	("Shift Pattern Assignment Employee", "employee"),
]


@frappe.whitelist(methods=["POST"])
def delete_employees(pairs, company, confirm=0):
	"""pairs: [[employee id, employee number]]. An employee is deleted only when both match, it
	belongs to the company and it has no user login. Returns per-doctype counts and what was skipped."""
	frappe.only_for("System Manager")
	confirm = frappe.utils.cint(confirm)
	result = {"employees": 0, "records": {}, "skipped": []}
	names = []
	for name, number in frappe.parse_json(pairs):
		e = frappe.db.get_value("Employee", name, ["employee_number", "company", "user_id"], as_dict=True)
		if not e:
			result["skipped"].append(f"{name}: not found")
		elif str(e.employee_number) != str(number):
			result["skipped"].append(f"{name}: employee number is {e.employee_number}, not {number}")
		elif e.company != company:
			result["skipped"].append(f"{name}: belongs to {e.company}")
		elif e.user_id:
			result["skipped"].append(f"{name}: has the user login {e.user_id}")
		else:
			names.append(name)
	if not names:
		return result

	leaves = frappe.get_all("Leave Application", {"employee": ("in", names)}, pluck="name")
	counts = {"Leave Application": len(leaves)}
	counts["Leave Ledger Entry"] = frappe.db.count("Leave Ledger Entry", {"employee": ("in", names)})
	for doctype, field in LINKED:
		if frappe.db.exists("DocType", doctype):
			counts[doctype] = frappe.db.count(doctype, {field: ("in", names)})
	counts["User Permission"] = frappe.db.count("User Permission", {"allow": "Employee", "for_value": ("in", names)})
	result["records"] = {k: v for k, v in counts.items() if v}
	result["employees"] = len(names)
	if not confirm:
		return result

	# history goes in bulk: hundreds of thousands of rows one document at a time would take days
	frappe.db.delete("Leave Ledger Entry", {"employee": ("in", names)})
	if leaves:
		frappe.db.delete("Leave Application", {"name": ("in", leaves)})
	for doctype, field in LINKED:
		if frappe.db.exists("DocType", doctype):
			frappe.db.delete(doctype, {field: ("in", names)})
	frappe.db.delete("User Permission", {"allow": "Employee", "for_value": ("in", names)})
	# nobody else points at them any more; force skips the link check on the history just removed
	for name in names:
		frappe.delete_doc("Employee", name, force=True, ignore_permissions=True, delete_permanently=True)
	frappe.db.commit()
	return result
