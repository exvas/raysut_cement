# Copyright (c) 2026, sammish and contributors
# For license information, please see license.txt

"""A new number on a saved Single opens as 0, which would switch it off at the next save."""

import frappe

DOCTYPE = "Raysut Attendance Settings"


def execute():
	if frappe.db.get_singles_dict(DOCTYPE).get("repeated_punch_minutes") is None:
		frappe.db.set_single_value(DOCTYPE, "repeated_punch_minutes", 5)
