# Copyright (c) 2026, sammish and contributors
# For license information, please see license.txt

"""The morning attendance email: every row of Raysut Attendance Settings > Daily Attendance Email
gets yesterday's exceptions for its company (and branch): the day's counts, then only the people
to look at (not punched, absent, missing punch, late, early, under time), in the body and as an
Excel file. Present, on-time staff are left out. Sent next morning at the settings' Send At time
(08:00, after the night shift's punch-out); "Send now" on the settings sends it at once.
"""

import re

import frappe
from frappe import _
from frappe.utils import add_days, cint, flt, formatdate, getdate, now_datetime, nowdate
from frappe.utils.xlsxutils import make_xlsx

from raysut_cement.raysut_cement.report.attendance_exceptions import (
	SHIFT_FIELDS,
	clock,
	early_minutes,
	late_minutes,
	off_days,
	punches_by_day,
)
from raysut_cement.raysut_cement.report.consolidated_attendance.consolidated_attendance import hh_mm

SETTINGS = "Raysut Attendance Settings"
WORKED = ("Present", "Work From Home", "Half Day")
# the order statuses are counted and listed in
ORDER = ["Not Punched", "Absent", "Missing Punch", "Present", "Half Day", "On Leave", "Off Day"]


def scheduled_daily_email():
	"""Every half hour: from the settings' Send At time on, yesterday's exceptions to every enabled
	row, once a day."""
	settings = frappe.get_single(SETTINGS)
	at = (settings.get("attendance_email_time") or "08:00").split(":")
	now = now_datetime()
	if (now.hour, now.minute) < (int(at[0]), int(at[1])):
		return  # not yet; from then on the first run sends it, so a late scheduler still sends that day
	yesterday = add_days(getdate(now), -1)
	if settings.get("attendance_email_last_sent") and getdate(settings.attendance_email_last_sent) >= yesterday:
		return
	send_daily_attendance_emails(yesterday)
	frappe.db.set_single_value(SETTINGS, "attendance_email_last_sent", yesterday)
	frappe.db.commit()


@frappe.whitelist(methods=["POST"])
def send_now(date=None):
	frappe.only_for(("System Manager", "HR Manager"))
	return send_daily_attendance_emails(date or add_days(nowdate(), -1), now=True)


def send_daily_attendance_emails(date, now=False):
	settings = frappe.get_single(SETTINGS)
	sender = settings.get("attendance_email_sender") or None
	sent = []
	for row in settings.get("attendance_email_recipients") or []:
		recipients = [r for r in re.split(r"[\s,;]+", row.recipients or "") if r]
		if not cint(row.enabled) or not recipients:
			continue
		try:
			day = build_day(row.company, row.branch, getdate(date))
			location = row.branch or row.company
			frappe.sendmail(
				recipients=recipients,
				sender=sender,
				subject=_("Attendance Exceptions {0} - {1}").format(location, formatdate(date, "dd-MM-yyyy")),
				message=render(day, location, date),
				attachments=[{"fname": f"Attendance Exceptions {location} {date}.xlsx", "fcontent": excel([r for r in day if is_exception(r)], location)}],
				now=now,
			)
			sent.append(f"{location}: {', '.join(recipients)}")
		except Exception:
			frappe.log_error(f"Daily attendance email failed for {row.branch or row.company}")
	return {"date": str(date), "sent": sent}


