// "Process Attendance" on the Attendance list (Flexible Shift & Overtime)

const raysut_attendance_listview = frappe.listview_settings["Attendance"] || {};
const core_attendance_onload = raysut_attendance_listview.onload;

frappe.listview_settings["Attendance"] = Object.assign(raysut_attendance_listview, {
	onload(listview) {
		core_attendance_onload && core_attendance_onload(listview);
		if (frappe.boot.raysut_features?.enable_flexible_overtime === false) return;
		if (!frappe.user.has_role(["System Manager", "HR Manager"])) return;

		listview.page.add_inner_button(__("Process Attendance"), () => {
			const dialog = new frappe.ui.Dialog({
				title: __("Process Attendance"),
				fields: [
					{ fieldname: "from_date", fieldtype: "Date", label: __("From Date"), reqd: 1,
						default: frappe.datetime.add_days(frappe.datetime.get_today(), -3) },
					{ fieldname: "to_date", fieldtype: "Date", label: __("To Date"), reqd: 1,
						default: frappe.datetime.get_today() },
					{ fieldname: "employee", fieldtype: "Link", options: "Employee", label: __("Employee"),
						description: __("Leave empty for every employee") },
					{ fieldname: "reprocess", fieldtype: "Check", label: __("Re-process submitted attendance"),
						description: __("Every shift type: days whose punches, shift or roster changed are cancelled and marked again; days that are still right, leaves and attendance entered by hand stay. Unticked: only unmarked days on flexible shifts.") },
				],
				primary_action_label: __("Process"),
				primary_action(values) {
					dialog.hide();
					frappe.call({
						method: "raysut_cement.raysut_cement.attendance.flexible.run_flexible_attendance",
						args: values,
						freeze: true,
						callback({ message }) {
							if (message?.queued) {
								frappe.show_alert({ message: __("Processing in the background"), indicator: "blue" });
							} else if (message) {
								frappe.msgprint(__("Created {0}, updated {1}, removed {2}, unchanged {3}, skipped {4}, errors {5}",
									[message.created, message.updated, message.cancelled || 0, message.unchanged || 0, message.skipped, message.errors]));
								listview.refresh();
							}
						},
					});
				},
			});
			dialog.show();
		});
	},
});
