# Copyright (c) 2026, sammish and contributors
# For license information, please see license.txt

"""The exception reports: Absent, Late, Early Checkout, Under Time and Overtime.

Each lists the days (Day-wise) or totals them per employee (Summary) for a company and period,
narrowed by branch, department or employee, and limited to the user's own company / site.
"""

import datetime

import frappe
from frappe import _
from frappe.utils import cint, flt, get_datetime, getdate, to_timedelta

from raysut_cement.raysut_cement.report.consolidated_attendance.consolidated_attendance import get_employees, hh_mm

FIELDS = [
	"name", "employee", "attendance_date", "status", "leave_type", "shift", "in_time", "out_time", "working_hours",
	"late_entry", "late_minutes", "early_exit", "under_time_minutes", "custom_ot1_hours", "custom_ot2_hours",
	"custom_missing_punch", "custom_is_holiday_work", "expected_checkout_time",
]
SHIFT_FIELDS = [
	"name", "start_time", "end_time", "custom_is_flexible_shift", "enable_flexible_checkin", "flexi_checkin_until",
	"late_entry_grace_period", "early_exit_grace_period",
]

# kind -> (Attendance filters, minutes of the day, label of the measure)
KINDS = {
	"absent": ({"status": "Absent"}, None, None),
	# late / early are worked out from the punches and the shift (HRMS sets its own flags only when
	# a shift's grace settings are on, and imported history never has them)
	"late": ({"in_time": ("is", "set")}, "late", "Late"),
	"early": ({"out_time": ("is", "set")}, "early", "Early"),
	"under_time": ({"under_time_minutes": (">", 0)}, "under_time", "Under Time"),
	"overtime": (None, "overtime", "OT"),
}


def run(kind, filters):
	filters = frappe._dict(filters or {}, status="All")
	if getdate(filters.from_date) > getdate(filters.to_date):
		frappe.throw(_("From Date must be before To Date"))
	summary = filters.get("view") == "Summary"
	employees = {e.name: e for e in get_employees(filters)}
	if not cint(filters.get("include_inactive")):
		active = set(frappe.get_all("Employee", {"name": ("in", list(employees) or [""]), "status": "Active"}, pluck="name"))
		employees = {name: e for name, e in employees.items() if name in active}
	if not employees:
		return columns(kind, summary), []

	conditions = {
		"docstatus": 1,
		"employee": ("in", list(employees)),
		"attendance_date": ("between", [filters.from_date, filters.to_date]),
	}
	base, measure, _label = KINDS[kind]
	if base:
		conditions.update(base)
	records = frappe.get_all("Attendance", filters=conditions, fields=FIELDS, order_by="attendance_date, employee")
	if kind == "overtime":
		records = [r for r in records if flt(r.custom_ot1_hours) or flt(r.custom_ot2_hours)]
	elif kind in WORKING_DAYS_ONLY:
		# late, early and under time count on working days only: a weekly off or holiday of the
		# employee's own list (company, work schedule or roster) is never short
		off = off_days(employees, filters.from_date, filters.to_date)
		records = [r for r in records if getdate(r.attendance_date) not in off.get(r.employee, ())]
	punches = punches_by_day(records) if not summary else {}

	shifts = {}
	rows = []
	for r in records:
		e = employees[r.employee]
		shift_name = r.shift or e.default_shift
		if shift_name not in shifts:
			shifts[shift_name] = frappe.db.get_value("Shift Type", shift_name, SHIFT_FIELDS, as_dict=True) if shift_name else None
		shift = shifts[shift_name]
		row = base_row(r, e, shift)
		row["punches"] = punches.get(r.name, "")
		if measure == "late":
			row["minutes"] = late_minutes(r, shift)
		elif measure == "early":
			row["minutes"] = early_minutes(r, shift)
		elif measure == "under_time":
			row["minutes"] = cint(r.under_time_minutes)
		elif measure == "overtime":
			row["ot1"], row["ot2"] = flt(r.custom_ot1_hours, 2), flt(r.custom_ot2_hours, 2)
			row["minutes"] = round((row["ot1"] + row["ot2"]) * 60)
		if measure in ("late", "early") and not row["minutes"]:
			continue
		rows.append(row)

	if kind == "absent" and cint(filters.get("include_not_marked")):
		rows += not_marked_rows(filters, employees)
		rows.sort(key=lambda r: (r["date"], r["employee"]))

	for row in rows:
		if measure:
			row["duration"] = hh_mm(row.get("minutes"))
	if summary:
		return columns(kind, summary), summarise(kind, rows)
	if rows and measure:
		rows.append(total_row(kind, rows))
	return columns(kind, summary), rows


WORKING_DAYS_ONLY = ("late", "early", "under_time")