def build_day(company, branch, day):
	"""One row per active employee of the company (and branch) for the day, worst first."""
	filters = {"company": company, "status": "Active", "date_of_joining": ("<=", day)}
	if branch:
		filters["branch"] = branch
	employees = {
		e.name: e
		for e in frappe.get_all(
			"Employee",
			filters=filters,
			fields=["name", "employee_number", "employee_name", "department", "default_shift", "holiday_list",
					"date_of_joining", "relieving_date"],
		)
		if not e.relieving_date or getdate(e.relieving_date) >= day
	}
	if not employees:
		return []
	attendance = {
		a.employee: a
		for a in frappe.get_all(
			"Attendance",
			filters={"docstatus": 1, "attendance_date": day, "employee": ("in", list(employees))},
			fields=["name", "employee", "attendance_date", "status", "leave_type", "shift", "in_time", "out_time",
					"working_hours", "under_time_minutes", "custom_ot1_hours", "custom_ot2_hours",
					"custom_missing_punch", "custom_is_holiday_work", "expected_checkout_time"],
		)
	}
	off = off_days(employees, day, day)
	punches = punches_by_day(list(attendance.values()))
	shifts = {}
	rows = []
	for name, e in employees.items():
		a = attendance.get(name)
		shift_name = (a.shift if a else None) or e.default_shift
		if shift_name not in shifts:
			shifts[shift_name] = frappe.db.get_value("Shift Type", shift_name, SHIFT_FIELDS, as_dict=True) if shift_name else None
		shift = shifts[shift_name]
		is_off = day in off.get(name, ())
		row = {
			"employee_number": e.employee_number or name, "employee_name": e.employee_name,
			"department": (e.department or "").rsplit(" - ", 1)[0], "shift": shift_name or "",
			"in": "", "out": "", "punches": "", "worked": "", "late": 0, "early": 0, "under_time": 0,
			"ot1": 0.0, "ot2": 0.0, "remark": "",
		}
		if not a:
			row["status"] = "Off Day" if is_off else "Not Punched"
		else:
			row.update({"in": clock(a.in_time), "out": clock(a.out_time), "punches": punches.get(a.name, ""),
						"worked": hh_mm(flt(a.working_hours) * 60) if flt(a.working_hours) else "",
						"ot1": flt(a.custom_ot1_hours, 2), "ot2": flt(a.custom_ot2_hours, 2)})
			if a.status == "On Leave":
				row["status"], row["remark"] = "On Leave", a.leave_type or ""
			elif cint(a.custom_missing_punch) and a.status in WORKED:
				row["status"] = "Missing Punch"
			else:
				row["status"] = "Half Day" if a.status == "Half Day" else "Absent" if a.status == "Absent" else "Present"
			if is_off and a.status in WORKED:
				row["remark"] = _("Worked on an off day")
			elif not is_off and a.status in WORKED:
				# late, early and under time count on working days only
				row["late"] = late_minutes(a, shift)
				row["early"] = early_minutes(a, shift)
				row["under_time"] = cint(a.under_time_minutes)
		rows.append(row)
	rows.sort(key=lambda r: (ORDER.index(r["status"]), -(r["late"] + r["early"] + r["under_time"]), r["employee_number"]))
	return rows


def is_exception(row):
	return row["status"] in ("Not Punched", "Absent", "Missing Punch") or row["late"] or row["early"] or row["under_time"]


def render(rows, location, date):
	counts = {s: sum(1 for r in rows if r["status"] == s) for s in ORDER}
	late = sum(1 for r in rows if r["late"])
	exceptions = [r for r in rows if is_exception(r)]
	cell = 'style="border:1px solid #ddd;padding:4px 8px;text-align:left"'
	summary = "".join(
		f"<tr><td {cell}>{_(s)}</td><td {cell}><b>{counts[s]}</b></td></tr>" for s in ORDER if counts[s]
	) + f"<tr><td {cell}>{_('Late')}</td><td {cell}><b>{late}</b></td></tr>"
	head = "".join(f"<th {cell}>{_(h)}</th>" for h in ("Emp No", "Name", "Department", "Status", "In", "Out", "Late", "Early", "Under Time"))
	body = "".join(
		"<tr>" + "".join(f"<td {cell}>{frappe.utils.escape_html(str(v))}</td>" for v in (
			r["employee_number"], r["employee_name"], r["department"], _(r["status"]), r["in"], r["out"],
			hh_mm(r["late"]) if r["late"] else "", hh_mm(r["early"]) if r["early"] else "",
			hh_mm(r["under_time"]) if r["under_time"] else "",
		)) + "</tr>"
		for r in exceptions
	)
	table = (f'<table style="border-collapse:collapse"><tr>{head}</tr>{body}</table>' if exceptions
			 else f"<p>{_('No exceptions: everyone on duty punched in and out on time.')}</p>")
	return f"""
		<p>{_("Attendance for {0} on {1}, {2} employees.").format(frappe.bold(location), getdate(date).strftime("%A, %d %b %Y"), len(rows))}</p>
		<table style="border-collapse:collapse">{summary}</table>
		<h4>{_("Needs attention")} ({len(exceptions)})</h4>
		{table}
		<p style="color:#888">{_("Present, on-time staff are left out. The same list is in the attached Excel file. Times are HH:MM.")}</p>
	"""


def excel(rows, location):
	header = ["Emp No", "Name", "Department", "Shift", "Status", "In", "Out", "Punches", "Worked", "Late", "Early",
			  "Under Time", "OT1 (Hours)", "OT2 (Hours)", "Remark"]
	data = [header] + [
		[r["employee_number"], r["employee_name"], r["department"], r["shift"], r["status"], r["in"], r["out"],
		 r["punches"], r["worked"], hh_mm(r["late"]) if r["late"] else "", hh_mm(r["early"]) if r["early"] else "",
		 hh_mm(r["under_time"]) if r["under_time"] else "", r["ot1"] or "", r["ot2"] or "", r["remark"]]
		for r in rows
	]
	return make_xlsx(data, location[:31]).getvalue()
