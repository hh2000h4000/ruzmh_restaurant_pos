# Copyright (c) 2026, RPOS and contributors
# For license information, please see license.txt

"""The device form keeps ERPNext's layout, with ours in a tab of its own (`docs/17` break 16).

The whole form was reordered by one Property Setter (`D-400`), and the empty
sections ours added only to hold ERPNext's fields in that order. ERPNext 16
drew the form in tabs, and the full order threw its 26 new fields to the end.
Both go; the tab arrives with the custom fields on this same migrate.
"""

import frappe

GONE = (
	"rpos_alert_end",
	"rpos_accounting_section",
	"rpos_accounting_cb",
	"rpos_more_section",
	"rpos_more_cb",
)


def execute():
	frappe.db.delete("Property Setter", {"doc_type": "POS Profile", "property": "field_order"})
	for fieldname in GONE:
		name = frappe.db.get_value("Custom Field", {"dt": "POS Profile", "fieldname": fieldname})
		if name:
			frappe.delete_doc("Custom Field", name, ignore_permissions=True, force=True)
	frappe.clear_cache(doctype="POS Profile")
