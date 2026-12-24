# Copyright (c) 2026, RPOS and contributors
# For license information, please see license.txt

"""Two more reports work out their own last line (`D-451`).

Frappe keeps `add_total_row` as it stands on a report already installed.
"""

import frappe


def execute():
	for report in ("Item Sales", "Actual vs Theoretical Usage"):
		frappe.db.set_value("Report", report, "add_total_row", 0)
		frappe.clear_document_cache("Report", report)
