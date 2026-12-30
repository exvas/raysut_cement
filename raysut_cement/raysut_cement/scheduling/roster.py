# Copyright (c) 2026, sammish and contributors
# For license information, please see license.txt

"""Shift Roster: a month sheet of who works which shift on which day, and which days are OFF.

Each cell holds a roster code (A, B, C, D, N, G..., the Shift Type's Roster Code for the roster's
company) or OFF; an empty cell assigns nothing (the usual weekly offs stay). Saving the roster:

- creates a submitted Shift Assignment for every run of days on the same shift (the previous ones
  this roster made are removed first, so the roster can be edited and saved again any time);
- cuts off the shift the employee had, assigned by hand or as Default Shift, from the first filled day:
  it does not come back on OFF days, empty cells or after the month. The old assignment is set Inactive
  (Replaced By Roster says by which), a copy keeps the days before, and the Default Shift is emptied;
- wins over a pattern's or another roster's shifts on its filled days only;
- gives the old shift back when the employee is taken out or the roster is deleted;
- gives each rostered employee a holiday list of their own for the year, "Roster <employee> <year>":
  their usual weekly offs and public holidays outside rostered days, and exactly the OFF days within
  them. So an OFF day is never absent, work on it is OT2, and late / early / under time skip it;
- cancels an absent already marked on a day that is now OFF (when nobody punched).
"""

import datetime
import io
from collections import defaultdict

import frappe
from frappe import _
from frappe.utils import add_days, cint, get_first_day, get_last_day, getdate, today

from raysut_cement.raysut_cement.attendance.windows import assignments_in_force
from raysut_cement.raysut_cement.scheduling.generator import merge_consecutive

OFF = "OFF"
MAX_DATE = datetime.date(9999, 12, 31)
ROSTER_PREFIX = "Roster "
DAY_FIELDS = [f"d{n}" for n in range(1, 32)]

# shift type -> roster code, per company (matched by the start of the company name)
DEFAULT_CODES = {
	"Raysut Cement": {
		"General 07:00-15:00": "G", "Shift A": "A", "Shift B": "B", "Shift C": "C",
		"Day 12h 07:00-19:00": "D", "Night 12h 19:00-07:00": "N", "Flexible 8 Hours": "F",
	},
	"Sohar Cement": {
		"SCF - G1": "G1", "SCF - G2": "G2", "SCF - G3": "G3", "SCF - A": "A", "SCF - B": "B",
		"SCF - C": "C", "SCF - D": "D", "SCF - E": "E",
	},
	"Pioneer Cement": {
		"PCI - General": "G", "PCI - Shift A": "A", "PCI - Shift B": "B", "PCI - Shift C": "C",
		"PCI - Day": "D", "PCI - Night": "N", "PCI - Day - Security": "DS", "PCI - Night - Security": "NS",
		"PCI - Shift A (Housekeeping, Office Boy, Canteen)": "AH",
	},
}


# ---------------------------------------------------------------- setup (after_migrate)


def setup():
	from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

	create_custom_fields(
		{
			"Shift Type": [
				{"fieldname": "custom_roster_code", "label": "Roster Code", "fieldtype": "Data", "insert_after": "end_time",
				 "description": "Short code used in the Shift Roster and its Excel file (A, B, C, D, N, G...)"},
				{"fieldname": "custom_roster_company", "label": "Roster Company", "fieldtype": "Link", "options": "Company",
				 "insert_after": "custom_roster_code", "description": "The company whose rosters use this code; empty = any"},
			],
			"Shift Assignment": [
				{"fieldname": "custom_shift_roster", "label": "Shift Roster", "fieldtype": "Link", "options": "Shift Roster",
				 "read_only": 1, "insert_after": "shift_type", "no_copy": 1},
				# not a Link: it stays when the roster is deleted, so the replaced one never counts again
				{"fieldname": "custom_replaced_by_roster", "label": "Replaced By Roster", "fieldtype": "Data",
				 "read_only": 1, "insert_after": "custom_shift_roster", "no_copy": 1},
			],
		},
		update=True,
	)
	for prefix, codes in DEFAULT_CODES.items():
		company = frappe.db.get_value("Company", {"company_name": ("like", f"{prefix}%")})
		for shift, code in codes.items():
			if frappe.db.exists("Shift Type", shift) and not frappe.db.get_value("Shift Type", shift, "custom_roster_code"):
				frappe.db.set_value("Shift Type", shift, {"custom_roster_code": code, "custom_roster_company": company})


