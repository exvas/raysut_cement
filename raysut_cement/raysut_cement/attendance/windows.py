# Copyright (c) 2026, sammish and contributors
# For license information, please see license.txt

"""Which day a punch belongs to, from the shift each employee has on each day.

Every scheduled day has a window: a flexible shift's whole day from its Day Start, else the shift's
times widened by its check-in / check-out allowances. A punch belongs to the day whose window it is
in. When a night shift's morning and the next day's window both cover it, the night comes first: it
keeps the punches up to its end, and the first one after it if nothing closed the night yet. Only a
night the employee is on (assignment, roster or default shift) and punched in for can do that; an
evening punch on a day shift is never paired with the next morning's.
"""

from collections import defaultdict
from datetime import datetime, timedelta

import frappe
from frappe.utils import add_days, cint, get_time, getdate

from raysut_cement.raysut_cement.settings import DOCTYPE

SHIFT_FIELDS = [
	"name", "start_time", "end_time", "custom_is_flexible_shift", "custom_day_start_time", "process_attendance_after",
	"begin_check_in_before_shift_start_time", "allow_check_out_after_shift_end_time",
	"working_hours_threshold_for_absent", "working_hours_threshold_for_half_day",
]
PUNCH_FIELDS = [
	"name", "employee", "log_type", "time", "attendance", "shift", "shift_start", "shift_end",
	"shift_actual_start", "shift_actual_end", "offshift", "skip_auto_attendance",
]
# a punch this close before the shift end has closed the night: a later one starts the next day
CLOSING = timedelta(minutes=60)
DEFAULT_REPEAT_MINUTES = 5


# ---------------------------------------------------------------- repeated punches


def repeat_minutes():
	"""Punches this many minutes apart or less are one punch (Raysut Attendance Settings)."""
	value = frappe.db.get_singles_dict(DOCTYPE).get("repeated_punch_minutes")
	return DEFAULT_REPEAT_MINUTES if value in (None, "") else max(cint(value), 0)


def is_one_punch(logs):
	"""A single punch, or the same one repeated: there is no check-in and check-out."""
	return len(logs) < 2 or logs[-1].time - logs[0].time <= timedelta(minutes=repeat_minutes())


# ---------------------------------------------------------------- shifts and their windows


def get_shifts():
	return {s.name: s for s in frappe.get_all("Shift Type", fields=SHIFT_FIELDS)}


def is_day_start(shift):
	return bool(cint(shift.get("custom_is_flexible_shift")) and shift.get("custom_day_start_time"))


def is_night(shift):
	"""A shift with real start and end times that ends on the next date."""
	return not is_day_start(shift) and get_time(shift.end_time) <= get_time(shift.start_time)


def shift_window(shift, day):
	"""start, end and the actual start / end between which punches count, for the shift on a date."""
	if is_day_start(shift):
		start = datetime.combine(getdate(day), get_time(shift.custom_day_start_time))
		end = start + timedelta(days=1) - timedelta(seconds=1)
		return frappe._dict(start=start, end=end, actual_start=start, actual_end=end)
	start = datetime.combine(getdate(day), get_time(shift.start_time))
	end = datetime.combine(getdate(day), get_time(shift.end_time))
	if end <= start:
		end += timedelta(days=1)
	return frappe._dict(
		start=start,
		end=end,
		actual_start=start - timedelta(minutes=cint(shift.begin_check_in_before_shift_start_time)),
		actual_end=end + timedelta(minutes=cint(shift.allow_check_out_after_shift_end_time)),
	)


OFF_REACH = 7  # days either side of an OFF day to look for the rostered shift


def assignments_in_force(employees, from_date, to_date):
	"""Submitted Shift Assignments that count in the range, the one to prefer first: the Active ones,
	then those HRMS set Inactive only because they ended (its daily job, two days after). Not those a
	Shift Roster replaced, nor one disabled before its end."""
	expired_before = add_days(getdate(), -1)
	rows = frappe.get_all(
		"Shift Assignment",
		filters={
			"docstatus": 1,
			"employee": ("in", employees),
			"start_date": ("<=", to_date),
			"custom_replaced_by_roster": ("is", "not set"),
		},
		or_filters=[["end_date", "is", "not set"], ["end_date", ">=", from_date]],
		fields=[
			"name", "employee", "shift_type", "start_date", "end_date", "status", "custom_shift_roster",
			"shift_pattern_assignment",
		],
		order_by="start_date desc, creation desc",
	)
	rows = [a for a in rows if a.status == "Active" or (a.end_date and a.end_date < expired_before)]
	return sorted(rows, key=lambda a: a.status != "Active")


