# Copyright (c) 2026, sammish and contributors
# For license information, please see license.txt

"""Mark days again from their punches: one day after a punch was added or taken away (a missed punch
request), or a range after a shift, its window, a roster or a holiday list changed. The day's submitted attendance is
cancelled and made again, unless it is a leave."""

from collections import defaultdict

import frappe
from frappe import _
from frappe.utils import add_days, cint, flt, getdate, now_datetime

from raysut_cement.raysut_cement.attendance import flexible
from raysut_cement.raysut_cement.attendance.overtime import get_shift, is_holiday_work, required_hours
from raysut_cement.raysut_cement.attendance.windows import (
	assign_punches,
	get_punches,
	get_shifts,
	is_day_start,
	is_one_punch,
	link_punch,
	shift_window,
	shifts_by_day,
)
from raysut_cement.raysut_cement.settings import is_enabled

ATTENDANCE_FIELDS = [
	"name", "employee", "attendance_date", "docstatus", "status", "shift", "leave_type", "attendance_request",
	"in_time", "working_hours", "custom_missing_punch", "required_work_hours",
	"custom_is_holiday_work",
]


def rebuild_day(employee, day):
	"""Returns what happened: "created", "updated", "skipped" (a leave, or nothing to mark), "no shift"."""
	day = getdate(day)
	shifts = get_shifts()
	schedule = shifts_by_day(shifts, add_days(day, -1), add_days(day, 1), employee)
	if (employee, day) not in schedule:
		return "no shift"
	# every real punch counts, imported history too (which automatic attendance skips)
	punches = get_punches([employee], add_days(day, -1), day, skipped=True)
	logs = assign_punches(schedule, shifts, punches)[(employee, day)]
	existing = frappe.get_all(
		"Attendance", {"employee": employee, "attendance_date": day, "docstatus": 1}, ["name", "status"]
	)
	if not logs or any(a.status == "On Leave" for a in existing):
		return "skipped"
	return mark(employee, day, shifts[schedule[(employee, day)]], logs, existing)


def mark(employee, day, shift, logs, existing):
	"""Cancel the day's attendance and mark it from these punches."""
	for log in logs:
		link_punch(log, shift, day)
	if is_day_start(shift):
		return flexible.mark_day(employee, day, shift, logs, reprocess=True)
	for attendance in existing:
		cancel(attendance.name)
	frappe.get_doc("Shift Type", shift.name).mark_day(logs)
	return "updated" if existing else "created"


def cancel(name):
	doc = frappe.get_doc("Attendance", name)
	doc.flags.ignore_permissions = True  # a system step, whoever triggered it
	doc.cancel()


# ---------------------------------------------------------------- a range of days


def reprocess_attendance(from_date, to_date, employee=None):
	"""Every shift type's days in the range, marked again where the punches now say something else.

	Punches are first given to the day they belong to under today's shift windows, assignments and
	rosters. A day whose attendance already matches stays as it is. Left alone: leaves, attendance
	entered by hand, days before the shift's Process Attendance After, and days not over yet. When a
	punch moves between days (a night's check-out), the other day is corrected too, even just outside
	the range. Returns counts.
	"""
	from_date, to_date = getdate(from_date), getdate(to_date)
	if from_date > to_date:
		frappe.throw(_("From Date must be before To Date"))
	first, last = add_days(from_date, -1), add_days(to_date, 1)
	shifts = get_shifts()
	schedule = shifts_by_day(shifts, add_days(first, -1), add_days(last, 1), employee)
	employees = {emp for emp, _day in schedule}
	punches = usable(get_punches(employees, add_days(first, -1), last, skipped=True))
	owned = assign_punches(schedule, shifts, punches)
	attendance, day_of = defaultdict(list), {}
	for a in frappe.get_all(
		"Attendance",
		{"docstatus": ("<", 2), "employee": ("in", list(employees) or [""]), "attendance_date": ("between", [first, last])},
		ATTENDANCE_FIELDS,
	):
		attendance[(a.employee, a.attendance_date)].append(a)
		day_of[a.name] = (a.employee, a.attendance_date)

	days = {key for key in schedule if from_date <= key[1] <= to_date}
	linked = defaultdict(set)
	moved = set()
	for key, logs in owned.items():
		for log in logs:
			if log.attendance:
				linked[log.attendance].add(log.name)
			current = day_of.get(log.attendance)
			if key[1] and current and current != key and (current in days or key in days):
				moved |= {current, key}
	days |= {key for key in moved if key in schedule and first <= key[1] <= last}

	counts = defaultdict(int)
	now = now_datetime()
	for key in sorted(days, key=lambda k: (k[1], k[0])):
		frappe.db.savepoint("reprocess_day")
		try:
			counts[reprocess_day(*key, shifts[schedule[key]], owned.get(key) or [], attendance.get(key) or [], linked, now)] += 1
		except Exception:
			frappe.db.rollback(save_point="reprocess_day")
			frappe.log_error(f"Reprocessing attendance failed for {key[0]} on {key[1]}")
			counts["errors"] += 1
		if not frappe.flags.in_test:
			frappe.db.commit()  # nosemgrep - one employee-day at a time
	frappe.clear_messages()  # HRMS announces every unlinked punch
	return {k: counts[k] for k in ("created", "updated", "cancelled", "unchanged", "skipped", "errors")}


