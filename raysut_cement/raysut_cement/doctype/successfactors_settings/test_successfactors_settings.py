# Copyright (c) 2026, sammish and contributors
# For license information, please see license.txt

import base64
import hashlib
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import frappe
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from frappe.tests.utils import FrappeTestCase
from frappe.utils.password import get_decrypted_password
from lxml import etree

from raysut_cement.raysut_cement import successfactors_oauth as oauth
from raysut_cement.raysut_cement.doctype.successfactors_settings import successfactors_settings as sf

NS = {"s": oauth.SAML, "d": oauth.DSIG}


def new_key():
	return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def certificate_for(key):
	name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "Attendance System")])
	now = datetime.now(timezone.utc)
	return (
		x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
		.serial_number(1).not_valid_before(now).not_valid_after(now + timedelta(days=365)).sign(key, hashes.SHA256())
	)


def answer(status, body):
	return MagicMock(status_code=status, text=str(body), json=lambda: body)


class TestSuccessFactorsSettings(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.key = new_key()
		cls.certificate = certificate_for(cls.key)
		cls.pem = oauth.to_pem(cls.key, cls.certificate)

	def setUp(self):
		self.settings = frappe.get_single(sf.DOCTYPE)
		self.settings.update({
			"api_server": "https://sf.example.com/", "company_id": "acmeT1", "api_user": "Api_User",
			"auth_method": "OAuth 2.0", "api_key": "KEY1", "user_is_user_id": 0,
		})
		self.settings.save()

	def test_assertion_is_signed_and_says_who_calls(self):
		xml = oauth.make_assertion(self.key, self.certificate, "KEY1", "Api_User", "https://sf.example.com/oauth/token")
		root = etree.fromstring(xml)
		text = lambda path: root.xpath(f"string({path})", namespaces=NS)  # noqa: E731
		self.assertEqual(text("//s:NameID"), "Api_User")
		self.assertEqual(text("//s:SubjectConfirmationData/@Recipient"), "https://sf.example.com/oauth/token")
		self.assertEqual(text("//s:Attribute[@Name='api_key']/s:AttributeValue"), "KEY1")
		self.assertEqual(text("//s:Attribute[@Name='use_username']/s:AttributeValue"), "true")

		info = root.find(".//d:SignedInfo", NS)
		self.key.public_key().verify(
			base64.b64decode(text("//d:SignatureValue")), oauth.canonical(info), padding.PKCS1v15(), hashes.SHA256()
		)
		digest = text("//d:DigestValue")
		root.remove(root.find("d:Signature", NS))
		self.assertEqual(base64.b64encode(hashlib.sha256(oauth.canonical(root)).digest()).decode(), digest)

	def test_key_files_that_can_be_read(self):
		body = "".join(oauth.to_pem(self.key).splitlines()[1:-1])
		pkcs1 = self.key.private_bytes(
			serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL, serialization.NoEncryption()
		).decode()
		wrapped = base64.b64encode(f"{body}###KEY1".encode()).decode()
		for name, text in {
			"pem": self.pem, "one line": self.pem.replace("\n", " "), "pkcs1": pkcs1, "bare": body, "wrapped": wrapped,
			"called encrypted": f"-----BEGIN ENCRYPTED PRIVATE KEY-----\n{body}\n-----END ENCRYPTED PRIVATE KEY-----",
		}.items():
			with self.subTest(name):
				self.assertEqual(oauth.read_key(text)[0].private_numbers(), self.key.private_numbers())

	def test_wrong_keys_are_refused(self):
		other = certificate_for(new_key()).public_bytes(serialization.Encoding.PEM).decode()
		only_certificate = self.certificate.public_bytes(serialization.Encoding.PEM).decode()
		for text in ("", "hello", only_certificate, oauth.to_pem(self.key) + other):
			self.assertRaises(frappe.ValidationError, oauth.read_key, text)

	def test_key_is_stored_encrypted_and_survives_a_save(self):
		status = sf.set_private_key(self.pem)
		self.assertIn("RSA 2048 bit, certificate valid until", status)
		self.settings.reload()
		self.settings.save()
		self.assertEqual(get_decrypted_password(sf.DOCTYPE, sf.DOCTYPE, sf.KEY), self.pem)
		self.assertNotIn("PRIVATE KEY", frappe.as_json(self.settings.as_dict()))
		stored = frappe.db.sql("select password from __Auth where doctype=%s and fieldname=%s", (sf.DOCTYPE, sf.KEY))[0][0]
		self.assertNotIn("PRIVATE KEY", stored)

	def test_only_a_system_manager_sets_the_key(self):
		# Frappe skips only_for while testing
		with self.set_user("Guest"), patch.object(frappe.local, "flags", frappe._dict(frappe.flags, in_test=False)):
			self.assertRaises(frappe.PermissionError, sf.set_private_key, self.pem)

	def run_test(self, post=None, get=None):
		with patch.object(sf, "outgoing_ip", return_value="1.2.3.4"), patch.object(
			oauth.requests, "post", return_value=post
		) as posted, patch.object(sf.requests, "get", return_value=get) as got:
			return sf.test_connection(), posted, got

	def test_oauth_connection(self):
		sf.set_private_key(self.pem)
		result, posted, got = self.run_test(answer(200, {"access_token": "TOKEN"}), answer(200, {"d": {"results": [1]}}))
		self.assertTrue(result["ok"], result)
		self.assertEqual(posted.call_count, 1)  # one token for both reads
		self.assertEqual(posted.call_args.args[0], "https://sf.example.com/oauth/token")
		data = posted.call_args.kwargs["data"]
		self.assertEqual((data["client_id"], data["company_id"]), ("KEY1", "acmeT1"))
		self.assertNotIn("PRIVATE", str(data))
		self.assertEqual([c.kwargs["headers"] for c in got.call_args_list], [{"Authorization": "Bearer TOKEN"}] * 2)
		self.assertNotIn("auth", got.call_args.kwargs)

	def test_refused_token_stops_the_test(self):
		sf.set_private_key(self.pem)
		result, posted, got = self.run_test(answer(401, "Unable to verify the signature"))
		self.assertFalse(result["ok"])
		self.assertIn("Unable to verify the signature", result["status"])
		self.assertEqual((posted.call_count, got.call_count), (1, 0))

	def test_password_login_still_works_and_is_tried_once(self):
		self.settings.update({"auth_method": "Password", "api_password": "secret"})
		self.settings.save()
		result, posted, got = self.run_test(get=answer(401, {"error": {"message": {"value": "[LGN0015]"}}}))
		self.assertFalse(result["ok"])
		self.assertEqual((posted.call_count, got.call_count), (0, 1))
		self.assertEqual(got.call_args.kwargs["auth"], ("Api_User@acmeT1", "secret"))
