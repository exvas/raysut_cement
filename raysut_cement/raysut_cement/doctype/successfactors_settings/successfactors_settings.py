# Copyright (c) 2026, sammish and contributors
# For license information, please see license.txt

"""Connection to SAP SuccessFactors for pulling approved leave (read-only OData, EmployeeTime).

The password is stored encrypted. "Test Connection" calls SuccessFactors from this server and also
records the server's outgoing IP, which is what SuccessFactors' IP whitelist must allow (on Frappe
Cloud it is not the address the site is reached on)."""

import frappe
import requests
from frappe import _
from frappe.model.document import Document
from frappe.utils import now_datetime

TIMEOUT = 30


class SuccessFactorsSettings(Document):
	def login(self):
		user = (self.api_user or "").strip()
		if user and self.company_id and "@" not in user:
			user = f"{user}@{self.company_id.strip()}"
		return user, self.get_password("api_password", raise_exception=False) or ""

	def odata(self, path, params=None):
		user, password = self.login()
		url = f"{(self.api_server or '').rstrip('/')}/odata/v2/{path}"
		return requests.get(url, params={**(params or {}), "$format": "json"}, auth=(user, password), timeout=TIMEOUT)


def outgoing_ip():
	try:
		return requests.get("https://api.ipify.org", timeout=10).text.strip()
	except Exception:
		return ""


def error_text(response):
	try:
		return response.json().get("error", {}).get("message", {}).get("value") or response.text[:300]
	except Exception:
		return response.text[:300]


@frappe.whitelist(methods=["POST"])
def test_connection():
	"""Read one approved leave (EmployeeTime) and one leave type (TimeType); report what happened."""
	frappe.only_for("System Manager")
	settings = frappe.get_single("SuccessFactors Settings")
	ip = outgoing_ip()
	lines = []
	ok = True
	for label, path, params in (
		("Approved leave (EmployeeTime)", "EmployeeTime", {"$filter": "approvalStatus eq 'APPROVED'", "$top": 1}),
		("Leave types (TimeType)", "TimeType", {"$top": 1}),
	):
		try:
			response = settings.odata(path, params)
		except Exception as e:
			ok = False
			lines.append(f"{label}: could not connect ({e})")
			continue
		if response.status_code == 200:
			rows = response.json().get("d", {}).get("results", [])
			lines.append(f"{label}: OK, HTTP 200, {len(rows)} record(s) read")
		else:
			ok = False
			hint = ""
			if response.status_code == 401 and "LGN0013" in response.text:
				hint = _(" - ask SuccessFactors to whitelist {0}").format(ip)
			elif response.status_code == 401:
				hint = _(" - check the user, password and company ID")
			elif response.status_code == 403:
				hint = _(" - the API user needs View permission on this entity")
			lines.append(f"{label}: HTTP {response.status_code}: {error_text(response)}{hint}")
	status = "\n".join(lines)
	frappe.db.set_single_value("SuccessFactors Settings", {
		"last_test_status": status, "outgoing_ip": ip, "last_test_on": now_datetime(),
	})
	return {"ok": ok, "status": status, "outgoing_ip": ip}