# ---------------------------------------------------------------- codes and cells


def codes_for(company):
	"""code -> Shift Type for the company (a code set for the company wins over one set for any)."""
	codes = {}
	for s in frappe.get_all(
		"Shift Type", filters={"custom_roster_code": ("is", "set")}, fields=["name", "custom_roster_code", "custom_roster_company"]
	):
		code = s.custom_roster_code.strip().upper()
		if s.custom_roster_company == company:
			codes[code] = s.name
		elif not s.custom_roster_company:
			codes.setdefault(code, s.name)
	return codes


def days_of(roster):
	start = getdate(roster.from_date)
	return [start + datetime.timedelta(days=i) for i in range((getdate(roster.to_date) - start).days + 1)]


def cells(row, days):
	"""date -> code for the row's filled cells."""
	return {day: (row.get(f"d{day.day}") or "").strip().upper() for day in days if (row.get(f"d{day.day}") or "").strip()}


def validate(roster):
	roster.from_date = get_first_day(roster.from_date)
	roster.to_date = get_last_day(roster.from_date)
	codes = codes_for(roster.company)
	seen, bad = set(), []
	for row in roster.employees:
		if row.employee in seen:
			frappe.throw(_("Row {0}: {1} is in the roster twice").format(row.idx, row.employee))
		seen.add(row.employee)
		for field in DAY_FIELDS:
			value = (row.get(field) or "").strip().upper()
			row.set(field, value)
			if value and value != OFF and value not in codes:
				bad.append(f"{row.employee} day {field[1:]}: {value}")
	if bad:
		frappe.throw(
			_("Unknown roster codes: {0}. Codes for {1}: {2}, or OFF.").format(
				", ".join(bad[:10]), roster.company, ", ".join(sorted(codes)) or _("none set on the Shift Types")
			)
		)


# ---------------------------------------------------------------- apply


def apply(roster):
	"""Shift assignments, the roster holiday lists and absents on OFF days. Returns a summary."""
	codes = codes_for(roster.company)
	days = days_of(roster)
	summary = {"assignments": 0, "replaced": 0, "off_days": 0, "absents_cleared": 0, "errors": []}
	before = previous_cells(roster)
	now = {row.employee: cells(row, days) for row in roster.employees}
	for employee in [*now, *(e for e in before if e not in now)]:  # a row taken out is let go too
		filled, was = now.get(employee, {}), before.get(employee, {})
		# all of an employee's month or nothing: the old shift is not disabled when the new one fails
		frappe.db.savepoint("roster_row")
		try:
			remove_assignments(roster.name, employee)
			give_back(roster.name, employee, set(was), set(filled))
			replaced = make_way(roster.name, employee, set(filled))
			shifts = runs(filled, codes)
			for shift, start, end in shifts:
				submit_assignment(frappe.get_doc({
					"doctype": "Shift Assignment", "employee": employee, "company": roster.company,
					"shift_type": shift, "start_date": start, "end_date": end, "status": "Active",
					"custom_shift_roster": roster.name,
				}))
			summary["assignments"] += len(shifts)
			summary["replaced"] += replaced
		except Exception as e:
			frappe.db.rollback(save_point="roster_row")
			frappe.clear_last_message()
			summary["errors"].append(f"{employee}: {frappe.utils.strip_html(str(e))[:160]}")
		off = [day for day, code in filled.items() if code == OFF]
		summary["off_days"] += len(off)
		for year in sorted({day.year for day in [*days, *was]}):
			rebuild_holidays(employee, year, roster.company)
		summary["absents_cleared"] += clear_absents(employee, off)
	return summary


def previous_cells(roster):
	"""{employee: {date: code}} as last saved."""
	doc = roster.get_doc_before_save()
	return {row.employee: cells(row, days_of(doc)) for row in doc.employees} if doc else {}


def submit_assignment(doc):
	doc.flags.ignore_permissions = True
	doc.insert()
	doc.submit()


