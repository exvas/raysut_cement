# Copyright (c) 2026, sammish and contributors
# For license information, please see license.txt

"""Connection to SAP SuccessFactors for pulling approved leave (read-only OData, EmployeeTime).

Signs in with a password or, as SAP wants from now on, with OAuth 2.0 (successfactors_oauth.py). The
password and the private key are stored encrypted. "Test Connection" calls SuccessFactors from this server and also
records the server's outgoing IP, which is what SuccessFactors' IP whitelist must allow (on Frappe
Cloud it is not the address the site is reached on)."""

import frappe
import requests
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint, now_datetime
from frappe.utils.password import get_decrypted_password, set_encrypted_password

from raysut_cement.raysut_cement import successfactors_oauth as oauth

TIMEOUT = 30
DOCTYPE = "SuccessFactors Settings"
KEY = "oauth_private_key"  # not a field of the form: only this name in the encrypted store


class SuccessFactorsSettings(Document):
	def login(self):
		user = (self.api_user or "").strip()
		if user and self.company_id and "@" not in user:
			user = f"{user}@{self.company_id.strip()}"
		return user, self.get_password("api_password", raise_exception=False) or ""

	def server(self):
		return (self.api_server or "").strip().rstrip("/")

	def token(self):
		"""One access token for the life of this document."""
		if not getattr(self, "_token", None):
			pem = get_decrypted_password(DOCTYPE, DOCTYPE, KEY, raise_exception=False)
			if not (pem and self.api_key and self.api_user and self.company_id):
				raise oauth.TokenError(_("fill in Company ID, API User and API Key, and use Set Private Key"))
			company = self.company_id.strip()
			self._token = oauth.get_token(
				self.server(), company, self.api_key.strip(), self.api_user.strip().removesuffix(f"@{company}"),
				pem, use_username=not cint(self.user_is_user_id), timeout=TIMEOUT,
			)
		return self._token

	def odata(self, path, params=None):
		request = {"params": {**(params or {}), "$format": "json"}, "timeout": TIMEOUT}
		if self.auth_method == "OAuth 2.0":
			request["headers"] = {"Authorization": f"Bearer {self.token()}"}
		else:
			request["auth"] = self.login()
		return requests.get(f"{self.server()}/odata/v2/{path}", **request)


@frappe.whitelist(methods=["POST"])
def set_private_key(private_key):
	"""Check the pasted key (with its certificate, if it is there) and store it encrypted."""
	frappe.only_for("System Manager")
	key, certificate = oauth.read_key(private_key)
	set_encrypted_password(DOCTYPE, DOCTYPE, oauth.to_pem(key, certificate), KEY)
	status = f"{oauth.describe(key, certificate)}, " + _("saved {0}").format(now_datetime().strftime("%Y-%m-%d %H:%M"))
	frappe.db.set_single_value(DOCTYPE, "private_key_status", status)
	return status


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
	settings = frappe.get_single(DOCTYPE)
	ip = outgoing_ip()
	lines = []
	ok = True
	for label, path, params in (
		("Approved leave (EmployeeTime)", "EmployeeTime", {"$filter": "approvalStatus eq 'APPROVED'", "$top": 1}),
		("Leave types (TimeType)", "TimeType", {"$top": 1}),
	):
		try:
			response = settings.odata(path, params)
		except oauth.TokenError as e:
			ok = False
			lines.append(f"OAuth sign-in: {e}")
			break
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
				hint = _(" - check the sign-in details and company ID")
			elif response.status_code == 403:
				hint = _(" - the API user needs View permission on this entity")
			lines.append(f"{label}: HTTP {response.status_code}: {error_text(response)}{hint}")
			if response.status_code == 401:
				break  # another try with the same login only brings the user closer to being locked
	status = "\n".join(lines)
	frappe.db.set_single_value(DOCTYPE, {
		"last_test_status": status, "outgoing_ip": ip, "last_test_on": now_datetime(),
	})
	return {"ok": ok, "status": status, "outgoing_ip": ip}
