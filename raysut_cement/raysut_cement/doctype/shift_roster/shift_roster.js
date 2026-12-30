// Copyright (c) 2026, sammish and contributors
// For license information, please see license.txt

// The roster grid: employees down, the month's days across; each cell a roster code or OFF.
// Click a cell to change it; tick rows and use Fill Shift / Set Off Days for many at once.

const ROSTER = "raysut_cement.raysut_cement.scheduling.roster";
const OFF = "OFF";
const WEEKDAYS = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"];

frappe.ui.form.on("Shift Roster", {
	setup(frm) {
		frm.set_query("department", () => ({ filters: { company: frm.doc.company } }));
	},
	refresh(frm) {
		frm.roster_selected = frm.roster_selected || new Set();
		load_codes(frm).then(() => render(frm));
		frm.add_custom_button(__("Get Employees"), () => get_employees(frm), __("Roster"));
		frm.add_custom_button(__("Fill Shift"), () => fill_shift(frm), __("Roster"));
		frm.add_custom_button(__("Set Off Days"), () => set_off_days(frm), __("Roster"));
		frm.add_custom_button(__("Clear Cells"), () => clear_cells(frm), __("Roster"));
		if (!frm.is_new()) {
			frm.add_custom_button(__("Copy Previous Month"), () => copy_previous(frm), __("Roster"));
			frm.add_custom_button(__("Download Excel"), () => {
				window.open(`/api/method/${ROSTER}.download_excel?roster=${encodeURIComponent(frm.doc.name)}`);
			}, __("Excel"));
			frm.add_custom_button(__("Upload Excel"), () => upload_excel(frm), __("Excel"));
		}
	},
	company(frm) {
		frm.roster_codes = null;
		load_codes(frm).then(() => render(frm));
	},
	from_date(frm) {
		render(frm);
	},
});

function load_codes(frm) {
	if (!frm.doc.company) return Promise.resolve();
	if (frm.roster_codes) return Promise.resolve();
	return frappe.call({ method: `${ROSTER}.get_codes`, args: { company: frm.doc.company } }).then(({ message }) => {
		frm.roster_codes = message || [];
	});
}

function month_days(frm) {
	if (!frm.doc.from_date) return [];
	const start = moment(frm.doc.from_date).startOf("month");
	const days = [];
	for (let d = start.clone(); d.month() === start.month(); d.add(1, "day")) days.push(d.clone());
	return days;
}

function code_title(frm, code) {
	if (code === OFF) return __("Off");
	const c = (frm.roster_codes || []).find((x) => x.code === code);
	return c ? c.shift : code;
}

function render(frm) {
	const wrapper = frm.get_field("roster_html").$wrapper;
	const days = month_days(frm);
	if (!frm.doc.company || !days.length) {
		wrapper.html(`<p class="text-muted">${__("Choose the company and month, then Roster > Get Employees.")}</p>`);
		return;
	}
	const rows = frm.doc.employees || [];
	const legend = (frm.roster_codes || []).map((c) => `<b>${frappe.utils.escape_html(c.code)}</b> ${frappe.utils.escape_html(c.shift)}`).join(" · ");
	const head = days
		.map((d) => `<th class="text-center ${[5, 6].includes(d.day()) ? "rr-wkend" : ""}" title="${d.format("dddd D MMM")}">${d.date()}<br><small>${d.format("dd")}</small></th>`)
		.join("");
	const body = rows
		.map((r) => {
			const weeks = week_offs(frm, r, days);
			const cells = days
				.map((d) => {
					const code = r[`d${d.date()}`] || "";
					const cls = code === OFF ? "rr-off" : code ? "rr-on" : "";
					return `<td class="rr-cell ${cls}" data-row="${r.name}" data-day="${d.date()}" title="${frappe.utils.escape_html(code_title(frm, code) || __("Nothing assigned"))}">${frappe.utils.escape_html(code)}</td>`;
				})
				.join("");
			const warn = weeks.some((n) => n === 0);
			return `<tr>
				<td><input type="checkbox" class="rr-pick" data-row="${r.name}" ${frm.roster_selected.has(r.name) ? "checked" : ""}></td>
				<td class="rr-emp"><b>${frappe.utils.escape_html(r.employee || "")}</b> ${frappe.utils.escape_html(r.employee_name || "")}</td>
				${cells}
				<td class="text-center ${warn ? "rr-warn" : "text-muted"}" title="${__("OFF days in each week of the month")}">${weeks.join(" ")}</td>
				<td><a class="rr-remove text-muted" data-row="${r.name}" title="${__("Remove from roster")}">&times;</a></td>
			</tr>`;
		})
		.join("");
	wrapper.html(`
		<style>
			.rr-wrap { overflow-x: auto; max-height: 70vh; }
			.rr-table { border-collapse: collapse; font-size: 12px; }
			.rr-table th, .rr-table td { border: 1px solid var(--border-color); padding: 3px 5px; white-space: nowrap; }
			.rr-table th { position: sticky; top: 0; background: var(--subtle-fg); z-index: 1; }
			.rr-cell { min-width: 30px; text-align: center; cursor: pointer; }
			.rr-cell:hover { outline: 2px solid var(--primary); }
			.rr-on { background: var(--blue-50); }
			.rr-off { background: var(--gray-200); color: var(--text-muted); font-weight: 600; }
			.rr-wkend { background: var(--yellow-50) !important; }
			.rr-warn { color: var(--red-600); font-weight: 600; }
			.rr-emp { min-width: 200px; }
			.rr-remove { cursor: pointer; font-size: 16px; }
		</style>
		<p class="text-muted small">${legend ? `${__("Codes")}: ${legend} · <b>OFF</b> ${__("weekly off")} · ${__("empty = nothing assigned")}` : __("No roster codes on this company's Shift Types yet.")}</p>
		<div class="rr-wrap"><table class="rr-table">
			<thead><tr><th><input type="checkbox" class="rr-pick-all"></th><th>${__("Employee")} (${rows.length})</th>${head}<th>${__("Off / week")}</th><th></th></tr></thead>
			<tbody>${body || `<tr><td colspan="${days.length + 4}" class="text-muted">${__("No employees yet: Roster > Get Employees")}</td></tr>`}</tbody>
		</table></div>`);

	wrapper.find(".rr-cell").on("click", (e) => edit_cell(frm, $(e.currentTarget)));
	wrapper.find(".rr-pick").on("change", (e) => {
		const row = $(e.currentTarget).data("row");
		e.currentTarget.checked ? frm.roster_selected.add(row) : frm.roster_selected.delete(row);
	});
	wrapper.find(".rr-pick-all").on("change", (e) => {
		rows.forEach((r) => (e.currentTarget.checked ? frm.roster_selected.add(r.name) : frm.roster_selected.delete(r.name)));
		render(frm);
	});
	wrapper.find(".rr-remove").on("click", (e) => {
		const row = $(e.currentTarget).data("row");
		frm.get_field("employees").grid.get_row(row).remove();
		frm.roster_selected.delete(row);
		frm.dirty();
		render(frm);
	});
}