def make_way(roster, employee, days):
	"""Disable every assignment on these days. One made by hand, or the default shift, is cut off: it
	ends the day before the first of them. Another roster's or a pattern's goes on around them.
	Returns how many."""
	if not days:
		return 0
	first = min(days)
	default = default_to_assignment(roster, employee, first)
	found = [a for a in assignments_in_force([employee], first, max(days)) if any(is_on(a, day) for day in days)]
	for a in found:
		frappe.db.set_value("Shift Assignment", a.name, {"status": "Inactive", "custom_replaced_by_roster": roster})
	for a in found:
		taken = merge_consecutive(days) if is_generated(a) else [(first, None)]
		for start, end in subtract(a.start_date, a.end_date, taken):
			copy_assignment(a.name, start, end, a.status)
	return len(found) + default


def default_to_assignment(roster, employee, first):
	"""Only what is assigned may apply from the roster on, also in HRMS, which reads the employee's
	Default Shift: it becomes an assignment up to the day before, and the field is emptied."""
	default, joined, company = frappe.db.get_value("Employee", employee, ["default_shift", "date_of_joining", "company"])
	if not default:
		return 0
	start = min(joined or first, first)
	doc = frappe.get_doc({
		"doctype": "Shift Assignment", "employee": employee, "company": company, "shift_type": default,
		"start_date": start, "status": "Inactive",
	})
	submit_assignment(doc)
	doc.db_set("custom_replaced_by_roster", roster)
	if start < first:
		last = add_days(first, -1)
		for piece in subtract(start, last, taken_ranges(roster, employee, start, last)):
			copy_assignment(doc.name, *piece)
	frappe.db.set_value("Employee", employee, "default_shift", None)
	frappe.get_doc("Employee", employee).add_comment(
		"Info", _("Default Shift {0} ended before {1}: shifts come from {2}").format(default, first, roster)
	)
	return 1


def give_back(roster, employee, was, now):
	"""The days this roster filled (was) and no longer fills (now) go back to the shift it replaced,
	where nothing else is assigned. A shift that was cut off returns only up to the new first day."""
	freed = set(was) - set(now)
	if not freed:
		return
	for a in frappe.get_all(
		"Shift Assignment",
		{"employee": employee, "docstatus": 1, "custom_replaced_by_roster": roster},
		["name", "start_date", "end_date", "custom_shift_roster", "shift_pattern_assignment"], order_by="creation desc",
	):
		if is_generated(a):
			ranges = merge_consecutive([day for day in freed if is_on(a, day)])
		else:
			start, end = max(a.start_date, min(was)), a.end_date
			if now:
				last = add_days(min(now), -1)
				end = min(end, last) if end else last
			ranges = [(start, end)] if not end or start <= end else []
		for start, end in ranges:
			for piece in subtract(start, end, taken_ranges(roster, employee, start, end, not is_generated(a))):
				copy_assignment(a.name, *piece)


def taken_ranges(roster, employee, start, end, cut_off=False):
	"""What else is assigned in the range: assignments, and the days (OFF too) of other rosters; with
	cut_off, everything from the first such day on."""
	others = [day for _e, day in rostered([employee], start, end, skip=roster)]
	ranges = [(a.start_date, a.end_date) for a in assignments_in_force([employee], start, end or MAX_DATE)]
	return ranges + ([(min(others), None)] if others and cut_off else merge_consecutive(others))


def is_generated(assignment):
	return bool(assignment.custom_shift_roster or assignment.shift_pattern_assignment)


def is_on(assignment, day):
	return assignment.start_date <= day and (not assignment.end_date or day <= assignment.end_date)


def subtract(start, end, taken):
	"""What is left of a range without the taken ones; an end of None is open."""
	left = [(start, end)]
	for t_start, t_end in taken:
		out = []
		for s, e in left:
			if (t_end and t_end < s) or (e and t_start > e):
				out.append((s, e))
				continue
			if t_start > s:
				out.append((s, add_days(t_start, -1)))
			if t_end and (not e or t_end < e):
				out.append((add_days(t_end, 1), e))
		left = out
	return sorted(left, key=lambda r: r[0])


