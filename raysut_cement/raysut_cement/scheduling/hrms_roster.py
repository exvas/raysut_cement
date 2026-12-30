# Copyright (c) 2026, sammish and contributors
# For license information, please see license.txt

"""The HRMS Roster page (/hr/roster). It fills the cell of a holiday with "WO" and nothing else, so no
shift could be seen or added on Friday / Saturday, for anyone."""

import frappe
from frappe.utils import getdate
from hrms.api import roster as hrms_roster

from raysut_cement.raysut_cement.scheduling.roster import OFF, rostered


@frappe.whitelist()
def get_events(
	month_start: str, month_end: str, employee_filters: dict[str, str], shift_filters: dict[str, str]
) -> dict[str, list[dict]]:
	"""HRMS's events without the weekly offs of the holiday list: those days are open for a shift. An
	OFF given in a Shift Roster is shown, and a day with an active shift shows the shift."""
	events = hrms_roster.get_events(month_start, month_end, employee_filters, shift_filters)
	cells = rostered(list(events), month_start, month_end)

	def shown(employee, event, shifts):
		if not event.get("holiday"):
			return True
		day = getdate(event["holiday_date"])
		if any(getdate(s["start_date"]) <= day and (not s["end_date"] or day <= getdate(s["end_date"])) for s in shifts):
			return False
		return not event["weekly_off"] or cells.get((employee, day)) == OFF

	out = {}
	for employee, items in events.items():
		shifts = [e for e in items if e.get("shift_type") and e.get("status") == "Active"]
		out[employee] = [e for e in items if shown(employee, e, shifts)]
	return out
