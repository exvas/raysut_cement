# Copyright (c) 2026, sammish and contributors
# For license information, please see license.txt

"""A saved Shift Roster cuts off the shift the employee had: only what is assigned applies from then on."""

from datetime import date, datetime, time

import frappe
from frappe.utils import add_days, get_first_day, getdate, today
from hrms.hr.doctype.shift_assignment.shift_assignment import get_employee_shift

from raysut_cement.raysut_cement.attendance.rebuild import reprocess_attendance
from raysut_cement.raysut_cement.attendance.windows import get_shifts, shifts_by_day
from raysut_cement.raysut_cement.scheduling import generator, roster
from raysut_cement.raysut_cement.scheduling.hrms_roster import get_events
from raysut_cement.raysut_cement.scheduling.test_scheduling import SchedulingTestCase

NEXT = getdate(get_first_day(today(), d_months=2))  # a month wholly ahead
PAST = date(2026, 9, 1)


class TestRosterOverride(SchedulingTestCase):
	def setUp(self):
		super().setUp()
		self.day_shift = self.coded("RCD", "Day", "07:00:00", "15:00:00")
		self.night = self.coded("RCN", "Night", "19:00:00", "07:00:00")
		self.old = self.timetable("Old", "08:00:00", "16:00:00").name

	def coded(self, code, name, start, end):
		return self.timetable(name, start, end, custom_roster_code=code, custom_roster_company=self.company).name

	def roster(self, month, rows):
		"""rows: {employee: {day of the month: code}}"""
		doc = frappe.get_doc({"doctype": "Shift Roster", "company": self.company, "from_date": month})
		self.fill(doc, rows)
		return doc.insert()

	def fill(self, doc, rows):
		doc.set("employees", [
			{"employee": employee, **{f"d{n}": code for n, code in cells.items()}} for employee, cells in rows.items()
		])

	def open_ended(self, employee, start, shift=None):
		doc = self.assign_shift(employee, shift or self.old, start)
		doc.end_date = None
		doc.save()
		return doc

	def active(self, employee):
		"""[(shift, first day, last day)] in force"""
		return [
			(a.shift_type, a.start_date, a.end_date)
			for a in frappe.get_all(
				"Shift Assignment", {"employee": employee, "docstatus": 1, "status": "Active"},
				["shift_type", "start_date", "end_date"], order_by="start_date",
			)
		]

	def on(self, employee, day):
		return shifts_by_day(get_shifts(), day, day, employee).get((employee, getdate(day)))

	def d(self, n, month=NEXT):
		return month.replace(day=n)

	def test_roster_replaces_the_shift_already_there(self):
		employee = self.employee()
		old = self.assign_shift(employee, self.old, self.d(1), self.d(5))
		doc = self.roster(NEXT, {employee: {n: "RCD" for n in range(1, 6)}})
		self.assertEqual(self.active(employee), [(self.day_shift, self.d(1), self.d(5))])
		self.assertEqual(frappe.db.get_value("Shift Assignment", old.name, ["docstatus", "status"]), (1, "Inactive"))
		self.assertIn("1 earlier", doc.last_applied)

	def test_the_old_shift_is_cut_off_where_the_roster_starts(self):
		employee = self.employee()
		self.open_ended(employee, add_days(NEXT, -3))
		self.roster(NEXT, {employee: {5: "RCD", 6: "RCD", 7: "OFF", 10: "RCN"}})
		self.assertEqual(self.active(employee), [
			(self.old, add_days(NEXT, -3), self.d(4)),
			(self.day_shift, self.d(5), self.d(6)),
			(self.night, self.d(10), self.d(10)),
		])

	def test_saving_again_changes_nothing_more(self):
		employee = self.employee()
		self.open_ended(employee, self.d(1))
		doc = self.roster(NEXT, {employee: {1: "RCD", 2: "RCD"}})
		before, count = self.active(employee), frappe.db.count("Shift Assignment", {"employee": employee})
		doc.save()
		self.assertEqual((self.active(employee), frappe.db.count("Shift Assignment", {"employee": employee})), (before, count))

	def test_a_default_shift_is_cut_off_too(self):
		employee = self.employee(default_shift=self.old)
		doc = self.roster(NEXT, {employee: {5: "RCD", 6: "OFF", 7: "RCD"}})
		self.assertFalse(frappe.db.get_value("Employee", employee, "default_shift"))
		self.assertEqual(self.active(employee), [
			(self.old, date(2025, 1, 1), self.d(4)), (self.day_shift, self.d(5), self.d(5)), (self.day_shift, self.d(7), self.d(7)),
		])
		# HRMS's own lookup, as a punch arrives
		for n, shift in ((4, self.old), (6, None), (7, self.day_shift), (8, None)):
			found = get_employee_shift(employee, datetime.combine(self.d(n), time(9)), True)
			self.assertEqual(found.shift_type.name if found else None, shift, n)
		doc.delete()
		self.assertEqual({self.on(employee, self.d(n)) for n in (1, 5, 6, 7, 20)}, {self.old})
		self.assertEqual(self.active(employee)[-1][2], None)

	def test_work_on_an_off_day_is_ot2_by_the_rostered_shift(self):
		employee = self.employee(default_shift=self.old)
		self.roster(PAST, {employee: {7: "RCD", 8: "OFF", 9: "RCD"}})
		for clock in ("07:00", "15:00"):
			self.punch(employee, datetime.fromisoformat(f"2026-09-08 {clock}:00"))
		self.process(self.day_shift, datetime(2026, 9, 10))
		att = frappe.db.get_value("Attendance", {"employee": employee, "attendance_date": "2026-09-08", "docstatus": 1},
								  ["shift", "status", "custom_ot2_hours", "custom_is_holiday_work"], as_dict=True)
		self.assertEqual((att.shift, att.status, att.custom_ot2_hours, att.custom_is_holiday_work), (self.day_shift, "Present", 8, 1))

	def test_an_off_day_without_punches_is_not_absent(self):
		employee = self.employee(default_shift=self.old)
		self.roster(PAST, {employee: {7: "RCD", 8: "OFF", 9: "RCD"}})
		for shift in (self.day_shift, self.old):
			self.process(shift, datetime(2026, 9, 12))
		self.assertIsNone(self.attendance(employee, date(2026, 9, 8)))
		self.assertIsNone(self.attendance(employee, date(2026, 9, 10)))

	def test_hrms_roster_page_leaves_weekly_offs_open(self):
		off, worked, holiday = self.d(5), self.d(6), self.d(7)
		name = f"RC Offs {frappe.generate_hash(length=4)}"
		frappe.get_doc({"doctype": "Holiday List", "holiday_list_name": name, "from_date": f"{NEXT.year}-01-01",
						"to_date": f"{NEXT.year}-12-31", "holidays": [
			{"holiday_date": off, "description": "Friday", "weekly_off": 1},
			{"holiday_date": worked, "description": "Saturday", "weekly_off": 1},
			{"holiday_date": holiday, "description": "National Day", "weekly_off": 0}]}).insert()
		employee = self.employee(holiday_list=name)
		self.assign_shift(employee, self.night, worked)

		def shown():
			events = get_events(str(NEXT), str(self.d(28)), {"company": self.company}, {})[employee]
			return [getdate(e["holiday_date"]) for e in events if e.get("holiday")], [e["shift_type"] for e in events if e.get("shift_type")]

		self.assertEqual(shown(), ([holiday], [self.night]))
		self.assertEqual(frappe.get_hooks("override_whitelisted_methods")["hrms.api.roster.get_events"][-1],
						 f"{get_events.__module__}.get_events")
		self.roster(NEXT, {employee: {5: "OFF"}})
		self.assertIn(off, shown()[0])

	def test_a_row_taken_out_gets_the_old_shift_back_a_cleared_cell_does_not(self):
		employee, other = self.employee(), self.employee()
		for e in (employee, other):
			self.assign_shift(e, self.old, self.d(1), self.d(4))
		doc = self.roster(NEXT, {e: {1: "RCD", 2: "RCD", 3: "RCD"} for e in (employee, other)})
		self.fill(doc, {employee: {1: "RCD", 2: "RCD"}})
		doc.save()
		self.assertEqual([self.on(employee, self.d(n)) for n in (1, 2, 3, 4)], [self.day_shift] * 2 + [None] * 2)
		self.assertEqual({self.on(other, self.d(n)) for n in (1, 2, 3, 4)}, {self.old})

	def test_deleting_the_roster_gives_the_old_shifts_back(self):
		employee = self.employee()
		self.open_ended(employee, self.d(1))
		doc = self.roster(NEXT, {employee: {2: "RCD", 3: "OFF", 5: "RCN"}})
		doc.delete()
		self.assertEqual({self.on(employee, self.d(n)) for n in range(1, 8)}, {self.old})

	def test_the_roster_saved_last_wins(self):
		employee = self.employee()
		first = self.roster(NEXT, {employee: {n: "RCD" for n in range(1, 6)}})
		self.roster(NEXT, {employee: {2: "RCN", 3: "OFF"}})
		self.assertEqual([self.on(employee, self.d(n)) for n in range(1, 6)],
						 [self.day_shift, self.night, self.night, self.day_shift, self.day_shift])
		self.assertFalse(any(start <= self.d(3) <= end for _s, start, end in self.active(employee)))
		frappe.db.set_value("Shift Roster", first.name, "modified", add_days(today(), -1), update_modified=False)
		self.assertEqual(roster.rostered_days(employee, NEXT.year)[self.d(3)], "OFF")
		self.assertEqual(roster.rostered_days(employee, NEXT.year)[self.d(2)], "RCN")
		first.reload()
		first.save()
		self.assertEqual({self.on(employee, self.d(n)) for n in range(1, 6)}, {self.day_shift})

	def test_a_row_that_fails_keeps_its_old_shift_and_the_others_go_on(self):
		bad, good = self.employee(), self.employee()
		for e in (bad, good):
			self.assign_shift(e, self.old, self.d(1), self.d(3))
		frappe.db.set_value("Employee", bad, "status", "Inactive")
		doc = self.roster(NEXT, {bad: {1: "RCD"}, good: {1: "RCD"}})
		self.assertEqual(self.active(bad), [(self.old, self.d(1), self.d(3))])
		self.assertEqual(self.on(good, self.d(1)), self.day_shift)
		self.assertIn(bad, doc.last_applied)

	def test_pattern_shifts_give_way_and_do_not_come_back(self):
		employee = self.employee()
		pattern = self.pattern("Day", 1, [(1, "Day 1", self.old)])
		schedule = self.schedule(pattern.name, today(), horizon=100, assign_to="Employee", employee=employee)
		self.roster(NEXT, {employee: {2: "RCD", 3: "OFF"}})
		schedule.reload()
		generator.generate(schedule)
		self.assertEqual([self.on(employee, self.d(n)) for n in (1, 2, 3, 4)], [self.old, self.day_shift, self.day_shift, self.old])
		self.assertFalse(any(start <= self.d(3) <= end for _s, start, end in self.active(employee)))

	def test_a_month_with_punches_can_be_rostered_again(self):
		employee = self.employee()
		doc = self.roster(PAST, {employee: {7: "RCD", 8: "RCD"}})
		for clock in ("07:00", "15:00"):
			self.punch(employee, datetime.fromisoformat(f"2026-09-07 {clock}:00"))
		self.process(self.day_shift, datetime(2026, 9, 8))
		self.assertEqual(self.attendance(employee, date(2026, 9, 7)).status, "Present")
		self.fill(doc, {employee: {7: "RCN", 8: "RCD"}})
		doc.save()
		self.assertEqual(self.on(employee, date(2026, 9, 7)), self.night)
		self.assertNotIn("Cannot cancel", doc.last_applied)

	def test_past_days_keep_the_roster_after_hrms_expires_it(self):
		from hrms.hr.doctype.shift_assignment.shift_assignment import mark_expired_shift_assignments_as_inactive

		employee = self.employee(default_shift=self.old)
		self.assign_shift(employee, self.night, date(2026, 9, 7), date(2026, 9, 9))
		mark_expired_shift_assignments_as_inactive()  # the earlier one had ended already
		self.roster(PAST, {employee: {n: "RCD" for n in range(1, 9)}})
		mark_expired_shift_assignments_as_inactive()
		self.assertEqual(self.active(employee), [])
		self.assertEqual([self.on(employee, date(2026, 9, n)) for n in (1, 7, 8, 9, 10)],
						 [self.day_shift] * 3 + [None, None])
		self.assertEqual(self.on(employee, date(2026, 8, 31)), self.old)
		for clock in ("07:00", "15:00"):
			self.punch(employee, datetime.fromisoformat(f"2026-09-07 {clock}:00"))
		reprocess_attendance("2026-09-07", "2026-09-07", employee)
		self.assertTrue(self.attendance(employee, date(2026, 9, 7), self.day_shift))
