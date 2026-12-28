# Copyright (c) 2026, RPOS and contributors
# For license information, please see license.txt

"""A device is its branch: the rest of ERPNext's form is filled from it (`D-400`).

Refs: D-337, D-392, D-400
"""

import uuid

import frappe

from restaurant_pos.setup.test_fixtures import BRANCH, PROFILE
from restaurant_pos.tests.integration import RPOSTestCase
from restaurant_pos.tests.test_permissions import _make_user
from restaurant_pos.utils import device, quick_setup, terminal_branch, terminal_defaults
from restaurant_pos.utils.sale_doc import SALE


def _new(**fields):
	return frappe.get_doc(
		{"doctype": "POS Profile", "name": f"RPOS Defaults Till {uuid.uuid4().hex[:6]}", **fields}
	)


class ADeviceIsItsBranch(RPOSTestCase):
	def setUp(self):
		frappe.set_user("Administrator")
		self.company = frappe.db.get_value("Branch", BRANCH, "company")
		self.vat = frappe.db.get_value("POS Profile", PROFILE, "taxes_and_charges")

	def test_a_branch_and_nothing_else_makes_a_device_that_saves(self):
		"""Everything ERPNext requires is answered by the branch."""
		doc = _new(rpos_branch=BRANCH, taxes_and_charges=self.vat).insert(ignore_permissions=True)

		self.assertEqual(doc.company, self.company)
		self.assertEqual(doc.warehouse, frappe.db.get_value("Branch", BRANCH, "default_warehouse"))
		self.assertEqual(doc.currency, frappe.db.get_value("Company", self.company, "default_currency"))
		self.assertTrue(doc.write_off_account)
		self.assertTrue(doc.write_off_cost_center)
		self.assertTrue(doc.customer)
		self.assertTrue(doc.selling_price_list)
		self.assertEqual(len(doc.payments), 1)

	def test_what_was_chosen_is_kept(self):
		"""A device set apart from its branch on purpose stays apart."""
		chosen = frappe.db.get_value(
			"Price List", {"selling": 1, "enabled": 1}, "name", order_by="creation desc"
		)
		doc = _new(rpos_branch=BRANCH, taxes_and_charges=self.vat, selling_price_list=chosen)

		terminal_defaults.fill_from_branch(doc)

		self.assertEqual(doc.selling_price_list, chosen)
		self.assertEqual(doc.taxes_and_charges, self.vat)

	def test_the_tax_comes_from_the_company_default(self):
		doc = _new(rpos_branch=BRANCH)
		default = terminal_defaults.default_tax_template(self.company)

		terminal_defaults.fill_from_branch(doc)

		self.assertEqual(doc.taxes_and_charges, default)

	def test_with_no_default_tax_the_device_is_refused_not_saved_without_vat(self):
		if terminal_defaults.default_tax_template(self.company):
			self.skipTest("this company marks a default tax template")
		with self.assertRaises(frappe.MandatoryError):
			_new(rpos_branch=BRANCH).insert(ignore_permissions=True)

	def test_a_device_with_no_branch_is_refused(self):
		with self.assertRaises(frappe.MandatoryError):
			_new(company=self.company, taxes_and_charges=self.vat).insert(ignore_permissions=True)


