# Copyright (c) 2026, RPOS and contributors
# For license information, please see license.txt

"""Bills whose figures agree with each other, or ZATCA refuses them (`D-442`).

Two places where `ksa_compliance` works a figure out twice, a halala apart, on
prices that include VAT:

* **The discount's total.** The allowance is added up from what each line gave
  (5.85) and its total worked out again as a percentage (5.84): `BR-CO-11`. The
  total is made the sum of the allowances as they are written, which is the
  rule's own definition.
* **A line without a discount.** ERPNext carries the rounding of a bill's VAT
  along its lines, so 80.00 may be 69.56 before VAT and not 69.57. The line was
  written as 69.57, and the halala became a discount nobody gave — about one
  undiscounted bill in five. The line is written as the invoice has it.

**Their class is wrapped, not their file.** The wrapper acts only for a record
that carries our mixin, and Frappe gives it to a site through our hook: another
site on the same bench without this app keeps theirs, untouched.

Imported only when a site with `ksa_compliance` loads that DocType.
"""

from frappe.utils import flt, rounded

# From here and not from its own module: the two import each other, and only this
# way round does it load.
from ksa_compliance.ksa_compliance.doctype.sales_invoice_additional_fields.sales_invoice_additional_fields import (
	Einvoice,
)

from restaurant_pos.utils import zatca_java

_their_discount = Einvoice.compute_invoice_discount_amount
_their_lines = Einvoice.append_to_item_lines


class RPOSZatcaFields:
	"""Marks a `Sales Invoice Additional Fields` of a site that has this app."""

	def _prepare_for_zatca(self, settings, invoice_type):
		zatca_java.hurry(settings)
		return super()._prepare_for_zatca(settings, invoice_type)


def _is_ours(einvoice) -> bool:
	return (
		isinstance(einvoice.additional_fields_doc, RPOSZatcaFields)
		and einvoice.sales_invoice_doc.doctype != "Payment Entry"
	)


def _lines_as_invoiced(self, item_lines, is_tax_included, doc) -> None:
	_their_lines(self, item_lines, is_tax_included, doc)
	if not _is_ours(self) or not is_tax_included or flt(doc.discount_amount):
		return
	for row in item_lines:
		row.base_amount += row.net_amount - row.amount
		row.amount = row.net_amount
		row.rounding_amount = row.net_amount + row.tax_amount


def _total_of_the_allowances(self) -> None:
	_their_discount(self)
	if not _is_ours(self):
		return
	# Rounded one by one, as their template prints them.
	total = flt(sum(rounded(row.amount, 2) for row in self.result["invoice"]["allowance_charge"]), 2)
	self.result["invoice"]["allowance_total_amount"] = total
	self.additional_fields_doc.fatoora_invoice_discount_amount = total


Einvoice.append_to_item_lines = _lines_as_invoiced
Einvoice.compute_invoice_discount_amount = _total_of_the_allowances
