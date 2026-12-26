# Copyright (c) 2026, sammish and contributors
# For license information, please see license.txt

"""Punches that no attendance counts, or that may belong to another day, for HR to look at:

- No shift assigned: the employee punched on a day without a shift, so nothing can be marked;
- Outside shift window: earlier or later than the shift's check-in / check-out allowances;
- Possible night shift: one evening punch and then one the next morning, on a shift that does not run
  overnight. Either a night shift is not assigned or a day worker missed the morning punch: the
  hours are never guessed;
- Not in the attendance: the day was marked without this punch (it came late, the shift changed, or
  the day is a leave). Attendance list > Process Attendance with Re-process corrects it.
"""

import datetime

import frappe
from frappe import _
from frappe.utils import add_days, getdate, now_datetime

from raysut_cement.raysut_cement.attendance.windows import (
	assign_punches,
	get_punches,
	get_shifts,
	is_night,
	is_one_punch,
	shift_window,
	shifts_by_day,
)
from raysut_cement.raysut_cement.report.consolidated_attendance.consolidated_attendance import get_employees

NO_SHIFT, OUTSIDE, NIGHT, NOT_COUNTED = (
	"No shift assigned", "Outside shift window", "Possible night shift", "Not in the attendance",
)
EVENING, MORNING = datetime.time(16), datetime.time(10)


def execute(filters=None):
	filters = frappe._dict(filters or {}, status="Active")
	start, end = getdate(filters.from_date), getdate(filters.to_date)
	if start > end:
		frappe.throw(_("From Date must be before To Date"))
	employees = {e.name: e for e in get_employees(filters)}
	if not employees:
		return get_columns(), []

	shifts = get_shifts()
	schedule = shifts_by_day(shifts, add_days(start, -1), add_days(end, 1), list(employees))
	owned = assign_punches(schedule, shifts, get_punches(list(employees), add_days(start, -1), add_days(end, 1)))
	attendance = {
		(a.employee, a.attendance_date): a
		for a in frappe.get_all(
			"Attendance",
			{"docstatus": 1, "employee": ("in", list(employees)), "attendance_date": ("between", [start, end])},
			["name", "employee", "attendance_date", "status"],
		)
	}
	rows = []

	def add(employee, day, issue, logs):
		if not start <= day <= end or (filters.issue and filters.issue != issue):
			return
		e, marked = employees[employee], attendance.get((employee, day))
		rows.append({
			"date": day, "employee": employee, "employee_name": e.employee_name, "department": e.department,
			"branch": e.branch, "shift": schedule.get((employee, day)), "issue": issue,
			"punches": ", ".join(clock(log.time, day) for log in logs), "attendance": marked.name if marked else None,
			"status": marked.status if marked else None,
		})

	now = now_datetime()
	for (employee, day), logs in owned.items():
		if not day:
			outside = {}
			for log in logs:
				date = log.time.date()
				outside.setdefault((date, OUTSIDE if (employee, date) in schedule else NO_SHIFT), []).append(log)
			for (date, issue), day_logs in outside.items():
				add(employee, date, issue, day_logs)
			continue
		shift = shifts[schedule[(employee, day)]]
		marked = attendance.get((employee, day))
		uncounted = [log for log in logs if marked and log.attendance != marked.name]
		if uncounted and shift_window(shift, day).actual_end < now:
			add(employee, day, NOT_COUNTED, uncounted)
		if not is_night(shift) and is_one_punch(logs) and logs[0].time.time() >= EVENING:
			morning = next_morning(owned, employee, day)
			if morning:
				add(employee, day, NIGHT, [logs[0], morning])
	rows.sort(key=lambda r: (r["date"], r["issue"], r["employee"]))
	return get_columns(), rows


def next_morning(owned, employee, day):
	"""The first punch of the next date, if it is a morning one."""
	next_day = day + datetime.timedelta(days=1)
	logs = [log for key in ((employee, day), (employee, next_day), (employee, None)) for log in owned.get(key, ())
			if log.time.date() == next_day]
	first = min(logs, key=lambda log: log.time, default=None)
	return first if first and first.time.time() <= MORNING else None


def clock(time, day):
	return time.strftime("%H:%M") + (" (+1)" if time.date() > day else "")


def get_columns():
	def col(label, fieldname, fieldtype="Data", width=120, **kw):
		return {"label": label, "fieldname": fieldname, "fieldtype": fieldtype, "width": width, **kw}

	return [
		col(_("Date"), "date", "Date", 100),
		col(_("Employee"), "employee", "Link", 100, options="Employee"),
		col(_("Employee Name"), "employee_name", width=200),
		col(_("Department"), "department", "Link", 160, options="Department"),
		col(_("Branch"), "branch", "Link", 110, options="Branch"),
		col(_("Shift"), "shift", "Link", 170, options="Shift Type"),
		col(_("Issue"), "issue", width=170),
		col(_("Punches"), "punches", width=220),
		col(_("Attendance"), "attendance", "Link", 160, options="Attendance"),
		col(_("Status"), "status", width=90),
	]
