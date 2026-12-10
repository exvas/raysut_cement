// Copyright (c) 2026, sammish and contributors
// For license information, please see license.txt

frappe.ui.form.on("Missed Punch Request", {
	setup(frm) {
		frm.set_query("employee", () => ({ filters: { status: "Active" } }));
	},
	attendance_date(frm) {
		// start the time on the attendance date; the user changes only the clock time
		if (frm.doc.attendance_date && !frm.doc.punch_time) {
			frm.set_value("punch_time", `${frm.doc.attendance_date} ${frm.doc.log_type === "OUT" ? "15:00:00" : "07:00:00"}`);
		}
	},
});
