# Copyright (c) 2026, RPOS and contributors
# For license information, please see license.txt

"""Every invoice ZATCA refused or never received, why, and a button to send it again (`D-442`)."""

import frappe
from frappe import _

from restaurant_pos.utils import reporting, zatca_watch
from restaurant_pos.utils.bulk import get_all_in
from restaurant_pos.utils.sale_doc import SALE


def execute(filters=None):
	rows = zatca_watch.rows()
	within = reporting.branches(frappe._dict(filters or {}))
	if rows and within is not None:
		# The office's own invoices have no branch: they are not a branch manager's.
		sold_here = set(
			get_all_in(
				SALE,
				filters={"name": ("in", [row["invoice"] for row in rows]), "rpos_branch": ("in", within)},
				pluck="name",
			)
		)
		rows = [row for row in rows if row["invoice"] in sold_here]
	return _columns(), rows


def _columns() -> list[dict]:
	return [
		{
			"fieldname": "invoice",
			"label": _("Invoice", context="RPOS report"),
			"fieldtype": "Dynamic Link",
			"options": "invoice_doctype",
			"width": 170,
		},
		{"fieldname": "date", "label": _("Date", context="RPOS report"), "fieldtype": "Date", "width": 110},
		{
			"fieldname": "customer",
			"label": _("Customer", context="RPOS report"),
			"fieldtype": "Link",
			"options": "Customer",
			"width": 160,
		},
		{
			"fieldname": "amount",
			"label": _("Amount", context="RPOS report"),
			"fieldtype": "Currency",
			"width": 110,
		},
		{
			"fieldname": "status",
			"label": _("Status", context="RPOS report"),
			"fieldtype": "Data",
			"width": 110,
		},
		{
			"fieldname": "since",
			"label": _("Since", context="RPOS report"),
			"fieldtype": "Datetime",
			"width": 160,
		},
		{
			"fieldname": "reason",
			"label": _("Reason", context="RPOS report"),
			"fieldtype": "Data",
			"width": 420,
		},
		{
			"fieldname": "send",
			"label": _("Send again", context="RPOS report"),
			"fieldtype": "Data",
			"width": 110,
		},
	]
