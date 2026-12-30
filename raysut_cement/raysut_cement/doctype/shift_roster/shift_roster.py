# Copyright (c) 2026, sammish and contributors
# For license information, please see license.txt

"""A month's shift roster for a company (or one department / branch). See scheduling/roster.py."""

import frappe
from frappe.model.document import Document
from frappe.model.naming import make_autoname
from frappe.utils import getdate

from raysut_cement.raysut_cement.scheduling import roster


class ShiftRoster(Document):
	def autoname(self):
		abbr = frappe.get_cached_value("Company", self.company, "abbr") or "X"
		self.name = make_autoname(f"ROSTER-{abbr}-{getdate(self.from_date).strftime('%Y-%m')}-.##")

	def validate(self):
		roster.validate(self)
		month = getdate(self.from_date).strftime("%b %Y")
		self.title = f"{month} - {self.department or self.branch or self.company}"

	def on_update(self):
		# saving makes it live: assignments, OFF days and the employees' roster holiday lists
		result = roster.apply(self)
		lines = [
			f"{result['assignments']} shift assignments ({result['replaced']} earlier ones replaced), {result['off_days']} OFF days, "
			f"{result['absents_cleared']} absents on OFF days cleared."
		] + result["errors"][:20]
		self.db_set("last_applied", "\n".join(lines), update_modified=False)
		if result["errors"]:
			frappe.msgprint("<br>".join(result["errors"][:20]), title=frappe._("Some days could not be assigned"), indicator="orange")

	def on_trash(self):
		for row in self.employees:
			roster.remove_assignments(self.name, row.employee)
			# the shifts it had replaced apply again
			roster.give_back(self.name, row.employee, set(roster.cells(row, roster.days_of(self))), set())

	def after_delete(self):
		# without this roster, its days go back to the usual weekly offs
		for row in self.employees:
			for year in {getdate(self.from_date).year, getdate(self.to_date).year}:
				roster.rebuild_holidays(row.employee, year, self.company)