def copy_assignment(name, start, end, status="Active"):
	"""The same assignment for other dates, still of the pattern or roster that made it."""
	old = frappe.get_doc("Shift Assignment", name)
	doc = frappe.copy_doc(old)
	doc.update({
		"start_date": start, "end_date": end, "status": status, "custom_replaced_by_roster": None,
		"custom_shift_roster": old.get("custom_shift_roster"),
		"shift_pattern_assignment": old.get("shift_pattern_assignment"),
	})
	doc.flags.ignore_links = True  # its pattern may be cancelled by now
	submit_assignment(doc)


def runs(filled, codes):
	"""(shift, start, end) for each run of consecutive days on the same shift."""
	out, current = [], None
	for day in sorted(filled):
		code = filled[day]
		shift = codes.get(code) if code != OFF else None
		if current and shift == current[0] and day == current[2] + datetime.timedelta(days=1):
			current[2] = day
			continue
		if current:
			out.append(tuple(current))
		current = [shift, day, day] if shift else None
	if current:
		out.append(tuple(current))
	return out


def remove_assignments(roster, employee):
	"""Not cancelled the usual way: HRMS refuses that once the days have punches or attendance, and a
	month under way must stay editable. Process Attendance > Re-process follows the new shifts."""
	for name in frappe.get_all(
		"Shift Assignment", {"custom_shift_roster": roster, "employee": employee, "docstatus": ("<", 2)}, pluck="name"
	):
		doc = frappe.get_doc("Shift Assignment", name)
		doc.flags.ignore_permissions = True
		if doc.docstatus == 1:
			doc.db_set("docstatus", 2)
		frappe.delete_doc("Shift Assignment", name, ignore_permissions=True, force=True)


def clear_absents(employee, off_days):
	"""An absent marked on a day that is now OFF goes, unless the employee punched that day."""
	cleared = 0
	for day in off_days:
		if day > getdate(today()):
			continue
		for a in frappe.get_all(
			"Attendance", {"employee": employee, "attendance_date": day, "status": "Absent", "docstatus": 1}, pluck="name"
		):
			if frappe.db.exists("Employee Checkin", {"employee": employee, "time": ("between", [day, f"{day} 23:59:59"])}):
				continue
			doc = frappe.get_doc("Attendance", a)
			doc.flags.ignore_permissions = True
			doc.cancel()
			cleared += 1
	return cleared


# ---------------------------------------------------------------- holiday lists


def rostered(employees, from_date, to_date=None, skip=None):
	"""{(employee, date): code} of the filled cells of every roster in the range (to_date None: no
	end), but skip; the roster saved last wins. employees None: everyone."""
	conditions = {"to_date": (">=", from_date)}
	if to_date:
		conditions["from_date"] = ("<=", to_date)
	rosters = {
		r.name: r for r in frappe.get_all("Shift Roster", conditions, ["name", "from_date", "to_date", "modified"]) if r.name != skip
	}
	filters = {"parenttype": "Shift Roster", "parent": ("in", list(rosters))}
	if employees is not None:
		filters["employee"] = ("in", list(employees) or [""])
	if not rosters:
		return {}
	rows = frappe.get_all(
		"Shift Roster Employee",
		filters=filters,
		fields=["parent", "employee", *DAY_FIELDS],
	)
	out = {}
	for row in sorted(rows, key=lambda r: rosters[r.parent].modified):
		for day, code in cells(row, days_of(rosters[row.parent])).items():
			if day >= getdate(from_date) and (not to_date or day <= getdate(to_date)):
				out[(row.employee, day)] = code
	return out


def rostered_days(employee, year):
	"""date -> code over every roster of the employee in the year (the roster saved last wins)."""
	return {day: code for (_e, day), code in rostered([employee], f"{year}-01-01", f"{year}-12-31").items()}


