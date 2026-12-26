# Copyright (c) 2026, sammish and contributors
# For license information, please see license.txt

"""The permission hook on punches, attendance, leave and missed punch requests.

Frappe 16 denies on anything falsy from a has_permission hook (15 took None as "no opinion"), so
the hook must answer True wherever the standard rules are to decide."""

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from raysut_cement.raysut_cement import access


class TestAccess(FrappeTestCase):
	def allowed(self, roles, doctype="Employee Checkin", condition="", **values):
		doc = frappe.new_doc(doctype)
		doc.update(values)
		with patch.object(access.frappe, "get_roles", return_value=roles), patch.object(
			access, "employee_condition", return_value=condition
		):
			return access.has_permission(doc, "create", "someone@example.com")

	def test_unrestricted_roles_are_let_through(self):
		for role in access.UNRESTRICTED:
			for doctype in access.SCOPED:
				self.assertIs(self.allowed([role], doctype), True, f"{role} {doctype}")

	def test_user_without_company_or_site_limit_is_let_through(self):
		for role in ("HR User", "Employee", access.MANAGER, access.HR):
			self.assertIs(self.allowed([role], employee="X"), True, role)

	def test_new_record_without_an_employee_is_let_through(self):
		self.assertIs(self.allowed([access.MANAGER], condition="select name from `tabEmployee`"), True)

	def test_employee_outside_the_limit_stays_denied(self):
		employee = frappe.db.get_value("Employee", {})
		inside = "select name from `tabEmployee`"
		self.assertIs(self.allowed([access.MANAGER], condition=inside, employee=employee), True)
		self.assertIs(self.allowed([access.MANAGER], condition=inside + " where 1 = 0", employee=employee), False)

	def test_missed_punch_request_stays_closed_to_others(self):
		self.assertIs(self.allowed(["Employee"], "Missed Punch Request"), False)
		self.assertIs(self.allowed(["Employee"], "Missed Punch Request", hod_user="someone@example.com"), True)
