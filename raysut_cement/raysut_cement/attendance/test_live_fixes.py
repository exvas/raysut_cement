# Copyright (c) 2026, sammish and contributors
# For license information, please see license.txt

"""The four problems found in the attendance of 25 Dec 2026, replayed with the real punch times:
the failing hourly run, punches outside the window, nights split over two days, and staff counted
Present on one (or a repeated) punch."""

from datetime import date, datetime
from unittest.mock import patch

import frappe

from raysut_cement.raysut_cement.attendance.flexible import process_flexible_attendance
from raysut_cement.raysut_cement.attendance.rebuild import rebuild_day, reprocess_attendance
from raysut_cement.raysut_cement.report.punches_to_review.punches_to_review import execute as review
from raysut_cement.raysut_cement.scheduling.test_scheduling import SchedulingTestCase

THU, FRI, SAT, SUN = date(2026, 9, 10), date(2026, 9, 11), date(2026, 9, 12), date(2026, 9, 13)
FIELDS = ["name", "status", "shift", "in_time", "out_time", "working_hours", "custom_missing_punch",
		  "required_work_hours", "custom_ot1_hours", "late_entry", "late_minutes"]


def at(day, clock):
	return datetime.combine(day, datetime.strptime(clock, "%H:%M:%S").time())


class TestLiveFixes(SchedulingTestCase):
	def setUp(self):
		super().setUp()
		self.policy = frappe.get_doc({
			"doctype": "OT Policy", "policy_name": f"RC PCI {frappe.generate_hash(length=4)}",
			"min_ot_minutes": 60, "max_ot1_hours": 4,
		}).insert()
		self.flex = self.timetable(
			"Flex", "05:00:00", "04:59:00", custom_is_flexible_shift=1, custom_day_start_time="05:00:00",
			custom_required_working_hours=8,
		)

	def timetable(self, *args, **kwargs):
		# not since 2025: core marks absents day by day from here
		return super().timetable(*args, **{"process_attendance_after": "2026-09-08", **kwargs})

	def general(self, **kwargs):
		return self.timetable("General", "07:00:00", "15:00:00", **{
			"custom_required_working_hours": 8, "ot_policy": self.policy.name,
			"begin_check_in_before_shift_start_time": 60, "allow_check_out_after_shift_end_time": 300, **kwargs,
		})

	def night(self):
		return self.timetable(
			"Night", "19:00:00", "07:00:00", custom_required_working_hours=8,
			begin_check_in_before_shift_start_time=60, allow_check_out_after_shift_end_time=300,
		)

	def staff(self, shift, *punches):
		employee = self.employee(default_shift=shift.name)
		for when in punches:
			self.punch(employee, when)
		return employee

	def day(self, employee, day):
		return frappe.db.get_value(
			"Attendance", {"employee": employee, "attendance_date": day, "docstatus": 1}, FIELDS, as_dict=True
		)

	def flexible(self, employee, start, end):
		process_flexible_attendance(start, end, employee=employee)

	# ------------------------------------------------------------ 1. the hourly run

	def test_fixed_shift_run_finishes_and_stores_required_hours(self):
		shift = self.general()
		employee = self.staff(shift, at(FRI, "07:00:00"), at(FRI, "15:30:00"))
		self.process(shift.name, at(SAT, "00:00:00"))
		self.assertEqual((self.day(employee, FRI).working_hours, self.day(employee, FRI).required_work_hours), (8.5, 8))

	def test_required_hours_left_empty_on_the_shift_are_its_length(self):
		shift = self.general(custom_required_working_hours=0)
		employee = self.staff(shift, at(FRI, "07:00:00"), at(FRI, "15:30:00"))
		self.process(shift.name, at(SAT, "00:00:00"))
		self.assertEqual(self.day(employee, FRI).required_work_hours, 8)

	def test_missing_required_hours_are_logged_and_the_run_goes_on(self):
		shift = self.general()
		employee = self.staff(shift, at(FRI, "07:00:00"), at(FRI, "15:30:00"))
		module = "raysut_cement.raysut_cement.overrides.shift_type.required_hours"
		with patch(module, return_value=None):
			self.process(shift.name, at(SAT, "00:00:00"))
		attendance = self.day(employee, FRI)
		self.assertEqual(attendance.status, "Present")
		logged = " ".join(str(c) for c in frappe.log_error.call_args_list)
		self.assertIn(attendance.name, logged)
		self.assertIn(shift.name, logged)

	def test_flexible_day_stores_required_hours(self):
		employee = self.staff(self.flex, at(FRI, "06:58:59"), at(FRI, "19:01:20"))
		self.flexible(employee, FRI, FRI)
		attendance = self.day(employee, FRI)
		self.assertEqual((attendance.working_hours, attendance.required_work_hours), (12.04, 8))

	def test_one_bad_employee_does_not_stop_the_others_or_get_absent(self):
		shift = self.general()
		bad = self.staff(shift, at(FRI, "07:00:00"), at(FRI, "15:00:00"))
		good = self.staff(shift, at(FRI, "07:00:00"), at(FRI, "15:00:00"))
		idle = self.staff(shift)
		original = type(shift).get_attendance

		def get_attendance(doc, logs, *args):
			if logs[0].employee == bad:
				raise ValueError("bad record")
			return original(doc, logs, *args)

		with patch.object(type(shift), "get_attendance", get_attendance), patch.object(frappe.db, "rollback"):
			self.process(shift.name, at(SUN, "23:00:00"))
		self.assertEqual(self.day(good, FRI).status, "Present")
		self.assertEqual(self.day(idle, FRI).status, "Absent")
		self.assertIsNone(self.day(bad, FRI))

	def test_a_failing_shift_does_not_raise(self):
		shift = self.general()
		with patch.object(type(shift), "get_employee_checkins", side_effect=ValueError("bad")), patch.object(frappe.db, "rollback"):
			self.process(shift.name, at(SAT, "00:00:00"))
		self.assertTrue(frappe.log_error.called)

	# ------------------------------------------------------------ 2. punches outside the window

	def test_wider_window_and_reprocess_give_the_expected_hours(self):
		shift = self.general()
		cases = {  # staff no: punches, hours before, hours after, OT after
			"50612": (["05:43:20", "05:45:23", "15:14:59"], 0, 9.53, 1.53),
			"50589": (["05:31:18", "06:59:35", "16:04:23"], 9.08, 10.55, 2.55),
			"50626": (["05:28:20", "05:28:23", "14:24:35", "16:01:01", "19:02:49"], 4.64, 13.57, 4),
			"50438": (["13:10:17", "13:10:39", "22:04:19", "22:04:21"], 0, 8.9, 0),
			"50036": (["07:49:27", "17:28:15"], 9.65, 9.65, 1.65),
		}
		staff = {no: self.staff(shift, *(at(FRI, p) for p in case[0])) for no, case in cases.items()}
		self.process(shift.name, at(SAT, "00:00:00"))
		before = {no: self.day(e, FRI) for no, e in staff.items()}
		for no, case in cases.items():
			self.assertEqual(before[no].working_hours, case[1], no)

		rows = review({"company": self.company, "from_date": FRI, "to_date": FRI, "employee": staff["50612"]})[1]
		self.assertEqual([(r["issue"], r["punches"]) for r in rows], [("Outside shift window", "05:43, 05:45")])

		shift.reload()
		shift.update({"begin_check_in_before_shift_start_time": 120, "allow_check_out_after_shift_end_time": 480})
		shift.save()
		for no, e in staff.items():
			reprocess_attendance(FRI, FRI, employee=e)
			after = self.day(e, FRI)
			self.assertEqual((after.working_hours, after.custom_ot1_hours, after.custom_missing_punch), (*cases[no][2:], 0), no)
		self.assertEqual(self.day(staff["50036"], FRI).name, before["50036"].name)  # left alone
		self.assertFalse(frappe.get_all("Employee Checkin", {"employee": ("in", list(staff.values())), "offshift": 1}))
		self.assertEqual(review({"company": self.company, "from_date": FRI, "to_date": FRI, "employee": staff["50612"]})[1], [])

	def test_reprocess_keeps_late_marking_and_leave(self):
		shift = self.general(enable_late_entry_marking=1, late_entry_grace_period=15)
		employee = self.staff(shift, at(FRI, "07:40:00"), at(FRI, "15:00:00"))
		reprocess_attendance(FRI, FRI, employee=employee)
		self.assertEqual((self.day(employee, FRI).late_entry, self.day(employee, FRI).late_minutes), (1, 40))

		frappe.db.set_value("Attendance", self.day(employee, FRI).name, "status", "On Leave")
		self.punch(employee, at(FRI, "17:00:00"))
		self.assertEqual(reprocess_attendance(FRI, FRI, employee=employee)["skipped"], 1)

	def test_reprocess_follows_a_changed_holiday_list(self):
		"""964, 25 Dec 2026: OT2 from the company's Friday off, then given a list without it."""
		def off_days(*days):
			return frappe.get_doc({
				"doctype": "Holiday List", "holiday_list_name": f"RC {frappe.generate_hash(length=6)}",
				"from_date": "2026-01-01", "to_date": "2026-12-31",
				"holidays": [{"holiday_date": d, "description": "Off", "weekly_off": 1} for d in days],
			}).insert().name

		friday_off, no_off = off_days(FRI), off_days(SUN)
		fields = ["name", "custom_is_holiday_work", "custom_ot1_hours", "custom_ot2_hours"]
		for shift, times, hours, ot1 in (
			(self.night(), (at(FRI, "18:54:53"), at(SAT, "07:03:53")), 12.15, 4.15),
			(self.general(), (at(FRI, "07:00:00"), at(FRI, "17:00:00")), 10, 2),
			(self.flex, (at(FRI, "07:00:00"), at(FRI, "17:00:00")), 10, 2),
		):
			with self.subTest(shift=shift.name):
				employee = self.staff(shift, *times)
				frappe.db.set_value("Employee", employee, "holiday_list", friday_off)

				def run():
					frappe.clear_cache(doctype="Employee")
					counts = reprocess_attendance(FRI, FRI, employee=employee)
					rows = frappe.get_all("Attendance", {"employee": employee, "docstatus": 1}, fields)
					self.assertEqual(len(rows), 1)
					return counts, rows[0]

				_counts, row = run()
				self.assertEqual((row.custom_is_holiday_work, row.custom_ot1_hours, row.custom_ot2_hours), (1, 0, hours))
				for holiday_list, expected in ((no_off, (0, ot1, 0)), (friday_off, (1, 0, hours))):
					frappe.db.set_value("Employee", employee, "holiday_list", holiday_list)
					counts, row = run()
					self.assertEqual(counts["updated"], 1)
					self.assertEqual((row.custom_is_holiday_work, row.custom_ot1_hours, row.custom_ot2_hours), expected)
					counts, again = run()  # and then it is settled
					self.assertEqual((counts["unchanged"], again.name), (1, row.name))

	def test_a_punch_without_any_shift_is_listed(self):
		employee = self.employee()
		self.punch(employee, at(FRI, "07:00:00"))
		rows = review({"company": self.company, "from_date": FRI, "to_date": FRI, "employee": employee})[1]
		self.assertEqual([r["issue"] for r in rows], ["No shift assigned"])

	# ------------------------------------------------------------ 3. nights

	NIGHTS = {  # staff no: check-in, check-out the next morning, hours
		"633": ("18:33:51", "05:00:22", 10.44), "693": ("18:01:11", "06:53:55", 12.88),
		"964": ("18:54:53", "07:03:53", 12.15), "1357": ("18:57:29", "07:02:35", 12.09),
	}

	def test_rostered_night_is_one_day_on_a_flexible_employee(self):
		night = self.night()
		for no, (check_in, check_out, hours) in self.NIGHTS.items():
			with self.subTest(no=no):
				employee = self.employee(default_shift=self.flex.name)
				self.assign_shift(employee, night.name, FRI)
				self.punch(employee, at(FRI, check_in))
				self.punch(employee, at(SAT, check_out))
				self.punch(employee, at(SAT, "18:58:00"))  # the next evening is a new day
				# the check-out must not be left behind by a run between the shift end and its window end
				self.process(night.name, at(SAT, "08:00:00"))
				self.assertIsNone(self.day(employee, FRI))
				self.process(night.name, at(SAT, "13:00:00"))
				self.flexible(employee, FRI, SAT)
				friday, saturday = self.day(employee, FRI), self.day(employee, SAT)
				self.assertEqual((friday.shift, friday.working_hours, friday.custom_missing_punch), (night.name, hours, 0))
				self.assertEqual((saturday.in_time, saturday.custom_missing_punch), (at(SAT, "18:58:00"), 1))

	def test_night_assigned_afterwards_is_corrected_by_reprocess(self):
		night = self.night()
		for no, (check_in, check_out, hours) in self.NIGHTS.items():
			with self.subTest(no=no):
				employee = self.staff(self.flex, at(FRI, check_in), at(SAT, check_out))
				self.flexible(employee, FRI, SAT)
				self.assertEqual(self.day(employee, FRI).custom_missing_punch, 1)
				self.assertEqual(self.day(employee, SAT).custom_missing_punch, 1)
				issues = review({"company": self.company, "from_date": FRI, "to_date": FRI, "employee": employee})[1]
				self.assertEqual([r["issue"] for r in issues], ["Possible night shift"])

				self.assign_shift(employee, night.name, FRI)
				reprocess_attendance(FRI, SAT, employee=employee)
				self.assertEqual((self.day(employee, FRI).working_hours, self.day(employee, FRI).custom_missing_punch), (hours, 0))
				self.assertIsNone(self.day(employee, SAT))  # it was only the night's check-out

	def test_night_before_a_fixed_day_shift(self):
		night, general = self.night(), self.general()
		employee = self.employee(default_shift=general.name)
		self.assign_shift(employee, night.name, FRI)
		for when in (at(FRI, "18:55:00"), at(SAT, "07:03:00")):
			self.punch(employee, when)
		self.process(night.name, at(SAT, "13:00:00"))
		self.process(general.name, at(SAT, "23:00:00"))
		self.assertEqual(self.day(employee, FRI).working_hours, 12.13)
		self.assertIsNone(self.day(employee, SAT))

	def test_double_shift_keeps_its_own_check_in(self):
		night, general = self.night(), self.general()
		employee = self.employee(default_shift=general.name)
		self.assign_shift(employee, night.name, FRI)
		for when in (at(FRI, "18:55:00"), at(SAT, "06:58:00"), at(SAT, "07:20:00"), at(SAT, "15:00:00")):
			self.punch(employee, when)
		self.process(night.name, at(SAT, "13:00:00"))
		self.process(general.name, at(SAT, "23:00:00"))
		self.assertEqual(self.day(employee, FRI).out_time, at(SAT, "06:58:00"))
		self.assertEqual(self.day(employee, SAT).in_time, at(SAT, "07:20:00"))

	def test_unrostered_evening_punch_is_not_paired(self):
		"""A day worker who missed the morning punch must not get night hours, only a review flag."""
		employee = self.staff(self.flex, at(FRI, "18:00:00"), at(SAT, "06:59:00"), at(SAT, "18:00:00"))
		self.flexible(employee, FRI, SAT)
		self.assertEqual((self.day(employee, FRI).working_hours, self.day(employee, FRI).custom_missing_punch), (0, 1))
		self.assertEqual(self.day(employee, SAT).working_hours, 11.02)

	def test_missed_punch_rebuilds_the_day(self):
		"""What an approved Missed Punch Request does: the punch is added, then the day is rebuilt."""
		night, general = self.night(), self.general()
		for shift, check_in, check_out, hours in (
			(general, at(FRI, "07:00:00"), at(FRI, "15:00:00"), 8), (self.flex, at(FRI, "07:00:00"), at(FRI, "16:00:00"), 9),
			(night, at(FRI, "18:55:00"), at(SAT, "07:03:00"), 12.13),
		):
			with self.subTest(shift=shift.name):
				employee = self.staff(shift, check_in)
				self.assertEqual(rebuild_day(employee, FRI), "created")
				first = self.day(employee, FRI)
				self.assertEqual(first.custom_missing_punch, 1)
				self.punch(employee, check_out)
				self.assertEqual(rebuild_day(employee, FRI), "updated")
				after = self.day(employee, FRI)
				self.assertEqual((after.working_hours, after.custom_missing_punch, after.required_work_hours), (hours, 0, 8))
				self.assertEqual(frappe.db.get_value("Attendance", first.name, "docstatus"), 2)

	# ------------------------------------------------------------ 4. missing punch

	def test_only_a_real_in_and_out_is_present_without_a_flag(self):
		cases = ((["14:09:44"], 1), (["15:00:40", "15:00:41", "15:00:50"], 1), (["07:00:00", "15:00:00"], 0))
		strict = self.general(working_hours_threshold_for_absent=4, working_hours_threshold_for_half_day=6)
		for shift in (self.general(), strict, self.flex):
			for punches, missing in cases:
				with self.subTest(shift=shift.name, punches=punches):
					employee = self.staff(shift, *(at(FRI, p) for p in punches))
					self.process(shift.name, at(SAT, "23:00:00"))
					self.flexible(employee, FRI, FRI)
					attendance = self.day(employee, FRI)
					# a shift with an absent threshold keeps its own status; the flag is set all the same
					status = "Absent" if missing and shift is strict else "Present"
					self.assertEqual((attendance.status, attendance.custom_missing_punch), (status, missing))
					self.assertEqual(attendance.working_hours, 0 if missing else 8)
					self.assertEqual(attendance.out_time is None, bool(missing))

	def test_repeated_punches_do_not_shorten_a_real_day(self):
		shift = self.general()
		employee = self.staff(shift, *(at(FRI, p) for p in ("06:59:00", "07:01:00", "14:58:00", "15:01:00")))
		self.process(shift.name, at(SAT, "00:00:00"))
		self.assertEqual((self.day(employee, FRI).in_time, self.day(employee, FRI).out_time), (at(FRI, "06:59:00"), at(FRI, "15:01:00")))

	def test_repeat_minutes_come_from_the_settings(self):
		frappe.db.set_single_value("Raysut Attendance Settings", "repeated_punch_minutes", 0)
		self.addCleanup(frappe.clear_document_cache, "Raysut Attendance Settings", "Raysut Attendance Settings")
		employee = self.staff(self.flex, at(FRI, "15:00:00"), at(FRI, "15:03:00"))
		self.flexible(employee, FRI, FRI)
		self.assertEqual(self.day(employee, FRI).custom_missing_punch, 0)

	def test_flexible_run_racing_another_is_not_an_error(self):
		from hrms.hr.doctype.attendance.attendance import DuplicateAttendanceError

		employee = self.staff(self.flex, at(FRI, "07:00:00"), at(FRI, "15:00:00"))
		path = "raysut_cement.raysut_cement.attendance.flexible.mark_day"
		with patch(path, side_effect=DuplicateAttendanceError("marked")), patch.object(frappe.db, "rollback"):
			result = process_flexible_attendance(FRI, FRI, employee=employee)
		self.assertEqual((result["skipped"], result["errors"]), (1, 0))
		self.assertFalse(frappe.log_error.called)
