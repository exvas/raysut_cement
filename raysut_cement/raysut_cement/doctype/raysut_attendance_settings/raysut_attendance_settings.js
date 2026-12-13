// Copyright (c) 2026, sammish and contributors
// For license information, please see license.txt

frappe.ui.form.on("Raysut Attendance Settings", {
	refresh(frm) {
		frm.add_custom_button(__("Send Attendance Email Now"), () => {
			frappe.prompt(
				{ fieldname: "date", label: __("Attendance of"), fieldtype: "Date", reqd: 1, default: frappe.datetime.add_days(frappe.datetime.get_today(), -1) },
				({ date }) => {
					frappe.call({
						method: "raysut_cement.raysut_cement.daily_email.send_now",
						args: { date },
						freeze: true,
						callback: ({ message }) => {
							const sent = (message && message.sent) || [];
							frappe.msgprint(sent.length ? sent.join("<br>") : __("Nothing sent: add a location row with recipients first."), __("Attendance Email"));
						},
					});
				},
				__("Send the daily attendance email")
			);
		});
	},
});
