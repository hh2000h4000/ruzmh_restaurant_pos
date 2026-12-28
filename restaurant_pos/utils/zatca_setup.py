# Copyright (c) 2026, RPOS and contributors
# For license information, please see license.txt

"""What ZATCA's app asks of a till's setup, filled in when the company is linked (`D-446`).

`ksa_compliance` reads the VAT category from the tax template's Tax Category,
and refuses **every sale** without it — the first anybody hears of it is a
cashier with a customer waiting. And it reads a payment code off each method,
which ERPNext's own Cash does not carry.

So both are filled when the link is made, and again when a till is saved: a till
made after the link, or given another method or template, is covered as well.
**Only what is empty.** A category or a code somebody chose is theirs.
"""

import frappe
from frappe.utils import flt

from restaurant_pos.setup.defaults import ZATCA_MEANS_CREDIT, ZATCA_MEANS_FIELD, ZATCA_MEANS_UNDEFINED
from restaurant_pos.utils.zatca import is_linked

CATEGORY_FIELD = "custom_zatca_category"

#: ZATCA's name for the ordinary VAT rate, and ours for the Tax Category holding it.
STANDARD = "Standard rate"

#: UN/EDIFACT 4461, for the methods a till takes.
MEANS_CASH = "10"
MEANS_CARD = "48"


def on_link(doc, method=None) -> None:
	"""`ZATCA Business Settings.on_update` — the company was linked, or its link changed."""
	fill(doc.company)


def on_till(doc, method=None) -> None:
	"""`POS Profile.on_update` — a till of a company that may already be linked."""
	fill(doc.company, doc.name)


def fill(company: str, till: str | None = None) -> None:
	if not is_linked(company):
		return
	_fill_vat_number(company)
	filters = {"company": company, "rpos_branch": ("is", "set")}
	if till:
		filters["name"] = till
	tills = frappe.get_all("POS Profile", filters=filters, fields=["name", "taxes_and_charges"])
	if not tills:
		return

	for template in {row.taxes_and_charges for row in tills if row.taxes_and_charges}:
		_fill_category(template)

	methods = frappe.get_all(
		"POS Payment Method",
		filters={"parenttype": "POS Profile", "parent": ("in", [row.name for row in tills])},
		pluck="mode_of_payment",
		distinct=True,
	)
	for method in frappe.get_all(
		"Mode of Payment",
		filters={"name": ("in", methods), ZATCA_MEANS_FIELD: ("is", "not set")},
		fields=["name", "type", "rpos_is_credit", "rpos_is_gift_card"],
	):
		frappe.db.set_value("Mode of Payment", method.name, ZATCA_MEANS_FIELD, means_code(method))


def _fill_vat_number(company: str) -> None:
	"""The company's own Tax ID, which every printed invoice and report reads (`D-487`).

	The link holds the number and ERPNext's Company did not: receipts carried
	ZATCA's code and no VAT number above it.
	"""
	if frappe.db.get_value("Company", company, "tax_id"):
		return
	number = frappe.db.get_value("ZATCA Business Settings", {"company": company}, "vat_registration_number")
	if number:
		frappe.db.set_value("Company", company, "tax_id", number)
		frappe.clear_document_cache("Company", company)


def means_code(method) -> str:
	if method.rpos_is_gift_card:
		return ZATCA_MEANS_UNDEFINED
	if method.rpos_is_credit:
		return ZATCA_MEANS_CREDIT
	return {"Cash": MEANS_CASH, "Bank": MEANS_CARD}.get(method.type, ZATCA_MEANS_UNDEFINED)


def _fill_category(template: str) -> None:
	"""A template that charges VAT charges the standard rate: Saudi Arabia has one.

	A template at zero is left alone. Zero-rated, exempt and outside the scope are
	three different answers to ZATCA, and only an accountant has the right one.
	"""
	rates = frappe.get_all(
		"Sales Taxes and Charges",
		filters={"parenttype": "Sales Taxes and Charges Template", "parent": template},
		pluck="rate",
	)
	if not any(flt(rate) > 0 for rate in rates):
		return

	category = frappe.db.get_value("Sales Taxes and Charges Template", template, "tax_category")
	if not category:
		category = STANDARD
		if not frappe.db.exists("Tax Category", category):
			frappe.get_doc({"doctype": "Tax Category", "title": category}).insert(ignore_permissions=True)
		frappe.db.set_value("Sales Taxes and Charges Template", template, "tax_category", category)
	if not frappe.db.get_value("Tax Category", category, CATEGORY_FIELD):
		frappe.db.set_value("Tax Category", category, CATEGORY_FIELD, STANDARD)
