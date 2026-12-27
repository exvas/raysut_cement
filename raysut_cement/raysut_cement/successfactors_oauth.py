# Copyright (c) 2026, sammish and contributors
# For license information, please see license.txt

"""OAuth 2.0 for SuccessFactors: a signed SAML assertion is exchanged for an access token.

SuccessFactors knows the public certificate of the OAuth client application (Manage OAuth2 Client
Applications); we sign with its private key. The key is used on this server only and never sent."""

import base64
import re
import uuid
from datetime import datetime, timedelta, timezone

import frappe
import requests
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from frappe import _
from lxml import etree

SAML = "urn:oasis:names:tc:SAML:2.0:assertion"
DSIG = "http://www.w3.org/2000/09/xmldsig#"
EXC_C14N = "http://www.w3.org/2001/10/xml-exc-c14n#"
AUDIENCE = "www.successfactors.com"
PEM_BLOCK = re.compile(r"-----BEGIN ([A-Z0-9 ]+)-----(.*?)-----END \1-----", re.S)


class TokenError(Exception):
	pass


def read_key(text):
	"""(private key, certificate or None) from what was pasted: PEM, or the file SuccessFactors
	generates. That one can call a plain key ENCRYPTED, or hold the key in base64 a second time,
	followed by "###"."""
	blocks = PEM_BLOCK.findall(text or "")
	keys = [body for label, body in blocks if label.endswith("PRIVATE KEY")]
	certificates = [body for label, body in blocks if label == "CERTIFICATE"]
	if not keys and not blocks:
		keys = [text or ""]
	if len(keys) != 1:
		frappe.throw(_("Paste exactly one private key"))
	try:
		der = decode(keys[0])
		if b"###" in der:
			der = decode(der.split(b"###")[0].decode())
		key = serialization.load_der_private_key(der, None)
	except Exception:
		# the reason is left out: it could quote the key
		frappe.throw(_("This is not a readable private key. If the key file has a password, remove the password first."))
	if not isinstance(key, rsa.RSAPrivateKey):
		frappe.throw(_("SuccessFactors needs an RSA private key"))
	certificate = None
	if certificates:
		try:
			certificate = x509.load_der_x509_certificate(decode(certificates[0]))
		except Exception:
			frappe.throw(_("The certificate could not be read"))
		if certificate.public_key().public_numbers() != key.public_key().public_numbers():
			frappe.throw(_("The certificate does not belong to this private key"))
	return key, certificate


def decode(body):
	return base64.b64decode("".join(body.split()), validate=True)


def to_pem(key, certificate=None):
	pem = key.private_bytes(
		serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
	)
	if certificate:
		pem += certificate.public_bytes(serialization.Encoding.PEM)
	return pem.decode()


def describe(key, certificate=None):
	text = f"RSA {key.key_size} bit"
	if certificate:
		text += ", " + _("certificate valid until {0}").format(certificate.not_valid_after_utc.date())
	return text


def canonical(element):
	return etree.tostring(element, method="c14n", exclusive=True, with_comments=False)


def b64(data):
	return base64.b64encode(data).decode()


def make_assertion(key, certificate, api_key, user, token_url, use_username=True, now=None):
	"""The signed SAML 2.0 assertion (bytes) saying that `user` calls through the client `api_key`."""
	now = now or datetime.now(timezone.utc)
	stamp = lambda moment: moment.strftime("%Y-%m-%dT%H:%M:%S.000Z")  # noqa: E731
	expires = stamp(now + timedelta(minutes=10))
	reference = "_" + uuid.uuid4().hex

	def add(parent, tag, text=None, ns=SAML, **attributes):
		element = etree.SubElement(parent, f"{{{ns}}}{tag}", attributes)
		element.text = text
		return element

	root = etree.Element(
		f"{{{SAML}}}Assertion", {"ID": reference, "IssueInstant": stamp(now), "Version": "2.0"}, nsmap={"saml": SAML}
	)
	issuer = add(root, "Issuer", AUDIENCE)
	subject = add(root, "Subject")
	add(subject, "NameID", user, Format="urn:oasis:names:tc:SAML:1.1:nameid-format:unspecified")
	confirmation = add(subject, "SubjectConfirmation", Method="urn:oasis:names:tc:SAML:2.0:cm:bearer")
	add(confirmation, "SubjectConfirmationData", NotOnOrAfter=expires, Recipient=token_url)
	# the clocks of the two servers may differ a little
	conditions = add(root, "Conditions", NotBefore=stamp(now - timedelta(minutes=10)), NotOnOrAfter=expires)
	add(add(conditions, "AudienceRestriction"), "Audience", AUDIENCE)
	authn = add(root, "AuthnStatement", AuthnInstant=stamp(now), SessionIndex=str(uuid.uuid4()))
	add(add(authn, "AuthnContext"), "AuthnContextClassRef", "urn:oasis:names:tc:SAML:2.0:ac:classes:unspecified")
	statement = add(root, "AttributeStatement")
	for name, value in (("api_key", api_key), ("use_username", "true" if use_username else "false")):
		add(add(statement, "Attribute", Name=name), "AttributeValue", value)

	digest = hashes.Hash(hashes.SHA256())
	digest.update(canonical(root))  # before the signature is put in: the enveloped-signature transform

	signature = etree.Element(f"{{{DSIG}}}Signature", nsmap={"ds": DSIG})
	info = add(signature, "SignedInfo", ns=DSIG)
	add(info, "CanonicalizationMethod", ns=DSIG, Algorithm=EXC_C14N)
	add(info, "SignatureMethod", ns=DSIG, Algorithm="http://www.w3.org/2001/04/xmldsig-more#rsa-sha256")
	ref = add(info, "Reference", ns=DSIG, URI="#" + reference)
	transforms = add(ref, "Transforms", ns=DSIG)
	add(transforms, "Transform", ns=DSIG, Algorithm=DSIG + "enveloped-signature")
	add(transforms, "Transform", ns=DSIG, Algorithm=EXC_C14N)
	add(ref, "DigestMethod", ns=DSIG, Algorithm="http://www.w3.org/2001/04/xmlenc#sha256")
	add(ref, "DigestValue", b64(digest.finalize()), ns=DSIG)
	add(signature, "SignatureValue", b64(key.sign(canonical(info), padding.PKCS1v15(), hashes.SHA256())), ns=DSIG)
	if certificate:
		data = add(add(signature, "KeyInfo", ns=DSIG), "X509Data", ns=DSIG)
		add(data, "X509Certificate", b64(certificate.public_bytes(serialization.Encoding.DER)), ns=DSIG)
	issuer.addnext(signature)
	return etree.tostring(root)


def get_token(server, company_id, api_key, user, pem, use_username=True, timeout=30):
	"""An access token, or TokenError with SuccessFactors' own message."""
	url = f"{server}/oauth/token"
	key, certificate = read_key(pem)
	assertion = make_assertion(key, certificate, api_key, user, url, use_username)
	response = requests.post(
		url,
		data={
			"client_id": api_key,
			"company_id": company_id,
			"grant_type": "urn:ietf:params:oauth:grant-type:saml2-bearer",
			"assertion": b64(assertion),
		},
		timeout=timeout,
	)
	try:
		token = response.json().get("access_token") if response.status_code == 200 else None
	except ValueError:
		token = None
	if not token:
		message = _("no access token in the answer") if response.status_code == 200 else response.text[:300]
		raise TokenError(f"HTTP {response.status_code}: {message}")
	return token
