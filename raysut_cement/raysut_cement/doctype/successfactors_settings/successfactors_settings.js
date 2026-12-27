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
		if (frm.doc.auth_method === "OAuth 2.0") {
			frm.add_custom_button(__("Set Private Key"), () => set_private_key(frm));
		}
	},
	auth_method(frm) {
		frm.refresh();
	},
});

function set_private_key(frm) {
	const dialog = new frappe.ui.Dialog({
		title: __("Set Private Key"),
		fields: [
			{
				fieldname: "private_key",
				fieldtype: "Small Text",
				label: __("Private Key"),
				reqd: 1,
				description: __("Paste the whole key file from SuccessFactors, with the certificate if it is there"),
			},
		],
		primary_action_label: __("Save"),
		primary_action({ private_key }) {
			const store = () =>
				frappe.call({
					method: "raysut_cement.raysut_cement.doctype.successfactors_settings.successfactors_settings.set_private_key",
					args: { private_key },
					freeze: true,
					callback: ({ message }) => {
						dialog.hide();
						frm.reload_doc();
						frappe.show_alert({ message: __("Private key saved: {0}", [message]), indicator: "green" });
					},
				});
			frm.is_dirty() ? frm.save().then(store) : store();
		},
	});
	dialog.onhide = () => dialog.set_value("private_key", "");
	dialog.show();
}
