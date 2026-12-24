# Copyright (c) 2026, RPOS and contributors
# For license information, please see license.txt

"""The invoices ZATCA does not have, and sending them again (`D-442`).

A sale is signed at the till and sent afterwards, so a refusal reaches nobody:
the customer has gone, the cashier saw a paid bill, and the answer sits in a
`ksa_compliance` record only a System Manager may open. Here it rings in the
office bell, counts on the desk page, and is listed with its reason and a
button that signs and sends it again.

**Never at the till**: nothing a cashier does settles it (`D-317`).
"""

import json
from urllib.parse import quote

import frappe
from frappe import _
from frappe.utils import add_to_date, flt, get_datetime, now_datetime, today

from restaurant_pos.utils import bell
from restaurant_pos.utils.permissions import server_rights
from restaurant_pos.utils.zatca import INTEGRATION

RECORD = "Sales Invoice Additional Fields"
REPORT = "Invoices ZATCA Refused"
REJECTED = "Rejected"
WAITING = ("Ready For Batch", "Resend", "Corrected")

#: `ksa_compliance` sends what is waiting every hour; ZATCA allows a simplified
#: invoice twenty-four. Waiting longer than this means the sending has stopped.
LATE_HOURS = 3


def is_installed() -> bool:
	return INTEGRATION in frappe.get_installed_apps()


def outstanding() -> list[dict]:
	"""Refused, or waiting too long — oldest first, because that one is nearest its limit."""
	if not is_installed():
		return []
	fields = ["name", "sales_invoice", "invoice_doctype", "integration_status", "creation"]
	refused = frappe.get_all(RECORD, {"is_latest": 1, "integration_status": REJECTED}, fields)
	late = frappe.get_all(
		RECORD,
		{
			"is_latest": 1,
			"docstatus": 0,
			"integration_status": ("in", WAITING),
			"creation": ("<", add_to_date(now_datetime(), hours=-LATE_HOURS)),
		},
		fields,
	)
	return sorted(refused + late, key=lambda row: row.creation)


def reason(record: str) -> str:
	"""What ZATCA said about this record, as its own codes and words."""
	message = frappe.db.get_value(
		"ZATCA Integration Log",
		{"invoice_additional_fields_reference": record},
		"zatca_message",
		order_by="creation desc",
	)
	return read_reason(message)


def read_reason(message: str | None) -> str:
	"""The errors out of ZATCA's answer; whatever it sent when it is not in that shape."""
	try:
		errors = json.loads(message or "")["validationResults"]["errorMessages"]
		said = "\n".join(f"{error['code']}: {error['message']}" for error in errors)
	except (ValueError, KeyError, TypeError):
		said = ""
	return said or (message or "")[:500]


def on_answer(doc, method=None) -> None:
	"""`Sales Invoice Additional Fields.on_submit` — ZATCA answered; ring if it refused.

	**Once a day, while the first still stands.** A wrong setting refuses every
	bill, and two hundred bells say no more than one. A refusal already sent
	again and accepted silences nothing.
	"""
	if doc.integration_status != REJECTED:
		return
	if frappe.db.exists(
		RECORD,
		{
			"name": ("!=", doc.name),
			"docstatus": 1,
			"is_latest": 1,
			"integration_status": REJECTED,
			"last_attempt": (">=", get_datetime(today())),
		},
	):
		return

	bell.ring_office(
		RECORD,
		doc.name,
		_("ZATCA refused invoice {0}").format(doc.sales_invoice),
		reason(doc.name),
		# The record itself opens only for a System Manager; the list opens for them.
		link=f"/desk/query-report/{quote(REPORT)}",
	)


def send_again(invoice: str) -> dict:
	"""Sign a refused invoice afresh, or take a waiting one, and send it now.

	The caller has already been asked whether they may.
	"""
	name = frappe.db.get_value(RECORD, {"sales_invoice": invoice, "is_latest": 1}, "name")
	if not name:
		frappe.throw(_("Invoice {0} was never prepared for ZATCA.").format(invoice))

	# Locked, then read: of two presses the second finds the first one's answer.
	record = frappe.get_doc(RECORD, name, for_update=True)
	if record.integration_status != REJECTED and record.integration_status not in WAITING:
		return {"accepted": True, "status": record.integration_status, "reason": ""}

	with server_rights():
		if record.integration_status == REJECTED:
			record = record.create_for_invoice(record.sales_invoice, record.invoice_doctype)
			record.insert(ignore_permissions=True)
			# **Kept before it is sent.** Its number is in ZATCA's chain once ZATCA
			# has it, so nothing that fails after may give the number back.
			frappe.db.commit()  # nosemgrep
		sent = record.submit_to_zatca()

	if sent.is_err():
		frappe.throw(sent.err_value)

	record.reload()
	accepted = record.integration_status != REJECTED and record.integration_status not in WAITING
	return {
		"accepted": accepted,
		"status": record.integration_status,
		"reason": "" if accepted else reason(record.name),
	}


def rows() -> list[dict]:
	"""`outstanding`, with what the office reads beside each."""
	found = outstanding()
	bills = {}
	for doctype in {row.invoice_doctype for row in found}:
		if doctype == "Payment Entry":
			continue
		names = [row.sales_invoice for row in found if row.invoice_doctype == doctype]
		for bill in frappe.get_all(
			doctype, {"name": ("in", names)}, ["name", "posting_date", "customer", "grand_total"]
		):
			bills[bill.name] = bill

	return [
		{
			"invoice": row.sales_invoice,
			"invoice_doctype": row.invoice_doctype,
			"date": bills.get(row.sales_invoice, {}).get("posting_date"),
			"customer": bills.get(row.sales_invoice, {}).get("customer"),
			"amount": flt(bills.get(row.sales_invoice, {}).get("grand_total")),
			"status": _("Refused", context="RPOS report")
			if row.integration_status == REJECTED
			else _("Not sent yet", context="RPOS report"),
			"since": row.creation,
			"reason": reason(row.name),
		}
		for row in found
	]
