# Copyright (c) 2026, RPOS and contributors
# For license information, please see license.txt

"""`docs/17` break 6 — ERPNext 16 starts a new site in Sales Invoice mode, and
in that mode every `POS Invoice` our tills make is refused."""

import frappe

from restaurant_pos.overrides.pos_invoice import use_pos_invoices
from restaurant_pos.tests.integration import RPOSTestCase


class TheTillsSellPOSInvoices(RPOSTestCase):
	def tearDown(self):
		frappe.db.set_single_value("POS Settings", "invoice_type", "POS Invoice")
		super().tearDown()

	def test_install_turns_a_new_site_to_pos_invoices(self):
		frappe.db.set_single_value("POS Settings", "invoice_type", "Sales Invoice")

		use_pos_invoices()

		self.assertEqual(frappe.db.get_single_value("POS Settings", "invoice_type"), "POS Invoice")

	def test_the_settings_refuse_sales_invoice_mode_while_a_till_exists(self):
		self.assertTrue(frappe.db.exists("POS Profile", {"rpos_branch": ("is", "set")}))
		settings = frappe.get_doc("POS Settings")
		settings.invoice_type = "Sales Invoice"

		with self.assertRaises(frappe.ValidationError) as caught:
			settings.save(ignore_permissions=True)
		self.assertIn("Restaurant POS", str(caught.exception))