class AShopsDeviceIsERPNexts(RPOSTestCase):
	"""`D-489` — a shop on the same site sells and closes on ERPNext's own point of sale."""

	def setUp(self):
		frappe.set_user("Administrator")
		self.company = frappe.db.get_value("Branch", BRANCH, "company")
		self.vat = frappe.db.get_value("POS Profile", PROFILE, "taxes_and_charges")

	def _shop(self, **fields):
		basics = quick_setup.company_basics(self.company)
		return _new(
			rpos_used_for=terminal_branch.SHOP,
			company=self.company,
			currency=frappe.db.get_value("Company", self.company, "default_currency"),
			warehouse=basics.warehouse,
			write_off_account=basics.write_off,
			write_off_cost_center=basics.cost_center,
			write_off_limit=1,
			payments=[{"mode_of_payment": quick_setup.cash_method(self.company), "default": 1}],
			**fields,
		).insert(ignore_permissions=True)

	def test_a_new_device_is_a_restaurants(self):
		self.assertEqual(frappe.new_doc("POS Profile").rpos_used_for, terminal_branch.RESTAURANT)

	def test_it_saves_with_no_branch_tax_or_customer(self):
		shop = self._shop()

		self.assertFalse(shop.taxes_and_charges or shop.customer)
		self.assertFalse(terminal_branch.is_till(shop.name))
		self.assertNotIn(shop.name, terminal_branch.all_terminals())
		with self.assertRaises(frappe.ValidationError):
			device.issue_code(shop.name)

	def test_it_opens_sells_and_closes_as_erpnext_does(self):
		"""The whole of ERPNext's own day: its closing lists the sale and takes it to the books."""
		from erpnext.accounts.doctype.pos_closing_entry.pos_closing_entry import (
			make_closing_entry_from_opening,
		)

		shop = self._shop(customer=quick_setup.walk_in_customer())
		cash = shop.payments[0].mode_of_payment
		seller = _make_user("rpos.shop@example.com", "Accounts User")
		opening = frappe.get_doc(
			{
				"doctype": "POS Opening Entry",
				"pos_profile": shop.name,
				"company": self.company,
				"user": seller,
				"period_start_date": frappe.utils.now_datetime(),
				"balance_details": [{"mode_of_payment": cash, "opening_amount": 0}],
			}
		).insert()
		opening.submit()

		item = frappe.get_doc(
			{
				"doctype": "Item",
				"item_code": f"Shop Thing {uuid.uuid4().hex[:6]}",
				"item_group": frappe.db.get_value("Item Group", {"is_group": 0}, "name"),
				"stock_uom": "Nos",
				"is_stock_item": 0,
			}
		).insert(ignore_permissions=True)
		sale = frappe.get_doc(
			{
				"doctype": SALE,
				"is_pos": 1,
				"pos_profile": shop.name,
				"company": self.company,
				"customer": shop.customer,
				"items": [{"item_code": item.name, "qty": 1, "rate": 40}],
				"payments": [{"mode_of_payment": cash, "amount": 40}],
			}
		)
		sale.insert()
		# ERPNext lists a drawer's sales by who made them.
		sale.db_set("owner", seller)
		sale.submit()
		self.assertFalse(sale.rpos_branch)

		# Mid-drawer it stays a shop's.
		shop.reload()
		shop.update({"rpos_used_for": terminal_branch.RESTAURANT, "rpos_branch": BRANCH})
		with self.assertRaisesRegex(frappe.ValidationError, shop.name):
			shop.save()

		closing = make_closing_entry_from_opening(opening)
		self.assertEqual([row.pos_invoice for row in closing.pos_invoices], [sale.name])
		for row in closing.payment_reconciliation:
			row.closing_amount = row.expected_amount
		closing.insert()
		closing.submit()

		self.assertEqual(frappe.db.get_value("POS Opening Entry", opening.name, "status"), "Closed")
		merged = frappe.db.get_value(SALE, sale.name, "consolidated_invoice")
		self.assertEqual(frappe.db.get_value("Sales Invoice", merged, "docstatus"), 1)

	def test_a_till_that_has_not_sold_can_become_one_and_drops_what_was_ours(self):
		till = _new(rpos_branch=BRANCH, taxes_and_charges=self.vat).insert(ignore_permissions=True)
		device.issue_code(till.name)
		till.reload()
		till.rpos_used_for = terminal_branch.SHOP
		till.save()

		self.assertFalse(any(till.get(field) for field in terminal_branch.OURS))

	def test_a_till_that_sold_stays_a_till(self):
		till = _new(rpos_branch=BRANCH, taxes_and_charges=self.vat).insert(ignore_permissions=True)
		order = frappe.new_doc("Restaurant Order")
		order.update({"name": f"SOLD-{till.name}", "pos_profile": till.name})
		order.db_insert()
		till.rpos_used_for = terminal_branch.SHOP
		with self.assertRaisesRegex(frappe.ValidationError, till.name):
			till.save()

	def test_a_profile_from_before_the_app_is_marked_a_shops(self):
		shop = self._shop()
		frappe.db.set_value("POS Profile", shop.name, "rpos_used_for", terminal_branch.RESTAURANT)

		terminal_branch.mark_shops()

		self.assertEqual(frappe.db.get_value("POS Profile", shop.name, "rpos_used_for"), terminal_branch.SHOP)
		self.assertEqual(
			frappe.db.get_value("POS Profile", PROFILE, "rpos_used_for"), terminal_branch.RESTAURANT
		)


class TheFormFillsWhenTheBranchIsPicked(RPOSTestCase):
	"""The browser checks required fields before a save reaches the server, so the
	form asks for the answers as soon as the branch is chosen (`D-400`)."""

	def test_the_form_is_given_what_the_save_would_fill(self):
		from restaurant_pos.api import desk

		frappe.set_user("Administrator")
		answers = desk.terminal_defaults(BRANCH)

		saved = _new(rpos_branch=BRANCH)
		terminal_defaults.fill_from_branch(saved)
		for field in terminal_defaults.FILLED:
			self.assertEqual(answers[field], saved.get(field), field)
		self.assertEqual([row["mode_of_payment"] for row in answers["payments"]], ["Cash"])

	def test_a_cashier_cannot_ask_for_them(self):
		from restaurant_pos.api import desk
		from restaurant_pos.tests.test_permissions import CASHIER, _make_user

		frappe.set_user(_make_user(CASHIER, "POS Cashier"))
		try:
			with self.assertRaises(frappe.PermissionError):
				desk.terminal_defaults(BRANCH)
		finally:
			frappe.set_user("Administrator")


class TheFormAsksTheEssentialsFirst(RPOSTestCase):
	def test_ours_sit_in_a_tab_of_their_own_and_erpnext_keeps_its_layout(self):
		"""`docs/17` break 16 — a full field order threw ERPNext 16's new fields to
		the end of the form. Ours are a tab; ERPNext's are where ERPNext put them."""
		meta = frappe.get_meta("POS Profile", cached=False)
		names = [df.fieldname for df in meta.fields]
		start = names.index("rpos_tab")
		end = next(i for i, df in enumerate(meta.fields) if i > start and df.fieldtype == "Tab Break")

		for field in ("rpos_branch", "restaurant_section", "allowed_order_types", "rpos_alert_volume"):
			self.assertTrue(start < names.index(field) < end, field)
		self.assertLess(names.index("company"), start, "ERPNext's first tab stays first")
		self.assertFalse(
			frappe.db.exists("Property Setter", {"doc_type": "POS Profile", "property": "field_order"})
		)
		for field in ("company", "payments"):
			self.assertTrue(meta.get_field(field).reqd, field)
		for field in ("rpos_branch", "customer", "taxes_and_charges", "selling_price_list"):
			self.assertTrue(meta.get_field(field).mandatory_depends_on, field)

	def test_the_device_list_shows_and_filters_by_branch(self):
		"""`D-401` — the column that tells tills apart."""
		branch = frappe.get_meta("POS Profile", cached=False).get_field("rpos_branch")
		self.assertTrue(branch.in_list_view)
		self.assertTrue(branch.in_standard_filter)
