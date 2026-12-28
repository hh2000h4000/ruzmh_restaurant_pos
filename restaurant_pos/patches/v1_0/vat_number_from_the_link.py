# Copyright (c) 2026, RPOS and contributors
# For license information, please see license.txt

"""A company linked to ZATCA before `D-487` prints its VAT number too."""

import frappe

from restaurant_pos.utils import zatca, zatca_setup


def execute():
	if zatca.INTEGRATION not in frappe.get_installed_apps():
		return
	for company in frappe.get_all("ZATCA Business Settings", pluck="company"):
		zatca_setup.fill(company)