def usable(punches):
	"""Without the punches set to Skip Auto Attendance on purpose or by the history import. HRMS also
	sets that itself, with a comment, when it could not mark a day: those are punches to count."""
	skipped = [p.name for p in punches if cint(p.skip_auto_attendance)]
	by_hrms = set()
	if skipped:
		by_hrms = set(
			frappe.get_all(
				"Comment",
				{"reference_doctype": "Employee Checkin", "reference_name": ("in", skipped),
				 "content": ("like", "%Reason for skipping auto attendance%")},
				pluck="reference_name",
			)
		)
	return [p for p in punches if not cint(p.skip_auto_attendance) or p.name in by_hrms]


def reprocess_day(employee, day, shift, logs, existing, linked, now):
	if shift.process_attendance_after and day < getdate(shift.process_attendance_after):
		return "skipped"
	if shift_window(shift, day).actual_end >= now or len(existing) > 1:
		return "skipped"
	current = existing[0] if existing else None
	if current:
		by_hand = current.status != "Absent" and not current.in_time and not linked.get(current.name)
		if current.docstatus == 0 or current.status == "On Leave" or current.leave_type or current.attendance_request or by_hand:
			return "skipped"
	if not logs:
		# made from punches that now belong to the night before
		if current and linked.get(current.name) and not frappe.db.exists("Employee Checkin", {"attendance": current.name}):
			cancel(current.name)
			return "cancelled"
		return "unchanged"
	if current and matches(current, shift, logs, linked, day):
		if flt(current.required_work_hours) != (hours := required_hours(get_shift(shift.name))):
			frappe.db.set_value("Attendance", current.name, "required_work_hours", hours, update_modified=False)
		return "unchanged"
	for log in logs:
		link_punch(log, shift, day, skip_auto_attendance=0)
	return mark(employee, day, shift, logs, existing)


def matches(attendance, shift, logs, linked, day):
	"""Whether the attendance is what these punches and the employee's holiday list give today."""
	if attendance.shift != shift.name or linked.get(attendance.name) != {log.name for log in logs}:
		return False
	missing = is_one_punch(logs)
	if cint(attendance.custom_missing_punch) != int(missing):
		return False
	if is_day_start(shift):
		hours = 0.0 if missing else round((logs[-1].time - logs[0].time).total_seconds() / 3600, 2)
		status = "Present" if missing else flexible.status_for_hours(shift, hours)
	else:
		linked_logs = [frappe._dict(log, shift_start=(w := shift_window(shift, day)).start, shift_end=w.end) for log in logs]
		status, hours, *_rest = frappe.get_doc("Shift Type", shift.name).evaluate_day(linked_logs)
	if attendance.status != status or abs(flt(attendance.working_hours) - flt(hours)) >= 0.01:
		return False
	# off or not decides between OT1 and OT2
	return not is_enabled("enable_flexible_overtime") or cint(attendance.custom_is_holiday_work) == int(is_holiday_work(attendance))
