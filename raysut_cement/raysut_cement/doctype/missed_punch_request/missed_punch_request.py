# Copyright (c) 2026, sammish and contributors
# For license information, please see license.txt

"""A punch the clock never got (forgot to punch in or out): approved by the employee's reporting
manager (HOD), then by HR. Approval adds the punch and rebuilds that day's attendance; cancelling
takes the punch away again. The workflow is set up by access.setup()."""

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import add_days, get_datetime, getdate

from raysut_cement.raysut_cement.attendance.rebuild import rebuild_day


class MissedPunchRequest(Document):
	def validate(self):
		punch_day = get_datetime(self.punch_time).date()
		if not getdate(self.attendance_date) <= punch_day <= getdate(add_days(self.attendance_date, 1)):
			frappe.throw(_("The time must be on the attendance date (or the next morning for a night shift)"))
		if get_datetime(self.punch_time) > get_datetime():
			frappe.throw(_("The time cannot be in the future"))
		self.hod_user = None
		if self.hod and self.hod != self.employee:
			self.hod_user = frappe.db.get_value("Employee", self.hod, "user_id")
		duplicate = frappe.db.exists(
			"Missed Punch Request",
			{"employee": self.employee, "attendance_date": self.attendance_date, "log_type": self.log_type,
			 "docstatus": ("<", 2), "status": ("!=", "Rejected"), "name": ("!=", self.name)},
		)
		if duplicate:
			frappe.throw(_("{0} already asks for this punch").format(duplicate))

	def on_submit(self):
		checkin = frappe.get_doc({
			"doctype": "Employee Checkin",
			"employee": self.employee,
			"time": self.punch_time,
			"log_type": self.log_type,
			"device_id": f"Missed Punch {self.name}",
		})
		checkin.flags.ignore_permissions = True
		checkin.insert()
		self.db_set("employee_checkin", checkin.name)
		rebuild_day(self.employee, self.attendance_date)

	def on_cancel(self):
		checkin = self.employee_checkin
		if checkin and frappe.db.exists("Employee Checkin", checkin):
			self.db_set("employee_checkin", None)  # the link would block the delete
			frappe.db.set_value("Employee Checkin", checkin, "attendance", None)
			frappe.delete_doc("Employee Checkin", checkin, ignore_permissions=True)
		rebuild_day(self.employee, self.attendance_date)