def off_days(employees, from_date, to_date):
	"""employee -> weekly offs and holidays in the period, from the holiday list(s) that apply to
	each of them (per year, through Holiday List Assignments where HRMS has them)."""
	from raysut_cement.raysut_cement.report.attendance_detail_report.attendance_detail_report import get_holidays

	return {name: set(days) for name, days in get_holidays(list(employees.values()), getdate(from_date), getdate(to_date)).items()}


def punches_by_day(records):
	"""attendance -> "07:02, 11:30, 15:09": every punch of the attendance, else of its date."""
	if not records:
		return {}
	employees = sorted({r.employee for r in records})
	start = min(getdate(r.attendance_date) for r in records)
	end = max(getdate(r.attendance_date) for r in records) + datetime.timedelta(days=1)
	by_attendance, by_day = {}, {}
	for c in frappe.get_all(
		"Employee Checkin",
		filters={"employee": ("in", employees), "time": ("between", [start, f"{end} 23:59:59"])},
		fields=["employee", "time", "attendance"],
		order_by="time",
	):
		if c.attendance:
			by_attendance.setdefault(c.attendance, []).append(clock(c.time))
		by_day.setdefault((c.employee, getdate(c.time)), []).append(clock(c.time))
	return {
		r.name: ", ".join(by_attendance.get(r.name) or by_day.get((r.employee, getdate(r.attendance_date)), []))
		for r in records
	}


def base_row(r, e, shift):
	return {
		"date": r.attendance_date, "employee": e.name, "employee_name": e.employee_name,
		"department": e.department or _("Not Set"), "branch": e.branch, "shift": shift.name if shift else None,
		"status": _("Missing Punch") if cint(r.custom_missing_punch) else r.status,
		"in_time": clock(r.in_time), "out_time": clock(r.out_time),
		"shift_time": f"{clock_of(shift.start_time)} - {clock_of(shift.end_time)}" if shift else "",
		"worked": hh_mm(flt(r.working_hours) * 60), "attendance": r.name,
	}


def late_minutes(r, shift):
	"""Minutes after the shift start (beyond its grace); on a flexible check-in shift, after the
	latest check-in allowed. A 24-hour flexible shift has no start to be late for."""
	if not shift or cint(shift.custom_is_flexible_shift) or cint(r.custom_is_holiday_work):
		return 0
	if cint(shift.enable_flexible_checkin) and shift.flexi_checkin_until:
		return minutes_after(r.in_time, frappe._dict(shift, start_time=shift.flexi_checkin_until), "start")
	minutes = minutes_after(r.in_time, shift, "start")
	return minutes if minutes > cint(shift.late_entry_grace_period) else 0


def early_minutes(r, shift):
	"""Minutes before the shift end (beyond its grace); on a flexible check-in shift, before the
	checkout its check-in called for. Not on a missing punch, where there is no real checkout."""
	if not shift or cint(shift.custom_is_flexible_shift) or cint(r.custom_missing_punch) or cint(r.custom_is_holiday_work):
		return 0
	if cint(shift.enable_flexible_checkin) and r.expected_checkout_time:
		if not r.out_time:
			return 0
		return max(0, round((get_datetime(r.expected_checkout_time) - get_datetime(r.out_time)).total_seconds() / 60))
	minutes = minutes_after(r.out_time, shift, "end", before=True)
	return minutes if minutes > cint(shift.early_exit_grace_period) else 0


def minutes_after(punch, shift, edge, before=False):
	"""Minutes a punch is after the shift start (late) or before the shift end (early)."""
	if not punch or not shift:
		return 0
	punch = get_datetime(punch)
	start = datetime.datetime.combine(punch.date(), datetime.time()) + to_timedelta(shift.start_time)
	end = datetime.datetime.combine(start.date(), datetime.time()) + to_timedelta(shift.end_time)
	if end <= start:
		end += datetime.timedelta(days=1)
	if edge == "end" and punch < start:  # an overnight shift's checkout belongs to the previous start
		start -= datetime.timedelta(days=1)
		end -= datetime.timedelta(days=1)
	ref = start if edge == "start" else end
	diff = (ref - punch) if before else (punch - ref)
	return max(0, round(diff.total_seconds() / 60))


def not_marked_rows(filters, employees):
	"""Working days with no attendance at all (no punch and no leave), skipping holidays and days
	before joining or after leaving: counted the same way as the dashboard's Not marked."""
	from raysut_cement.raysut_cement.page.raysut_dashboard.raysut_dashboard import day_cells

	start, end = getdate(filters.from_date), min(getdate(filters.to_date), getdate())
	if start > end:
		return []
	# inactive people (old TAMS records) are not expected at work
	active = set(frappe.get_all("Employee", {"name": ("in", list(employees)), "status": "Active"}, pluck="name"))
	employees = {name: e for name, e in employees.items() if name in active}
	if not employees:
		return []
	marked = frappe.get_all(
		"Attendance",
		filters={"docstatus": 1, "employee": ("in", list(employees)), "attendance_date": ("between", [start, end])},
		fields=["name", "employee", "attendance_date", "status", "custom_missing_punch"],
	)
	for r in marked:
		r.attendance_date = getdate(r.attendance_date)
	rows = []
	for name, day, status, _r in day_cells(filters.company, employees, marked, start, end):
		if status != "not_marked":
			continue
		e = employees[name]
		rows.append({
			"date": day, "employee": e.name, "employee_name": e.employee_name,
			"department": e.department or _("Not Set"), "branch": e.branch, "shift": e.default_shift,
			"status": _("No Attendance"), "in_time": "", "out_time": "", "worked": "",
		})
	return rows


