# Copyright (c) 2026, RPOS and contributors
# For license information, please see license.txt

"""The invoices ZATCA refused, for the office (`D-442`)."""

import frappe

from restaurant_pos.utils import bell, zatca_watch


@frappe.whitelist()
def refused(filters=None) -> dict:
	"""The desk page's card: how many ZATCA does not have, and the list of them."""
	frappe.has_permission("POS Posting Batch", "read", throw=True)
	return {
		"value": len(zatca_watch.outstanding()),
		"fieldtype": "Int",
		"route": ["query-report", zatca_watch.REPORT],
	}


@frappe.whitelist(methods=["POST"])
def send_again(invoice: str) -> dict:
	"""Send one invoice to ZATCA again. The people the bell rings for, and nobody else."""
	frappe.only_for((*bell.WATCHERS, "System Manager"))
	return zatca_watch.send_again(invoice)
