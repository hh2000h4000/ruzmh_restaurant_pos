# Copyright (c) 2026, RPOS and contributors
# For license information, please see license.txt

"""Every invoice ZATCA refused or never received, why, and a button to send it again (`D-442`)."""

from frappe import _

from restaurant_pos.utils import zatca_watch


def execute(filters=None):
	return _columns(), zatca_watch.rows()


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