def shifts_by_day(shifts, from_date, to_date, employee=None):
	"""{(employee, date): shift name} for days whose shift (Shift Assignment, else default) is in shifts.
	A roster's OFF day has none assigned; work on it is counted by the shift rostered next to it.
	employee: one, a list, or None for everyone active."""
	from raysut_cement.raysut_cement.scheduling.roster import OFF, rostered  # it uses this module

	employee_filters = {"status": "Active"}
	if employee:
		employee_filters["name"] = ("in", [employee] if isinstance(employee, str) else list(employee))
	employees = {
		e.name: e
		for e in frappe.get_all(
			"Employee", employee_filters, ["name", "default_shift", "date_of_joining", "relieving_date"]
		)
	}
	if not employees:
		return {}
	assignments = defaultdict(list)
	near_from, near_to = add_days(getdate(from_date), -OFF_REACH), add_days(getdate(to_date), OFF_REACH)
	for a in assignments_in_force(list(employees), near_from, near_to):
		assignments[a.employee].append(a)
	cells = rostered(employees, near_from, near_to)

	def assigned_on(employee, day):
		return next(
			(a.shift_type for a in assignments[employee] if a.start_date <= day and (not a.end_date or a.end_date >= day)), None
		)

	def shift_beside(employee, off_day):
		for step in [*range(-1, -OFF_REACH - 1, -1), *range(1, OFF_REACH + 1)]:
			day = add_days(off_day, step)
			if cells.get((employee, day), OFF) != OFF and (shift := assigned_on(employee, day)):
				return shift

	result = {}
	day = getdate(from_date)
	while day <= getdate(to_date):
		for e in employees.values():
			if (e.date_of_joining and day < getdate(e.date_of_joining)) or (
				e.relieving_date and day > getdate(e.relieving_date)
			):
				continue
			shift = assigned_on(e.name, day)
			if not shift:
				shift = shift_beside(e.name, day) if cells.get((e.name, day)) == OFF else e.default_shift
			if shift in shifts:
				result[(e.name, day)] = shift
		day += timedelta(days=1)
	return result


# ---------------------------------------------------------------- punches to days


def get_punches(employees, from_date, to_date, skipped=False):
	"""Punches from from_date to the end of the day after to_date, in order. Those marked Skip Auto
	Attendance (imported history) are left out unless skipped is set."""
	if not employees:
		return []
	filters = {
		"employee": ("in", sorted(set(employees))),
		"time": ("between", [f"{getdate(from_date)} 00:00:00", f"{add_days(getdate(to_date), 1)} 23:59:59"]),
	}
	if not skipped:
		filters["skip_auto_attendance"] = 0
	return frappe.get_all("Employee Checkin", filters=filters, fields=PUNCH_FIELDS, order_by="employee, time")


def assign_punches(schedule, shifts, punches):
	"""{(employee, date): [punches]} by the rules above; a punch in no window is under (employee, None).
	punches must be in order of employee and time."""
	repeat = timedelta(minutes=repeat_minutes())
	windows = {}
	owned = defaultdict(list)
	for punch in punches:
		date = punch.time.date()
		candidates = []
		for day in (date - timedelta(days=1), date, date + timedelta(days=1)):
			name = schedule.get((punch.employee, day))
			if not name:
				continue
			if (name, day) not in windows:
				windows[(name, day)] = shift_window(shifts[name], day)
			window = windows[(name, day)]
			if window.actual_start <= punch.time <= window.actual_end:
				candidates.append((day, name, window))
		if not candidates:
			owned[(punch.employee, None)].append(punch)
			continue
		day, name, window = candidates[0]
		if len(candidates) > 1 and not (
			is_night(shifts[name]) and keeps(window, owned[(punch.employee, day)], punch, repeat)
		):
			day = candidates[1][0]
		owned[(punch.employee, day)].append(punch)
	return owned


def keeps(night, logs, punch, repeat):
	"""Whether a night with these punches so far takes this one too, over the day after it."""
	if not logs:
		return False  # never punched in for the night
	if punch.time <= night.end or punch.time - logs[-1].time <= repeat:
		return True
	return logs[-1].time < night.end - CLOSING


def link_values(shift, day):
	window = shift_window(shift, day)
	return {
		"shift": shift.name,
		"shift_start": window.start,
		"shift_end": window.end,
		"shift_actual_start": window.actual_start,
		"shift_actual_end": window.actual_end,
		"offshift": 0,
	}


def link_punch(punch, shift, day, **extra):
	"""Point a punch at its shift and day, as HRMS does when it arrives."""
	values = {**link_values(shift, day), **extra}
	if any(punch.get(field) != value for field, value in values.items()):
		frappe.db.set_value("Employee Checkin", punch.name, values, update_modified=False)
		punch.update(values)


def link_night_punches(from_date, to_date, employee=None):
	"""Before a run: the unmarked punches of employees on nights, linked to the day they belong to.
	HRMS decides on arrival, by the clock alone, and gives a night's check-out to the next day's shift.
	Those who worked a roster's OFF day too: HRMS finds no shift for it, and the hours are OT2."""
	from raysut_cement.raysut_cement.scheduling.roster import OFF, rostered

	shifts = get_shifts()
	nights = {name for name, shift in shifts.items() if is_night(shift)}
	from_date = add_days(getdate(from_date), -1)
	off = {emp for (emp, _day), code in rostered([employee] if employee else None, from_date, to_date).items() if code == OFF}
	if not nights and not off:
		return
	schedule = shifts_by_day(shifts, from_date, to_date, employee)
	employees = {emp for (emp, _day), name in schedule.items() if name in nights or emp in off}
	owned = assign_punches(schedule, shifts, get_punches(employees, from_date, to_date))
	marked = {
		(a.employee, a.attendance_date)
		for a in frappe.get_all(
			"Attendance",
			{"docstatus": ("<", 2), "employee": ("in", list(employees) or [""]), "attendance_date": ("between", [from_date, to_date])},
			["employee", "attendance_date"],
		)
	}
	for (emp, day), logs in owned.items():
		# a day already marked is only changed by reprocessing it
		if not day or (emp, day) in marked or is_day_start(shifts[schedule[(emp, day)]]):
			continue
		for log in logs:
			if not log.attendance:
				link_punch(log, shifts[schedule[(emp, day)]], day)
