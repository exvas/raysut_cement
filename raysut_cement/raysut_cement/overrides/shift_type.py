# Copyright (c) 2026, sammish and contributors
# For license information, please see license.txt

"""Shift Type ("Timetable") with Normal / Flexible modes and Break Timetables."""

from datetime import date, datetime, timedelta

import frappe
from frappe import _
from frappe.utils import add_days, cint, flt, get_time, getdate
from hrms.hr.doctype.employee_checkin.employee_checkin import mark_attendance_and_link_log
from hrms.hr.doctype.shift_type.shift_type import ShiftType

from raysut_cement.raysut_cement.attendance import flexi_checkin
from raysut_cement.raysut_cement.attendance.flexible import LOOKBACK_DAYS, process_flexible_attendance
from raysut_cement.raysut_cement.attendance.overtime import required_hours, validate_shift_type
from raysut_cement.raysut_cement.attendance.windows import is_one_punch, link_night_punches
from raysut_cement.raysut_cement.scheduling.timetable import (
	DAY_OFFSET,
	break_deduction_minutes,
	evaluate_flexible,
	fixed_break_interval,
	get_breaks,
	is_flexible,
	minutes_of,
	required_minutes,
	window_bounds,
	window_minutes,
	worked_intervals,
)
from raysut_cement.raysut_cement.settings import is_enabled

FLEXIBLE_IGNORED_FIELDS = (
	"enable_late_entry_marking",
	"late_entry_grace_period",
	"enable_early_exit_marking",
	"early_exit_grace_period",
	"begin_check_in_before_shift_start_time",
	"allow_check_out_after_shift_end_time",
)


