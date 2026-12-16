// Copyright (c) 2026, sammish and contributors
// For license information, please see license.txt

frappe.ui.form.on("SuccessFactors Settings", {
	refresh(frm) {
		frm.add_custom_button(__("Test Connection"), () => {
			const run = () =>
				frappe.call({
					method: "raysut_cement.raysut_cement.doctype.successfactors_settings.successfactors_settings.test_connection",
					freeze: true,
					freeze_message: __("Calling SuccessFactors from the server..."),
					callback: ({ message }) => {
						frm.reload_doc();
						frappe.msgprint({
							title: message.ok ? __("Connected") : __("Not connected yet"),
							indicator: message.ok ? "green" : "orange",
							message: `${frappe.utils.escape_html(message.status).replace(/\n/g, "<br>")}<br><br>${__("This server's outgoing IP")}: <b>${message.outgoing_ip || "?"}</b>`,
						});
					},
				});
			frm.is_dirty() ? frm.save().then(run) : run();
		});
	},
});