def base_list(employee, year, company):
	"""The holiday list the employee has without rosters for the year."""
	def of_year(name):
		return name and not name.startswith(ROSTER_PREFIX) and getdate(frappe.db.get_value("Holiday List", name, "from_date")).year == year

	if frappe.db.exists("DocType", "Holiday List Assignment"):
		for applicable, assigned in (("Employee", employee), ("Company", company)):
			for name in frappe.get_all(
				"Holiday List Assignment",
				{"applicable_for": applicable, "assigned_to": assigned, "docstatus": 1},
				pluck="holiday_list", order_by="from_date desc",
			):
				if of_year(name):
					return name
	own = frappe.db.get_value("Employee", employee, "holiday_list")
	if of_year(own):
		return own
	default = frappe.db.get_value("Company", company, "default_holiday_list")
	if of_year(default):
		return default
	# a list of the year named like the company's default ("Raysut Cement 2026" from "Raysut Cement 2027")
	if default:
		guess = default.rsplit(" ", 1)[0] + f" {year}"
		if of_year(guess) and frappe.db.exists("Holiday List", guess):
			return guess
	return None


def rebuild_holidays(employee, year, company):
	"""The employee's "Roster <employee> <year>" list: usual offs and public holidays outside the
	rostered days, and exactly the OFF days within them; assigned to the employee."""
	rostered = rostered_days(employee, year)
	name = f"{ROSTER_PREFIX}{employee} {year}"
	if not rostered and not frappe.db.exists("Holiday List", name):
		return
	base = base_list(employee, year, company)
	holidays = {}
	if base:
		for h in frappe.get_all("Holiday", {"parent": base}, ["holiday_date", "description", "weekly_off"]):
			day = getdate(h.holiday_date)
			if day not in rostered or not cint(h.weekly_off):  # public holidays stay
				holidays[day] = (h.description, cint(h.weekly_off))
	for day, code in rostered.items():
		if code == OFF:
			holidays.setdefault(day, (_("Roster off"), 1))

	doc = frappe.get_doc("Holiday List", name) if frappe.db.exists("Holiday List", name) else frappe.new_doc("Holiday List")
	doc.update({"holiday_list_name": name, "from_date": f"{year}-01-01", "to_date": f"{year}-12-31"})
	doc.set("holidays", [
		{"holiday_date": day, "description": desc, "weekly_off": weekly}
		for day, (desc, weekly) in sorted(holidays.items())
	])
	doc.flags.ignore_permissions = True
	doc.save()

	if frappe.db.exists("DocType", "Holiday List Assignment"):
		# from the first rostered day: before it the usual list applies as it always did
		first = min(rostered) if rostered else getdate(f"{year}-01-01")
		existing = frappe.get_all(
			"Holiday List Assignment",
			{"applicable_for": "Employee", "assigned_to": employee, "holiday_list": name, "docstatus": 1},
			["name", "from_date"],
		)
		if existing and getdate(existing[0].from_date) > first:
			frappe.get_doc("Holiday List Assignment", existing[0].name).cancel()
			existing = []
		if not existing:
			hla = frappe.get_doc({
				"doctype": "Holiday List Assignment", "applicable_for": "Employee", "assigned_to": employee,
				"holiday_list": name, "from_date": first,
			})
			hla.flags.ignore_permissions = True
			hla.submit()
	if year == getdate(today()).year:
		# what the dashboard and older HRMS read
		frappe.db.set_value("Employee", employee, "holiday_list", name)


# ---------------------------------------------------------------- employees, copy, Excel


@frappe.whitelist()
def get_employees(company, department=None, branch=None, shift_type=None):
	filters = {"company": company, "status": "Active"}
	if department:
		from frappe.utils.nestedset import get_descendants_of

		filters["department"] = ("in", [department, *get_descendants_of("Department", department)])
	if branch:
		filters["branch"] = branch
	if shift_type:
		filters["default_shift"] = shift_type
	return frappe.get_list("Employee", filters=filters, fields=["name", "employee_name"], order_by="name", limit_page_length=0)


@frappe.whitelist()
def previous_month(roster):
	"""The same employees' cells of the previous month's roster for this company, by weekday pattern:
	day n of this month takes the code of the same weekday in the last week of that roster."""
	doc = frappe.get_doc("Shift Roster", roster)
	prev_start = get_first_day(add_days(doc.from_date, -1))
	prev = frappe.get_all(
		"Shift Roster", {"company": doc.company, "from_date": prev_start, "name": ("!=", doc.name)},
		pluck="name", order_by="modified desc", limit=1,
	)
	if not prev:
		frappe.throw(_("No roster for {0} in the previous month").format(doc.company))
	prev = frappe.get_doc("Shift Roster", prev[0])
	prev_end = getdate(prev.to_date)
	# the last 7 days of the previous month, by weekday
	last_week = {(prev_end - datetime.timedelta(days=i)).weekday(): (prev_end - datetime.timedelta(days=i)) for i in range(7)}
	out = {}
	for row in prev.employees:
		codes = {}
		for day in days_of(doc):
			src = last_week[day.weekday()]
			codes[f"d{day.day}"] = (row.get(f"d{src.day}") or "")
		out[row.employee] = {"employee_name": row.employee_name, "cells": codes}
	return out


