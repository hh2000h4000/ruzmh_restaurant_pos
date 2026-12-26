# Copyright (c) 2026, RPOS and contributors
# For license information, please see license.txt

"""The reports a manager was named on and could not open (`D-466`).

Frappe asks for the `report` right on a report's own DocType as well as the
report's role list. Written here too, not left to the import: a report somebody
edited on the site is newer than the file, and the import passes it by.
"""

import frappe

REF_DOCTYPES = {
	"Drawer Variances": "Restaurant Shift",
	"Hours Worked": "Restaurant Shift",
	"Actual vs Theoretical Usage": "Restaurant Order",
	"Sales Exceptions": "Restaurant Order",
	"VAT Return": "POS Posting Batch",
}


def execute():
	for report, doctype in REF_DOCTYPES.items():
		frappe.db.set_value("Report", report, "ref_doctype", doctype)
		frappe.clear_document_cache("Report", report)
