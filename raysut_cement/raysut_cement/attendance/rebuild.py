# Copyright (c) 2026, sammish and contributors
# For license information, please see license.txt

"""Mark one employee's day again from its punches, after a punch was added or taken away (a missed
punch request). The day's submitted attendance is cancelled and amended, unless it is a leave."""

from datetime import datetime, timedelta

import frappe
from frappe.utils import cint, get_time, getdate

from raysut_cement.raysut_cement.attendance import flexible


def shift_for(employee, day):
	"""The day's Shift Assignment, else the employee's default shift."""
	assigned = frappe.db.get_value(
		"Shift Assignment",
		{
			"employee": employee, "docstatus": 1, "status": "Active", "start_date": ("<=", day),
		},
		["shift_type", "end_date"],
		order_by="start_date desc",
		as_dict=True,
	)
	if assigned and (not assigned.end_date or getdate(assigned.end_date) >= getdate(day)):
		return assigned.shift_type
	return frappe.db.get_value("Employee", employee, "default_shift")


def day_window(shift, day):
	"""Where the day's punches fall: a flexible shift's whole day from its Day Start, else the shift's
	times widened by its check-in / check-out allowances."""
	if shift.get("custom_is_flexible_shift") and shift.get("custom_day_start_time"):
		return flexible.window(shift, day)
	start = datetime.combine(getdate(day), get_time(shift.start_time))
	end = datetime.combine(getdate(day), get_time(shift.end_time))
	if end <= start:
		end += timedelta(days=1)
	return (
		start - timedelta(minutes=cint(shift.begin_check_in_before_shift_start_time)),
		end + timedelta(minutes=cint(shift.allow_check_out_after_shift_end_time)),
	)


def rebuild_day(employee, day):
	"""Returns what happened: "created", "updated", "skipped" (a leave, or nothing to mark), "no shift"."""
	day = getdate(day)
	shift_name = shift_for(employee, day)
	if not shift_name:
		return "no shift"
	shift = frappe.get_doc("Shift Type", shift_name)
	start, end = day_window(shift, day)
	logs = frappe.get_all(
		"Employee Checkin",
		# every real punch counts, imported history too (which automatic attendance skips)
		filters={"employee": employee, "time": ("between", [start, end])},
		fields=["name", "employee", "time", "attendance"],
		order_by="time",
	)
	if not logs:
		return "skipped"
	# punches of the old attendance point at it; the rebuilt one takes them over
	frappe.db.set_value("Employee Checkin", {"name": ("in", [log.name for log in logs])}, "attendance", None, update_modified=False)
	return flexible.mark_day(employee, day, shift, logs, reprocess=True)
