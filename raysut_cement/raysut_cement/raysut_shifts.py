# Copyright (c) 2026, sammish and contributors
# For license information, please see license.txt

"""Raysut's shifts as HR set them out (meeting with Ahmed Al Hilali, 13 Dec 2026).

General 07:00-15:00 (15 minutes grace, the only shift with one), A 07:00-15:00, B 15:00-23:00,
C 23:00-07:00, and the rostered 12-hour Day 07:00-19:00 / Night 19:00-07:00 (8 hours plus up to
4 hours OT1). General is the old "Fixed 07:30-15:00" renamed, so its staff and history follow.
Safe to run again.
"""

import frappe
from frappe.utils import nowdate

OLD_GENERAL = "Fixed 07:30-15:00"
GENERAL = "General 07:00-15:00"
OT_POLICY = "Raysut Standard OT"

# name -> (start, end, required hours, grace minutes)
SHIFTS = {
	GENERAL: ("07:00:00", "15:00:00", 8, 15),
	"Shift A": ("07:00:00", "15:00:00", 8, 0),
	"Shift B": ("15:00:00", "23:00:00", 8, 0),
	"Shift C": ("23:00:00", "07:00:00", 8, 0),
	"Day 12h 07:00-19:00": ("07:00:00", "19:00:00", 8, 0),
	"Night 12h 19:00-07:00": ("19:00:00", "07:00:00", 8, 0),
}


@frappe.whitelist(methods=["POST"])
def setup():
	frappe.only_for("System Manager")
	result = []
	if frappe.db.exists("Shift Type", OLD_GENERAL) and not frappe.db.exists("Shift Type", GENERAL):
		# links follow the rename: employees' default shift, attendance, assignments
		frappe.rename_doc("Shift Type", OLD_GENERAL, GENERAL, force=True)
		result.append(f"renamed {OLD_GENERAL} to {GENERAL}")
	policy = OT_POLICY if frappe.db.exists("OT Policy", OT_POLICY) else None

	for name, (start, end, hours, grace) in SHIFTS.items():
		values = {
			"start_time": start,
			"end_time": end,
			"custom_is_flexible_shift": 0,
			"custom_required_working_hours": hours,
			"enable_flexible_checkin": 0,  # General had flexi check-in until 10:00; HR now wants a plain shift
			"enable_late_entry_marking": 1 if grace else 0,
			"late_entry_grace_period": grace,
			"ot_policy": policy,
		}
		if frappe.db.exists("Shift Type", name):
			doc = frappe.get_doc("Shift Type", name)
			doc.update(values)
			doc.save(ignore_permissions=True)
			result.append(f"updated {name}")
		else:
			frappe.get_doc({
				"doctype": "Shift Type",
				"__newname": name,
				"enable_auto_attendance": 1,
				"process_attendance_after": nowdate(),
				"determine_check_in_and_check_out": "Alternating entries as IN and OUT during the same shift",
				"working_hours_calculation_based_on": "First Check-in and Last Check-out",
				"begin_check_in_before_shift_start_time": 60,
				# punches up to 5 hours after the end still belong to the shift, so overtime counts
				"allow_check_out_after_shift_end_time": 300,
				**values,
			}).insert(ignore_permissions=True)
			result.append(f"created {name}")
	frappe.db.commit()
	return {
		"done": result,
		"on_general": frappe.db.count("Employee", {"default_shift": GENERAL, "status": "Active"}),
	}