@frappe.whitelist()
def download_excel(roster):
	from openpyxl import Workbook
	from openpyxl.styles import Font, PatternFill

	doc = frappe.get_doc("Shift Roster", roster)
	days = days_of(doc)
	wb = Workbook()
	ws = wb.active
	ws.title = "Roster"
	ws.append(["Employee", "Employee Name"] + [d.strftime("%d-%m-%Y") for d in days])
	ws.append(["", ""] + [d.strftime("%a") for d in days])
	for cell in ws[1] + ws[2]:
		cell.font = Font(bold=True)
	for row in doc.employees:
		ws.append([row.employee, row.employee_name] + [row.get(f"d{d.day}") or "" for d in days])
	off_fill = PatternFill("solid", fgColor="DDDDDD")
	for r in ws.iter_rows(min_row=3, min_col=3):
		for c in r:
			if str(c.value or "").upper() == OFF:
				c.fill = off_fill
	ws.column_dimensions["B"].width = 28
	codes = wb.create_sheet("Codes")
	codes.append(["Code", "Shift"])
	for code, shift in sorted(codes_for(doc.company).items()):
		codes.append([code, shift])
	codes.append([OFF, "Weekly off / rest day"])
	codes.append(["(empty)", "Nothing assigned"])
	out = io.BytesIO()
	wb.save(out)
	frappe.response["filename"] = f"Shift Roster {doc.company} {getdate(doc.from_date).strftime('%b %Y')}.xlsx"
	frappe.response["filecontent"] = out.getvalue()
	frappe.response["type"] = "binary"


@frappe.whitelist(methods=["POST"])
def read_excel(roster, file_url):
	"""Rows of an uploaded roster file: {employee: {employee_name, cells}} for the form to apply."""
	from openpyxl import load_workbook

	doc = frappe.get_doc("Shift Roster", roster)
	content = frappe.get_doc("File", {"file_url": file_url}).get_content()
	ws = load_workbook(io.BytesIO(content), read_only=True, data_only=True).worksheets[0]
	rows = list(ws.iter_rows(values_only=True))
	if not rows:
		frappe.throw(_("The file is empty"))
	columns = {}
	for i, value in enumerate(rows[0][2:], 2):
		day = to_day(value, doc)
		if day:
			columns[i] = day
	if not columns:
		frappe.throw(_("No date columns found in the first row (dd-mm-yyyy, as in the downloaded file)"))
	names = dict(frappe.get_all("Employee", {"company": doc.company}, ["name", "employee_name"], as_list=1))
	out, unknown = {}, []
	for r in rows[1:]:
		employee = str(r[0]).strip() if r and r[0] is not None else ""
		if isinstance(r[0], float) and r[0].is_integer():
			employee = str(int(r[0]))
		if not employee:
			continue
		if employee not in names:
			unknown.append(employee)
			continue
		out[employee] = {
			"employee_name": names[employee],
			"cells": {f"d{day.day}": (str(r[i]).strip().upper() if i < len(r) and r[i] is not None else "") for i, day in columns.items()},
		}
	return {"rows": out, "unknown": unknown}


def to_day(value, doc):
	if isinstance(value, datetime.datetime):
		value = value.date()
	if isinstance(value, datetime.date):
		day = value
	else:
		text = str(value or "").strip()
		if not text:
			return None
		try:
			day = datetime.datetime.strptime(text, "%d-%m-%Y").date()
		except ValueError:
			return None
	return day if getdate(doc.from_date) <= day <= getdate(doc.to_date) else None


@frappe.whitelist()
def get_codes(company):
	return [{"code": code, "shift": shift} for code, shift in sorted(codes_for(company).items())]