class CustomShiftType(ShiftType):
	def validate(self):
		# hidden on flexible shifts, these come in from the form as "" and HRMS adds them to numbers
		for field in ("begin_check_in_before_shift_start_time", "allow_check_out_after_shift_end_time"):
			self.set(field, cint(self.get(field)))
		if is_enabled("enable_flexible_overtime"):
			validate_shift_type(self)
			flexi_checkin.validate_shift_type(self)
			if self.get("custom_is_flexible_shift"):
				self.apply_day_start_window()
		if not is_enabled("enable_timetable_rules"):
			return super().validate()
		if is_flexible(self):
			self.apply_flexible_window()
		super().validate()
		if is_flexible(self):
			self.validate_flexible_settings()
		self.validate_breaks()

	# ------------------------------------------------------------ validation

	def apply_flexible_window(self):
		"""Mirror the valid window into start/end so core shift lookup and checkin linking keep working."""
		if not (self.valid_period_start and self.valid_period_end):
			frappe.throw(_("Valid Period Start and End are required for a Flexible timetable"))
		self.start_time = self.valid_period_start
		self.end_time = self.valid_period_end
		for field in FLEXIBLE_IGNORED_FIELDS:
			self.set(field, 0)

	def apply_day_start_window(self):
		"""A day-start flexible shift spans a whole day: Day Start to one minute before the next one.
		Core still needs start/end (and no buffers, or the shift would overlap itself)."""
		start = datetime.combine(date(2000, 1, 3), get_time(self.custom_day_start_time))
		self.start_time = start.time().strftime("%H:%M:%S")
		self.end_time = (start - timedelta(minutes=1)).time().strftime("%H:%M:%S")
		for field in FLEXIBLE_IGNORED_FIELDS:
			self.set(field, 0)

	def validate_flexible_settings(self):
		start, end = window_minutes(self)
		if self.valid_period_end_day == "Next Day":
			if end - 1440 >= start:
				frappe.throw(_("With an end on the Next Day, Valid Period End must be earlier than Valid Period Start (the window cannot exceed 24 hours)"))
		elif end <= start:
			frappe.throw(_("Valid Period End must be after Valid Period Start, or set the end to Next Day"))

		if not 0 <= cint(self.min_work_minutes) <= 59:
			frappe.throw(_("Minimum work minutes must be between 0 and 59"))
		required = required_minutes(self)
		if required <= 0:
			frappe.throw(_("Minimum work time must be greater than zero"))
		if required > end - start:
			frappe.throw(_("Minimum work time cannot be longer than the valid period"))

		if cint(self.half_day_if_below_min) and not 0 < flt(self.flexible_half_day_hours) < required / 60:
			frappe.throw(_("Half Day threshold must be greater than zero and below the minimum work time"))

		if cint(self.enable_latest_check_in):
			if not self.latest_check_in_time:
				frappe.throw(_("Set the Latest Check-in Time or disable Latest Check-in"))
			latest = DAY_OFFSET.get(self.latest_check_in_day, 0) * 1440 + minutes_of(self.latest_check_in_time)
			if latest < start:
				frappe.throw(_("Latest Check-in must not be before Valid Period Start"))

	def validate_breaks(self):
		window_start, window_end = window_bounds(self, date(2000, 1, 3))
		fixed = []
		for brk in get_breaks(self):
			if brk.break_type != "Fixed":
				continue
			b_start, b_end = fixed_break_interval(brk, window_start)
			if b_start < window_start or b_end > window_end:
				frappe.throw(_("Fixed break {0} must fall inside the timetable time range").format(frappe.bold(brk.name)))
			for other, o_start, o_end in fixed:
				if b_start < o_end and o_start < b_end:
					frappe.throw(_("Breaks {0} and {1} overlap").format(frappe.bold(other), frappe.bold(brk.name)))
			fixed.append((brk.name, b_start, b_end))

	# ------------------------------------------------------------ attendance

	def is_day_start_flexible(self):
		return bool(self.get("custom_is_flexible_shift")) and is_enabled("enable_flexible_overtime")

	def is_flexi_checkin(self):
		return bool(self.get("enable_flexible_checkin")) and is_enabled("enable_flexible_overtime")

	@frappe.whitelist()
	def process_auto_attendance(self, is_manually_triggered: int | bool = False):
		"""A flexible shift marks its days from punches first, so core's absent marking that follows
		only sees days that really had no punches.

		The hourly job runs every shift in one loop: a shift that fails is logged here, so the shifts
		after it are still processed. The Mark Attendance button reports its own errors.
		"""
		if cint(is_manually_triggered):
			self.check_permission("write")
			self.prepare_run()
			return super().process_auto_attendance(is_manually_triggered)
		try:
			self.prepare_run()
			return super().process_auto_attendance()
		except Exception:
			frappe.db.rollback()
			frappe.log_error(f"Auto attendance failed for shift {self.name}"[:140])

	def prepare_run(self):
		if self.is_day_start_flexible():
			process_flexible_attendance(shift_types=[self.name])
		elif not self.has_incorrect_shift_config():
			until = getdate(self.last_sync_of_checkin)
			link_night_punches(add_days(until, -LOOKBACK_DAYS), until)

	def should_mark_attendance(self, employee, attendance_date):
		"""Punches on a weekly off or public holiday still make an Attendance (their hours are OT2)."""
		if is_enabled("enable_flexible_overtime"):
			return True
		return super().should_mark_attendance(employee, attendance_date)

	def get_attendance(self, logs, *thresholds):
		"""Flexible check-in: expected end follows the check-in. Normal: core result with breaks
		deducted. Flexible timetable: minimum-work-time rules.

		HRMS v16 passes (absent, half day) thresholds, already halved on half holidays; v15 passes none.
		"""
		attendance_date = logs[0].shift_start.date()
		if is_one_punch(logs):
			logs = logs[:1]  # the same punch repeated is no check-out

		if self.is_flexi_checkin():
			result = flexi_checkin.evaluate(self, logs, lambda hours: self.status_for_hours(hours, *thresholds))
		elif not is_enabled("enable_timetable_rules"):
			status, hours, late_entry, early_exit, in_time, out_time = super().get_attendance(logs, *thresholds)
			result = frappe._dict(
				status=status, working_hours=hours, late_entry=late_entry, early_exit=early_exit,
				in_time=in_time, out_time=out_time, break_minutes=0, required_hours=None, remarks=None,
			)
		elif is_flexible(self):
			result = evaluate_flexible(self, logs, attendance_date, get_breaks(self))
		else:
			breaks = get_breaks(self)
			status, hours, late_entry, early_exit, in_time, out_time = super().get_attendance(logs, *thresholds)
			result = frappe._dict(
				status=status, working_hours=hours, late_entry=late_entry, early_exit=early_exit,
				in_time=in_time, out_time=out_time, break_minutes=0, required_hours=None, remarks=None,
			)
			if breaks and hours:
				intervals = worked_intervals(logs, self.determine_check_in_and_check_out, self.working_hours_calculation_based_on)
				window_start, _end = window_bounds(self, attendance_date)
				result.break_minutes = break_deduction_minutes(breaks, intervals, window_start)
				result.working_hours = max(0.0, round(hours - result.break_minutes / 60, 2))
				result.status = self.status_for_hours(result.working_hours, *thresholds)

		if not result.get("flexi") and result.late_entry and result.in_time:
			# minutes late against the shift start, for the attendance reports
			result.late_minutes = max(0, int((result.in_time - logs[0].shift_start).total_seconds() // 60))

		result.missing_punch = not (result.in_time and result.out_time)
		self.__dict__.setdefault("_attendance_details", {})[(logs[0].employee, attendance_date)] = result
		return (
			result.status, result.working_hours, bool(result.get("late_entry")),
			bool(result.get("early_exit")), result.in_time, result.out_time,
		)

	def status_for_hours(self, hours, absent_threshold=None, half_day_threshold=None):
		if absent_threshold is None:
			absent_threshold = flt(self.working_hours_threshold_for_absent)
		if half_day_threshold is None:
			half_day_threshold = flt(self.working_hours_threshold_for_half_day)
		if absent_threshold and hours < absent_threshold:
			return "Absent"
		if half_day_threshold and hours < half_day_threshold:
			return "Half Day"
		return "Present"

	def _process(self, logs):
		"""Core flow (v15 or v16) one employee-day at a time, then the Raysut fields on the Attendance
		it created. A day that fails is logged and left for the next run; the others go on. Core's
		absent marking comes last, without the employees whose day failed."""
		if self.is_day_start_flexible():
			return  # attendance/flexible.py marks these days from the Day Start windows
		days = {}
		for log in logs:
			days.setdefault((log["employee"], log["shift_start"]), []).append(log)
		self._failed_employees = set()
		self._marking_punches = True
		try:
			for (employee, shift_start), day_logs in days.items():
				self._attendance_details = {}
				try:
					super()._process(day_logs)
					self.update_attendance_details()
				except Exception:
					frappe.db.rollback()
					self._failed_employees.add(employee)
					frappe.log_error(f"Auto attendance failed for {employee} on {shift_start}, {self.name}"[:140])
		finally:
			self._marking_punches = False
		super()._process([])

	def get_assigned_employees(self, *args, **kwargs):
		"""Whom core marks absent: nobody while the punches are being marked."""
		if self.get("_marking_punches"):
			return []
		failed = self.get("_failed_employees") or ()
		return [e for e in super().get_assigned_employees(*args, **kwargs) if e not in failed]

	def evaluate_day(self, logs):
		"""get_attendance with the thresholds core would pass (v16 passes them, v15 does not)."""
		thresholds = ()
		if hasattr(ShiftType, "is_half_holiday"):
			thresholds = (flt(self.working_hours_threshold_for_absent), flt(self.working_hours_threshold_for_half_day))
			if self.is_half_holiday(logs[0].employee, logs[0].shift_start.date()):
				thresholds = tuple(value / 2 for value in thresholds)
		return self.get_attendance(logs, *thresholds)

	def mark_day(self, logs):
		"""Mark one employee-day again from its punches (rebuild.py), which are linked to this shift."""
		self._attendance_details = {}
		status, hours, late_entry, early_exit, in_time, out_time = self.evaluate_day(logs)
		attendance = mark_attendance_and_link_log(
			logs, status, logs[0].shift_start.date(), hours, late_entry, early_exit, in_time, out_time, self.name
		)
		if not attendance:  # core caught the reason and left it as a comment on the punches
			frappe.throw(_("Attendance could not be marked for {0} on {1}").format(logs[0].employee, logs[0].shift_start.date()))
		self.update_attendance_details()

	def update_attendance_details(self):
		details_by_day, self._attendance_details = self._attendance_details, {}
		for (employee, attendance_date), details in details_by_day.items():
			row = frappe.db.get_value(
				"Attendance",
				{"employee": employee, "attendance_date": attendance_date, "shift": self.name, "docstatus": 1},
				["name", "custom_is_holiday_work"],
			)
			if not row:
				continue
			attendance, holiday_work = row
			values = {
				"late_minutes": cint(details.get("late_minutes")),
				"required_work_hours": self.required_hours_for(attendance, details),
				"custom_missing_punch": 1 if details.missing_punch else 0,
			}
			if is_enabled("enable_timetable_rules") or details.get("flexi"):
				values.update(
					{
						"shift_mode": self.shift_mode or "Normal",
						"shift_pattern": get_shift_pattern(employee, self.name, attendance_date),
						"break_deducted_minutes": cint(details.break_minutes),
						"flexible_remarks": details.remarks,
					}
				)
			if details.get("flexi"):
				values.update(
					{
						"flexi_shift_applied": 1,
						"expected_checkout_time": details.expected_checkout_time,
						# work on a weekly off or holiday is all OT2, never short
						"under_time_minutes": 0 if holiday_work else details.under_time_minutes,
					}
				)
			frappe.db.set_value("Attendance", attendance, values, update_modified=False)
		if not frappe.flags.in_test:
			frappe.db.commit()  # nosemgrep - core commits the attendance itself; keep the details with it

	def required_hours_for(self, attendance, details):
		"""Never empty (the column does not take it): the day's own rule, else the shift's hours."""
		hours = details.required_hours if details.required_hours is not None else required_hours(self)
		if not hours:
			frappe.log_error(
				f"No required work hours: {attendance}"[:140],
				f"Attendance {attendance} was marked with 0 required hours: Shift Type {self.name} gives none.",
			)
		return flt(hours)


def get_shift_pattern(employee, shift_type, attendance_date):
	"""Shift Pattern behind the generated Shift Assignment for this employee/day, if any."""
	assignment = frappe.db.get_value(
		"Shift Assignment",
		{
			"employee": employee,
			"shift_type": shift_type,
			"docstatus": 1,
			"start_date": ("<=", attendance_date),
			"shift_pattern_assignment": ("is", "set"),
		},
		["shift_pattern_assignment", "end_date"],
		order_by="start_date desc",
		as_dict=True,
	)
	if not assignment or (assignment.end_date and assignment.end_date < attendance_date):
		return None
	return frappe.db.get_value("Shift Pattern Assignment", assignment.shift_pattern_assignment, "shift_pattern")