def summarise(kind, rows):
	totals = {}
	for row in rows:
		t = totals.setdefault(row["employee"], {
			"employee": row["employee"], "employee_name": row["employee_name"], "department": row["department"],
			"branch": row["branch"], "days": 0, "minutes": 0, "ot1": 0.0, "ot2": 0.0, "not_marked": 0,
		})
		t["days"] += 1
		t["minutes"] += cint(row.get("minutes"))
		t["ot1"] += flt(row.get("ot1"))
		t["ot2"] += flt(row.get("ot2"))
		if row.get("status") == _("No Attendance"):
			t["not_marked"] += 1
	out = sorted(totals.values(), key=lambda t: (-t["minutes"], -t["days"], t["employee"]))
	for t in out:
		t["duration"] = hh_mm(t["minutes"])
		t["hours"] = round(t["minutes"] / 60, 2)
		t["ot1"], t["ot2"] = round(t["ot1"], 2), round(t["ot2"], 2)
	if out:
		out.append({
			"employee_name": _("Total"), "days": sum(t["days"] for t in out),
			"not_marked": sum(t["not_marked"] for t in out),
			"minutes": sum(t["minutes"] for t in out), "duration": hh_mm(sum(t["minutes"] for t in out)),
			"hours": round(sum(t["minutes"] for t in out) / 60, 2),
			"ot1": round(sum(t["ot1"] for t in out), 2), "ot2": round(sum(t["ot2"] for t in out), 2), "is_total": 1,
		})
	return out


def total_row(kind, rows):
	minutes = sum(cint(r.get("minutes")) for r in rows)
	total = {"employee_name": _("Total"), "duration": hh_mm(minutes), "is_total": 1, "status": f"{len(rows)} " + _("days")}
	if kind == "overtime":
		total["ot1"] = round(sum(flt(r.get("ot1")) for r in rows), 2)
		total["ot2"] = round(sum(flt(r.get("ot2")) for r in rows), 2)
	return total


def columns(kind, summary):
	def col(label, fieldname, fieldtype="Data", width=100, **kw):
		return {"label": _(label), "fieldname": fieldname, "fieldtype": fieldtype, "width": width, **kw}

	label = KINDS[kind][2]
	head = [
		col("Employee", "employee", "Link", 115, options="Employee"),
		col("Employee Name", "employee_name", width=180),
		col("Department", "department", width=150),
		col("Branch", "branch", "Link", 100, options="Branch"),
	]
	if summary:
		cols = head + [col("Days", "days", "Int", 70)]
		if kind == "absent":
			cols.append(col("Of which No Attendance", "not_marked", "Int", 160))
		elif kind == "overtime":
			cols += [col("OT1 (Hours)", "ot1", "Float", 100, precision=2), col("OT2 (Hours)", "ot2", "Float", 100, precision=2),
					 col("Total OT (HH:MM)", "duration", width=130)]
		else:
			cols += [col(f"{label} (HH:MM)", "duration", width=120), col(f"{label} (Hours)", "hours", "Float", 110, precision=2)]
		return cols

	cols = [col("Date", "date", "Date", 95)] + head + [
		col("Shift", "shift", "Link", 130, options="Shift Type"),
		col("Status", "status", width=110),
	]
	if kind != "absent":
		cols += [col("Shift Time", "shift_time", width=110), col("In", "in_time", width=80), col("Out", "out_time", width=80),
				 col("Punches", "punches", width=180), col("Worked (HH:MM)", "worked", width=110)]
	if kind == "overtime":
		cols += [col("OT1 (Hours)", "ot1", "Float", 95, precision=2), col("OT2 (Hours)", "ot2", "Float", 95, precision=2),
				 col("Total OT (HH:MM)", "duration", width=125)]
	elif label:
		cols.append(col(f"{label} (HH:MM)", "duration", width=110))
	cols.append(col("Attendance", "attendance", "Link", 150, options="Attendance"))
	return cols


def clock(value):
	return get_datetime(value).strftime("%H:%M") if value else ""


def clock_of(value):
	return str(to_timedelta(value))[:-3].rjust(5, "0") if value else ""
