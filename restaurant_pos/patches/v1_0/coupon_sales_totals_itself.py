# Copyright (c) 2026, RPOS and contributors
# For license information, please see license.txt

"""Coupon Sales works out its own last line (`D-450`).

Frappe keeps `add_total_row` as it stands on a report already installed, so the
file alone would leave the summed averages, now with two total lines.
"""

import frappe


def execute():
	frappe.db.set_value("Report", "Coupon Sales", "add_total_row", 0)
	frappe.clear_document_cache("Report", "Coupon Sales")
