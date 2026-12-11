# Copyright (c) 2026, sammish and contributors
# For license information, please see license.txt

import datetime

import frappe
from frappe.tests.utils import FrappeTestCase

from raysut_cement.raysut_cement.report.attendance_exceptions import early_minutes, late_minutes

FIXED = frappe._dict(start_time="07:30:00", end_time="15:00:00", late_entry_grace_period=0, early_exit_grace_period=0)
NIGHT = frappe._dict(start_time="22:00:00", end_time="06:00:00", late_entry_grace_period=10, early_exit_grace_period=0)
FLEXI = frappe._dict(start_time="07:00:00", end_time="15:00:00", enable_flexible_checkin=1, flexi_checkin_until="10:00:00")


def day(in_time=None, out_time=None, **kw):
	return frappe._dict(in_time=in_time, out_time=out_time, **kw)


def at(h, m, d=12):
	return datetime.datetime(2026, 10, d, h, m)


class TestAttendanceExceptions(FrappeTestCase):
	def test_late_after_shift_start(self):
		self.assertEqual(late_minutes(day(at(8, 44)), FIXED), 74)
		self.assertEqual(late_minutes(day(at(7, 20)), FIXED), 0)

	def test_late_within_grace_is_not_late(self):
		self.assertEqual(late_minutes(day(at(22, 8)), NIGHT), 0)
		self.assertEqual(late_minutes(day(at(22, 15)), NIGHT), 15)

	def test_flexi_checkin_is_late_only_after_its_limit(self):
		self.assertEqual(late_minutes(day(at(9, 50)), FLEXI), 0)
		self.assertEqual(late_minutes(day(at(10, 20)), FLEXI), 20)

	def test_early_before_shift_end(self):
		self.assertEqual(early_minutes(day(at(7, 1), at(13, 4)), FIXED), 116)
		self.assertEqual(early_minutes(day(at(7, 1), at(15, 5)), FIXED), 0)

	def test_overnight_checkout_next_morning(self):
		self.assertEqual(early_minutes(day(at(22, 0), at(5, 30, 13)), NIGHT), 30)

	def test_flexi_checkin_early_against_expected_checkout(self):
		r = day(at(8, 0), at(15, 30), expected_checkout_time=at(16, 0))
		self.assertEqual(early_minutes(r, FLEXI), 30)

	def test_no_early_on_a_missing_punch_or_flexible_day(self):
		self.assertEqual(early_minutes(day(at(7, 0), None, custom_missing_punch=1), FIXED), 0)
		self.assertEqual(late_minutes(day(at(11, 0)), frappe._dict(FIXED, custom_is_flexible_shift=1)), 0)
