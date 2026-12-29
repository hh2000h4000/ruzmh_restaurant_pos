# Copyright (c) 2026, RPOS and contributors
# For license information, please see license.txt

"""What a report's page asks before it runs (`D-468`)."""

import frappe

from restaurant_pos.utils import reporting


@frappe.whitelist()
def business_today() -> str:
	"""The date tonight's sales are under, for whoever may read the business days."""
	frappe.has_permission("Restaurant Shift", "read", throw=True)
	return str(reporting.business_today(reporting.branches(frappe._dict())))