function week_offs(frm, r, days) {
	// OFF days per calendar week (Sunday to Saturday) of the month
	const counts = {};
	days.forEach((d) => {
		const key = d.clone().startOf("week").format("YYYY-MM-DD");
		counts[key] = (counts[key] || 0) + (r[`d${d.date()}`] === OFF ? 1 : 0);
	});
	return Object.values(counts);
}

function edit_cell(frm, $td) {
	const options = [["", __("Nothing assigned")], [OFF, __("Off")], ...(frm.roster_codes || []).map((c) => [c.code, `${c.code} - ${c.shift}`])];
	const current = $td.text();
	const $select = $(`<select class="form-control input-xs">${options
		.map(([v, label]) => `<option value="${frappe.utils.escape_html(v)}" ${v === current ? "selected" : ""}>${frappe.utils.escape_html(label)}</option>`)
		.join("")}</select>`);
	$td.empty().append($select);
	$select.focus();
	const done = () => {
		const row = locals["Shift Roster Employee"][$td.data("row")];
		row[`d${$td.data("day")}`] = $select.val();
		frm.dirty();
		render(frm);
	};
	$select.on("change", done).on("blur", done);
}

function targets(frm) {
	const rows = frm.doc.employees || [];
	const picked = rows.filter((r) => frm.roster_selected.has(r.name));
	return picked.length ? picked : rows;
}

function get_employees(frm) {
	if (!frm.doc.company) return frappe.msgprint(__("Choose the company first"));
	const d = new frappe.ui.Dialog({
		title: __("Get Employees"),
		fields: [
			{ fieldname: "department", fieldtype: "Link", options: "Department", label: __("Department"), default: frm.doc.department,
			  get_query: () => ({ filters: { company: frm.doc.company } }) },
			{ fieldname: "branch", fieldtype: "Link", options: "Branch", label: __("Branch"), default: frm.doc.branch },
			{ fieldname: "shift_type", fieldtype: "Link", options: "Shift Type", label: __("Default Shift (optional)") },
		],
		primary_action_label: __("Add"),
		primary_action(values) {
			frappe.call({ method: `${ROSTER}.get_employees`, args: { company: frm.doc.company, ...values } }).then(({ message }) => {
				const have = new Set((frm.doc.employees || []).map((r) => r.employee));
				let added = 0;
				(message || []).forEach((e) => {
					if (have.has(e.name)) return;
					const row = frm.add_child("employees", { employee: e.name, employee_name: e.employee_name });
					added += 1;
				});
				frm.dirty();
				d.hide();
				render(frm);
				frappe.show_alert({ message: __("{0} employees added", [added]), indicator: "green" });
			});
		},
	});
	d.show();
}

