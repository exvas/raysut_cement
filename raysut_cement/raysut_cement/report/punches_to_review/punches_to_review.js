// Copyright (c) 2026, sammish and contributors
// For license information, please see license.txt

frappe.query_reports["Punches to Review"] = {
	filters: [
		{ fieldname: "company", label: __("Company"), fieldtype: "Link", options: "Company", reqd: 1, default: frappe.defaults.get_user_default("Company") },
		{ fieldname: "from_date", label: __("From Date"), fieldtype: "Date", reqd: 1, default: frappe.datetime.add_days(frappe.datetime.get_today(), -1) },
		{ fieldname: "to_date", label: __("To Date"), fieldtype: "Date", reqd: 1, default: frappe.datetime.get_today() },
		{ fieldname: "issue", label: __("Issue"), fieldtype: "Select", options: "\nNo shift assigned\nOutside shift window\nPossible night shift\nNot in the attendance" },
		{ fieldname: "branch", label: __("Branch"), fieldtype: "Link", options: "Branch" },
		{
			fieldname: "department", label: __("Department"), fieldtype: "Link", options: "Department",
			get_query: () => ({ filters: { company: frappe.query_report.get_filter_value("company") } }),
		},
		{
			fieldname: "employee", label: __("Employee"), fieldtype: "Link", options: "Employee",
			get_query: () => ({ filters: { company: frappe.query_report.get_filter_value("company") } }),
		},
	],
};