function day_range_fields() {
	return [
		{ fieldname: "from_day", fieldtype: "Int", label: __("From Day"), default: 1 },
		{ fieldname: "to_day", fieldtype: "Int", label: __("To Day"), default: 31 },
	];
}

function fill_shift(frm) {
	const d = new frappe.ui.Dialog({
		title: __("Fill Shift ({0} employees)", [targets(frm).length]),
		fields: [
			{ fieldname: "code", fieldtype: "Select", label: __("Shift"), reqd: 1,
			  options: (frm.roster_codes || []).map((c) => ({ value: c.code, label: `${c.code} - ${c.shift}` })) },
			...day_range_fields(),
			{ fieldname: "keep_off", fieldtype: "Check", label: __("Keep the OFF days already set"), default: 1 },
		],
		primary_action_label: __("Fill"),
		primary_action(v) {
			month_days(frm).forEach((day) => {
				if (day.date() < v.from_day || day.date() > v.to_day) return;
				targets(frm).forEach((r) => {
					if (v.keep_off && r[`d${day.date()}`] === OFF) return;
					r[`d${day.date()}`] = v.code;
				});
			});
			frm.dirty();
			d.hide();
			render(frm);
		},
	});
	d.show();
}

function set_off_days(frm) {
	const d = new frappe.ui.Dialog({
		title: __("Set Off Days ({0} employees)", [targets(frm).length]),
		fields: [
			{ fieldname: "weekdays", fieldtype: "MultiCheck", label: __("Off on"), columns: 4,
			  options: WEEKDAYS.map((w, i) => ({ label: __(w), value: String(i) })) },
			...day_range_fields(),
			{ fieldname: "replace", fieldtype: "Check", label: __("Turn other OFF days in this range back to working (same shift as the day before)"), default: 1 },
		],
		primary_action_label: __("Set"),
		primary_action(v) {
			const off = new Set(v.weekdays || []);
			if (!off.size) return frappe.msgprint(__("Tick at least one day"));
			month_days(frm).forEach((day) => {
				if (day.date() < v.from_day || day.date() > v.to_day) return;
				targets(frm).forEach((r) => {
					const field = `d${day.date()}`;
					if (off.has(String(day.day()))) r[field] = OFF;
					else if (v.replace && r[field] === OFF) r[field] = previous_shift(r, day.date());
				});
			});
			frm.dirty();
			d.hide();
			render(frm);
		},
	});
	d.show();
}

function previous_shift(r, day) {
	for (let n = day - 1; n >= 1; n--) if (r[`d${n}`] && r[`d${n}`] !== OFF) return r[`d${n}`];
	for (let n = day + 1; n <= 31; n++) if (r[`d${n}`] && r[`d${n}`] !== OFF) return r[`d${n}`];
	return "";
}

function clear_cells(frm) {
	const d = new frappe.ui.Dialog({
		title: __("Clear Cells ({0} employees)", [targets(frm).length]),
		fields: day_range_fields(),
		primary_action_label: __("Clear"),
		primary_action(v) {
			targets(frm).forEach((r) => {
				for (let n = v.from_day; n <= v.to_day; n++) r[`d${n}`] = "";
			});
			frm.dirty();
			d.hide();
			render(frm);
		},
	});
	d.show();
}

function apply_rows(frm, rows) {
	const by_employee = {};
	(frm.doc.employees || []).forEach((r) => (by_employee[r.employee] = r));
	let n = 0;
	Object.entries(rows).forEach(([employee, data]) => {
		const row = by_employee[employee] || frm.add_child("employees", { employee, employee_name: data.employee_name });
		Object.entries(data.cells).forEach(([field, code]) => (row[field] = code));
		n += 1;
	});
	frm.dirty();
	render(frm);
	return n;
}

function copy_previous(frm) {
	frappe.call({ method: `${ROSTER}.previous_month`, args: { roster: frm.doc.name } }).then(({ message }) => {
		const n = apply_rows(frm, message || {});
		frappe.show_alert({ message: __("Copied {0} employees from the previous month; check it, then Save", [n]), indicator: "green" });
	});
}

function upload_excel(frm) {
	new frappe.ui.FileUploader({
		allow_multiple: false,
		restrictions: { allowed_file_types: [".xlsx"] },
		on_success(file) {
			frappe.call({ method: `${ROSTER}.read_excel`, args: { roster: frm.doc.name, file_url: file.file_url } }).then(({ message }) => {
				const n = apply_rows(frm, message.rows || {});
				let msg = __("{0} employees read from the file; check it, then Save.", [n]);
				if ((message.unknown || []).length) msg += "<br>" + __("Not employees of {0}: {1}", [frm.doc.company, message.unknown.join(", ")]);
				frappe.msgprint(msg, __("Upload Excel"));
			});
		},
	});
}
