# Copyright (c) 2026, RPOS and contributors
# For license information, please see license.txt

"""Order lifecycle and money tests.

Refs: BR-010..BR-017, BR-024, BR-044, FR-2.1..FR-2.8, FR-10.4
"""

import uuid
from datetime import timedelta

import frappe
from frappe.utils import get_datetime, now_datetime

from restaurant_pos.api import order as api
from restaurant_pos.setup.test_fixtures import PROFILE
from restaurant_pos.tests.integration import RPOSTestCase
from restaurant_pos.utils import order as service
from restaurant_pos.utils import totals

BRANCH = "Riyadh"
ITEM = "RPOS-TEST-BURGER"


CASHIER = "rpos_order_cashier@example.com"


def _make_cashier() -> str:
	"""A user with the shipped POS Cashier defaults — no price-change right.

	**Only builds the defaults when they are missing.** `create_default_data`
	commits, and a commit in the middle of a test makes everything the class has
	built so far permanent — orders, invoices, payments — because the rollback
	that would have undone them runs once, at the end of the class. Three tests
	called this after opening a bill, and each of them left that bill behind.
	The defaults do not change between tests, so asking for them again bought
	nothing and cost a commit.
	"""
	if not frappe.db.exists("POS Permission Set", "POS Cashier"):
		from restaurant_pos.setup.defaults import create_default_data

		create_default_data()

	if not frappe.db.exists("User", CASHIER):
		frappe.get_doc(
			{
				"doctype": "User",
				"email": CASHIER,
				"first_name": "RPOS Order Cashier",
				"send_welcome_email": 0,
				"roles": [{"role": "POS Cashier"}],
			}
		).insert(ignore_permissions=True)

	frappe.db.set_value("POS Permission Set", "POS Cashier", "can_change_item_price", 0)
	return CASHIER


#: The suite's own price list, so a money assertion never depends on what the
#: site happens to be selling from.
TEST_PRICE_LIST = "RPOS Test Selling"
TEST_ITEM_RATE = 25


def _ensure_test_price_list() -> str:
	"""The list the suite sells from, with the test item at a known rate.

	The rate is *set*, not merely created: an earlier run — or the demo loader —
	may already have priced this item at something else, and an assertion about
	arithmetic must not depend on which ran last.
	"""
	if not frappe.db.exists("Price List", TEST_PRICE_LIST):
		frappe.get_doc(
			{
				"doctype": "Price List",
				"price_list_name": TEST_PRICE_LIST,
				"currency": "SAR",
				"selling": 1,
				"enabled": 1,
			}
		).insert(ignore_permissions=True)

	existing = frappe.db.get_value("Item Price", {"item_code": ITEM, "price_list": TEST_PRICE_LIST}, "name")
	if existing:
		frappe.db.set_value("Item Price", existing, "price_list_rate", TEST_ITEM_RATE)
	else:
		frappe.get_doc(
			{
				"doctype": "Item Price",
				"item_code": ITEM,
				"price_list": TEST_PRICE_LIST,
				"selling": 1,
				"price_list_rate": TEST_ITEM_RATE,
			}
		).insert(ignore_permissions=True)

	return TEST_PRICE_LIST


def _ensure_shift(profile: str) -> str:
	shift = frappe.db.get_value("Restaurant Shift", {"branch": BRANCH, "status": "open"}, "name")
	if not shift:
		shift = (
			frappe.get_doc(
				{
					"doctype": "Restaurant Shift",
					"title": "RPOS Test Shift",
					"branch": BRANCH,
					"shift_date": now_datetime().date(),
					"shift_type": "full_day",
					"status": "open",
					"opened_by": "Administrator",
					"opened_at": now_datetime(),
				}
			)
			.insert(ignore_permissions=True)
			.name
		)

	frappe.db.set_value("POS Profile", profile, "restaurant_shift", shift)
	_ensure_till(profile)
	return shift


def _ensure_till(profile: str) -> None:
	"""A drawer as well as a day — BR-044 needs both (D-054).

	Opened as Administrator through the real service rather than by writing a
	`POS Opening Entry` here: a fixture that builds the document by hand is a
	second definition of what an open till is, and the one the tests trust would
	be the one the app does not use.
	"""
	from restaurant_pos.utils import shift as shift_service

	user = frappe.session.user
	frappe.set_user("Administrator")
	try:
		shift_service.open_till(pos_profile=profile)
	finally:
		frappe.set_user(user)


def free_table(table: str) -> str:
	"""Make a table genuinely empty, not merely labelled empty.

	Writing `status = available` used to be enough because nothing looked past
	it. `release_table` believes the orders instead (`BR-066`), so a bill left
	behind by an earlier test keeps the table occupied — and the next test
	seats a second party onto it without meaning to. Three fixtures were doing
	this by hand and two of them were wrong.
	"""
	for name in service.open_orders_on(table):
		frappe.db.set_value("Restaurant Order", name, "status", "cancelled")

	frappe.db.set_value("Restaurant Table", table, {"status": "available", "current_order": None})
	return table


class OrderTestBase(RPOSTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.profile = PROFILE
		cls.section = frappe.db.get_value("POS Profile", cls.profile, "restaurant_section")
		cls.order_type = frappe.db.get_value("Restaurant Order Type", {"title": "Takeaway"}, "name")
		cls.dine_in = frappe.db.get_value("Restaurant Order Type", {"title": "Dine In"}, "name")
		cls.item = ITEM
		_ensure_shift(cls.profile)

		# The suite owns its price list outright rather than borrowing whatever
		# the site happens to have. Borrowing coupled every money assertion to
		# the demo data: the demo priced this burger at 10 and half the suite
		# started failing on `10.0 != 25`.
		cls.price_list = _ensure_test_price_list()

		# And it gives the terminal back afterwards (tearDownClass). Leaving it
		# pointed at a list the tests invented is how a demo site ends up with a
		# menu that has no prices at all: the dishes are priced in one list and
		# the till reads another.
		cls.original_price_list = frappe.db.get_value("POS Profile", cls.profile, "selling_price_list")
		frappe.db.set_value("POS Profile", cls.profile, "selling_price_list", cls.price_list)

		frappe.db.commit()

	@classmethod
	def tearDownClass(cls):
		# **Throw the class's own work away before saving anything of ours.**
		#
		# `RPOSTestCase` rolls back once per class — and its rollback is a
		# class *cleanup*, which runs after this method, not before it. So the
		# commit below was never saving one field: it was saving every order,
		# every invoice and every payment the class had just made, and the
		# rollback that followed found nothing left to undo.
		#
		# Measured before this line existed: 28,879 orders on the test site, of
		# which **14,919 still open**. `list_orders` does not bound the floor by
		# date on purpose (`D-146`), so every listing test read all of them —
		# sixty seconds each, and this one module was five sixths of the whole
		# gate's twenty minutes.
		#
		# A suite that leaves its data behind gets slower every time it runs,
		# and a check that costs twenty minutes is a check that gets skipped.
		frappe.db.rollback()

		if getattr(cls, "original_price_list", None):
			frappe.db.set_value("POS Profile", cls.profile, "selling_price_list", cls.original_price_list)
			frappe.db.commit()

		super().tearDownClass()

	def _order(self, **kwargs):
		return service.create_order(
			order_type=kwargs.pop("order_type", self.order_type),
			pos_profile=self.profile,
			**kwargs,
		)

	def _tax_the_terminal(self, template: str | None) -> None:
		frappe.db.set_value("POS Profile", self.profile, "taxes_and_charges", template)
		frappe.clear_document_cache("POS Profile", self.profile)

	def _charge_vat(self) -> None:
		"""15% on top of the price, for this test: the test terminal charges none by itself."""
		company, ours = frappe.db.get_value("POS Profile", self.profile, ["company", "taxes_and_charges"])
		title = "RPOS Test VAT On Top"
		template = frappe.db.get_value(
			"Sales Taxes and Charges Template", {"title": title, "company": company}
		) or (
			frappe.get_doc(
				{
					"doctype": "Sales Taxes and Charges Template",
					"title": title,
					"company": company,
					"taxes": [
						{
							"charge_type": "On Net Total",
							"account_head": frappe.db.get_value(
								"Account", {"company": company, "account_type": "Tax", "is_group": 0}
							),
							"description": "VAT 15%",
							"rate": 15,
						}
					],
				}
			)
			.insert(ignore_permissions=True)
			.name
		)
		self.addCleanup(self._tax_the_terminal, ours)
		self._tax_the_terminal(template)


class TestOrderCreation(OrderTestBase):
	def test_a_new_order_starts_as_draft(self):
		order = self._order()
		self.assertEqual(order.status, "draft")
		self.assertEqual(order.cashier, frappe.session.user)
		self.assertEqual(order.branch, BRANCH)
		self.assertTrue(order.name.startswith("RO-"))

	def test_dine_in_requires_a_table(self):
		"""FR-2.1 / BR-064."""
		with self.assertRaises(frappe.ValidationError):
			self._order(order_type=self.dine_in, cover_count=2)

	def test_dine_in_requires_a_cover_count(self):
		table = frappe.db.get_value("Restaurant Table", {"section": self.section, "is_active": 1}, "name")
		frappe.db.set_value("Restaurant Table", table, "status", "available")

		with self.assertRaises(frappe.ValidationError):
			self._order(order_type=self.dine_in, table=table)

	def test_seating_a_table_marks_it_occupied(self):
		"""BR-061."""
		table = frappe.db.get_value("Restaurant Table", {"section": self.section, "is_active": 1}, "name")
		frappe.db.set_value("Restaurant Table", table, {"status": "available", "current_order": None})

		order = self._order(order_type=self.dine_in, table=table, cover_count=4)

		self.assertEqual(frappe.db.get_value("Restaurant Table", table, "status"), "occupied")
		self.assertEqual(frappe.db.get_value("Restaurant Table", table, "current_order"), order.name)

	def test_an_occupied_table_cannot_be_seated_again(self):
		table = frappe.db.get_value("Restaurant Table", {"section": self.section, "is_active": 1}, "name")
		frappe.db.set_value("Restaurant Table", table, "status", "occupied")

		with self.assertRaises(frappe.ValidationError) as refused:
			self._order(order_type=self.dine_in, table=table, cover_count=2)

		# `D-355` — the number on the floor, not the record's name.
		number = frappe.db.get_value("Restaurant Table", table, "table_number")
		self.assertIn(str(number), str(refused.exception))
		self.assertNotIn(table, str(refused.exception))

	def test_delivery_requires_a_customer(self):
		delivery = frappe.db.get_value("Restaurant Order Type", {"title": "Delivery"}, "name")
		with self.assertRaises(frappe.ValidationError):
			self._order(order_type=delivery)

	def test_no_sales_without_an_open_shift(self):
		"""BR-044."""
		shift = frappe.db.get_value("POS Profile", self.profile, "restaurant_shift")
		frappe.db.set_value("Restaurant Shift", shift, "status", "closed")
		try:
			with self.assertRaises(frappe.ValidationError):
				self._order()
		finally:
			frappe.db.set_value("Restaurant Shift", shift, "status", "open")

	def test_a_bill_stops_growing_when_the_shift_closes(self):
		"""BR-044 — the other half of the rule.

		Refusing to *open* an order was never enough: a bill opened while the day
		was live could keep taking items after the count, and the shift report
		would be short by exactly what was rung up afterwards.
		"""
		order = self._order()
		# A real line first, so the quantity check below fails on the shift and
		# not on a row that was never there.
		service.add_item(order, item=self.item)

		shift = frappe.db.get_value("POS Profile", self.profile, "restaurant_shift")
		frappe.db.set_value("Restaurant Shift", shift, "status", "closed")
		try:
			with self.assertRaises(frappe.ValidationError):
				service.add_item(order, item=self.item)

			with self.assertRaises(frappe.ValidationError):
				service.set_item_qty(order, item_idx=1, qty=3)
		finally:
			frappe.db.set_value("Restaurant Shift", shift, "status", "open")

	def test_no_sales_without_an_open_drawer(self):
		"""BR-044, D-054 — a day is not enough; the money needs a till.

		Closing a drawer counts it and hands it back while the day carries on for
		whoever is next. A sale rung up after that count belongs to no drawer at
		all: it shows in the day's takings and in nobody's close, which is the one
		place a shortage is meant to be traceable to a person.
		"""
		from restaurant_pos.utils import shift as shift_service

		till = shift_service.selling_till(self.profile)
		frappe.db.set_value("POS Opening Entry", till.name, "status", "Closed")
		try:
			with self.assertRaises(frappe.ValidationError):
				self._order()
		finally:
			frappe.db.set_value("POS Opening Entry", till.name, "status", "Open")

	def test_a_closed_drawer_freezes_the_cart_both_ways(self):
		"""BR-044, D-056 — taking a line off is cart work too.

		Adding was blocked and removing was not, so an old bill could be opened
		and emptied after its shift was counted. A bill that *shrank* after the
		count is a shortfall nobody can trace, which is the same defect as one
		that grew.
		"""
		from restaurant_pos.utils import shift as shift_service

		order = self._order()
		service.add_item(order, item=self.item)
		service.add_item(order, item=self.item)

		till = shift_service.selling_till(self.profile)
		frappe.db.set_value("POS Opening Entry", till.name, "status", "Closed")
		try:
			with self.assertRaises(frappe.ValidationError):
				service.remove_item(order, item_idx=1)

			with self.assertRaises(frappe.ValidationError):
				service.void_item(order, item_idx=1, reason="after the count")
		finally:
			frappe.db.set_value("POS Opening Entry", till.name, "status", "Open")

	def test_a_held_draft_cannot_be_paid_with_the_drawer_closed(self):
		"""BR-044, D-055 — the hole the user found.

		Refusing to add items was not enough: a draft held over from an earlier
		shift could still be opened and paid, and the cash went into a drawer that
		had been counted and handed over an hour earlier.
		"""
		from restaurant_pos.utils import payment as payment_service
		from restaurant_pos.utils import shift as shift_service

		order = self._order()
		service.add_item(order, item=self.item)

		till = shift_service.selling_till(self.profile)
		frappe.db.set_value("POS Opening Entry", till.name, "status", "Closed")
		try:
			with self.assertRaises(frappe.ValidationError):
				payment_service.process_payment(
					order, payments=[{"method": "Cash", "amount": order.total_amount}]
				)
		finally:
			frappe.db.set_value("POS Opening Entry", till.name, "status", "Open")

	def test_an_inactive_order_type_is_refused(self):
		frappe.db.set_value("Restaurant Order Type", self.order_type, "is_active", 0)
		frappe.clear_cache(doctype="Restaurant Order Type")
		try:
			with self.assertRaises(frappe.ValidationError):
				self._order()
		finally:
			frappe.db.set_value("Restaurant Order Type", self.order_type, "is_active", 1)
			frappe.clear_cache(doctype="Restaurant Order Type")


class TestOrderItems(OrderTestBase):
	def test_adding_an_item_moves_draft_to_active(self):
		"""BR-011."""
		order = self._order()
		service.add_item(order, item=self.item, qty=1)
		self.assertEqual(order.status, "active")

	def test_the_price_comes_from_the_price_list(self):
		order = self._order()
		row = service.add_item(order, item=self.item, qty=1)
		self.assertEqual(row.rate, 25)

	def test_a_cashier_cannot_set_their_own_price(self):
		"""D-020 — the point of resolving the rate server-side.

		Runs as a cashier on purpose. As Administrator the override is
		legitimate, so asserting against the default test user would prove
		nothing.
		"""
		order = self._order()
		cashier = _make_cashier()

		frappe.set_user(cashier)
		frappe.local.rpos_permission_cache = {}
		try:
			with self.assertRaises(frappe.PermissionError):
				service.add_item(order, item=self.item, qty=1, rate=1)
		finally:
			frappe.set_user("Administrator")
			frappe.local.rpos_permission_cache = {}

	def test_a_permitted_price_override_is_audited(self):
		"""08 §5 — price_change leaves a trail naming who changed it."""
		order = self._order()
		service.add_item(order, item=self.item, qty=1, rate=30)

		entries = frappe.get_all(
			"POS Audit Log",
			filters={"restaurant_order": order.name, "action_type": "price_change"},
			fields=["details"],
		)
		self.assertTrue(entries)
		details = frappe.parse_json(entries[0].details)
		self.assertEqual(details["listed_rate"], 25)
		self.assertEqual(details["charged_rate"], 30)

	def _open_price(self, on: bool) -> None:
		frappe.db.set_value("Item", self.item, "rpos_open_price", int(on))
		frappe.clear_document_cache("Item", self.item)

	def test_an_open_price_is_typed_by_the_cashier_without_a_right(self):
		"""D-378 — the manager marked the dish; typing its price is the sale.

		As a cashier with no price-change right, and with no audit row: it is
		not an override of anything.
		"""
		order = self._order()
		cashier = _make_cashier()
		self._open_price(True)
		frappe.set_user(cashier)
		frappe.local.rpos_permission_cache = {}
		try:
			row = service.add_item(order, item=self.item, qty=1, rate=42.5)
		finally:
			frappe.set_user("Administrator")
			frappe.local.rpos_permission_cache = {}
			self._open_price(False)

		self.assertEqual(row.rate, 42.5)
		self.assertFalse(
			frappe.db.exists("POS Audit Log", {"restaurant_order": order.name, "action_type": "price_change"})
		)

	def test_an_open_price_must_be_said_and_more_than_zero(self):
		"""D-378 — no price, or nothing, is not a price."""
		order = self._order()
		self._open_price(True)
		try:
			for bad in (None, 0, -5):
				with self.assertRaises(frappe.ValidationError):
					service.add_item(order, item=self.item, qty=1, rate=bad)
		finally:
			self._open_price(False)

	def test_quantity_must_be_positive(self):
		order = self._order()
		for bad in (0, -1):
			with self.assertRaises(frappe.ValidationError):
				service.add_item(order, item=self.item, qty=bad)

	def test_a_closed_order_cannot_be_changed(self):
		"""BR-017."""
		order = self._order()
		frappe.db.set_value("Restaurant Order", order.name, "status", "closed")
		order.reload()

		with self.assertRaises(frappe.ValidationError):
			service.add_item(order, item=self.item, qty=1)

	def test_routing_is_recorded_on_the_line(self):
		order = self._order()
		row = service.add_item(order, item=self.item, qty=1)
		self.assertIn("production_center", row.as_dict())


class TestTheSameItemAgain(OrderTestBase):
	"""`D-352` — a second tap or a second scan raises the line; it does not add one."""

	def _add(self, order, **kwargs):
		return service.add_item(order, item=ITEM, join=True, **kwargs)

	def test_it_raises_the_line_that_is_there(self):
		order = self._order()
		self._add(order)
		row = self._add(order, qty=2)

		self.assertEqual(len(order.items), 1)
		self.assertEqual(row.qty, 3)
		self.assertEqual(row.amount, 3 * TEST_ITEM_RATE)
		self.assertEqual(order.subtotal, 3 * TEST_ITEM_RATE)

	def test_the_till_s_own_add_is_the_one_that_joins(self):
		created = api.create_order(order_type=self.order_type, pos_profile=self.profile)
		first = api.add_item(created["order_name"], ITEM)
		second = api.add_item(created["order_name"], ITEM)

		self.assertEqual(second["row_idx"], first["row_idx"])
		order = frappe.get_doc("Restaurant Order", created["order_name"])
		self.assertEqual([(line.item, line.qty) for line in order.items], [(ITEM, 2)])

	def test_a_line_the_kitchen_has_is_left_alone(self):
		"""The cook was told one. A second is a line of its own, on the next ticket."""
		order = self._order()
		sent = self._add(order)
		sent.status = "sent"
		order.save(ignore_permissions=True)

		late = self._add(order)

		self.assertEqual([(line.status, line.qty) for line in order.items], [("sent", 1), ("pending", 1)])
		self.assertNotEqual(late.idx, sent.idx)
		# And the one after that joins the late one, never the sent one.
		self._add(order)
		self.assertEqual([(line.status, line.qty) for line in order.items], [("sent", 1), ("pending", 2)])

	def test_a_different_note_or_price_is_a_different_line(self):
		order = self._order()
		self._add(order)
		self._add(order, notes="No onion")
		self._add(order, rate=TEST_ITEM_RATE + 5)

		self.assertEqual(len(order.items), 3)
		# The same note again is the same line again.
		self._add(order, notes="No onion")
		self.assertEqual([line.qty for line in order.items], [1, 2, 1])

	def test_a_voided_line_is_not_brought_back(self):
		order = self._order()
		gone = self._add(order)
		gone.status, gone.void_reason = "void", "Rung up by mistake"
		order.save(ignore_permissions=True)

		self._add(order)

		self.assertEqual([(line.status, line.qty) for line in order.items], [("void", 1), ("pending", 1)])

	def test_without_join_every_add_is_a_line(self):
		"""What a replay of an offline bill relies on: the lines the cashier saw."""
		order = self._order()
		service.add_item(order, item=ITEM)
		service.add_item(order, item=ITEM)

		self.assertEqual(len(order.items), 2)


class TestVoidAndCancel(OrderTestBase):
	def test_voiding_needs_a_reason(self):
		order = self._order()
		service.add_item(order, item=self.item, qty=1)

		with self.assertRaises(frappe.ValidationError):
			service.void_item(order, item_idx=1, reason="  ")

	def test_voiding_removes_the_line_from_the_total(self):
		"""BR-013."""
		order = self._order()
		service.add_item(order, item=self.item, qty=2)
		before = order.subtotal

		service.add_item(order, item=self.item, qty=1)
		service.void_item(order, item_idx=1, reason="Customer changed mind")

		self.assertEqual(before, 50)
		self.assertEqual(order.subtotal, 25, "the other line's")
		self.assertEqual(order.items[0].status, "void")
		self.assertEqual(order.items[0].voided_by, frappe.session.user)

	# BR-013 — voiding a line the kitchen already has raises a Void KOT. Tested
	# end to end against real tickets in test_kitchen.TestVoidKot, rather than
	# with a hand-forged "sent" status here.

	def test_the_last_line_never_comes_off_by_itself(self):
		"""`D-498` — emptying a bill was cancelling it with no manager and no reason."""
		order = self._order()
		service.add_item(order, item=self.item, qty=1)
		with self.assertRaises(frappe.ValidationError):
			service.remove_item(order, item_idx=1)
		with self.assertRaises(frappe.ValidationError):
			service.void_item(order, item_idx=1, reason="RPOS test")

		# The next guest's dish goes on, and the old one comes off.
		service.add_item(order, item=self.item, qty=2)
		service.void_item(order, item_idx=1, reason="RPOS test")
		with self.assertRaises(frappe.ValidationError, msg="a voided line is not one left"):
			service.remove_item(order, item_idx=2)

		service.cancel_order(order, reason="RPOS test")
		self.assertEqual(order.status, "cancelled")

	def test_voiding_is_audited(self):
		order = self._order()
		service.add_item(order, item=self.item, qty=1)
		service.add_item(order, item=self.item, qty=1)
		service.void_item(order, item_idx=1, reason="Wrong item")

		entry = frappe.get_all(
			"POS Audit Log",
			filters={"restaurant_order": order.name, "action_type": "void_item"},
			fields=["reason"],
		)
		self.assertTrue(entry)
		self.assertEqual(entry[0].reason, "Wrong item")

	def test_cancelling_needs_a_reason(self):
		order = self._order()
		with self.assertRaises(frappe.ValidationError):
			service.cancel_order(order, reason="")

	def test_cancelling_frees_the_table(self):
		"""BR-062."""
		table = frappe.db.get_value("Restaurant Table", {"section": self.section, "is_active": 1}, "name")
		free_table(table)
		order = self._order(order_type=self.dine_in, table=table, cover_count=2)

		service.cancel_order(order, reason="Customer left")

		self.assertEqual(order.status, "cancelled")
		self.assertEqual(frappe.db.get_value("Restaurant Table", table, "status"), "available")

	def test_a_bill_somebody_else_already_cancelled_is_refused(self):
		"""Two cashiers, one bill — the user's question, and the answer.

		A floor list can be up to fifteen seconds behind another terminal
		(`D-180`), so a row that is already dead can still be tapped here. The
		screen is not what stops it: **this is**. The second cancellation is
		refused outright, and the bill keeps the first one's reason and the
		first one's name on it.

		Not the same as replaying one cancellation from the offline queue — that
		carries the same `queue_id` and is answered from the first result
		(`test_replaying_cancel_order_is_accepted_and_changes_nothing`). Two
		people are two different actions, and the second is a mistake.
		"""
		order = self._order()
		service.cancel_order(order, reason="Table walked out")
		cancelled_by = frappe.db.get_value("Restaurant Order", order.name, "cancelled_by")

		order.reload()
		with self.assertRaises(frappe.ValidationError):
			service.cancel_order(order, reason="Wrong bill")

		order.reload()
		self.assertEqual(order.status, "cancelled")
		self.assertEqual(order.cancel_reason, "Table walked out")
		self.assertEqual(order.cancelled_by, cancelled_by)

	def test_a_paid_order_cannot_be_cancelled(self):
		"""BR-014 — use a return instead."""
		order = self._order()
		frappe.db.set_value("Restaurant Order", order.name, "status", "closed")
		order.reload()

		with self.assertRaises(frappe.ValidationError):
			service.cancel_order(order, reason="Mistake")

	def test_the_state_machine_refuses_impossible_moves(self):
		"""BR-010."""
		order = self._order()
		order.status = "closed"
		with self.assertRaises(frappe.ValidationError):
			service.assert_transition(order, "active")


class _StubOrder:
	"""A stand-in for a Restaurant Order document.

	Deliberately not ``frappe._dict``: that is a dict subclass, so ``.items``
	resolves to the dict method rather than the order lines and ``calculate``
	silently iterates nothing.
	"""

	def __init__(self, items, discount_type=None, discount_value=0):
		self.items = items
		self.discount_type = discount_type
		self.discount_value = discount_value
		self.pos_profile = None


class TestTotals(RPOSTestCase):
	"""FR-10.4 and BR-024."""

	def test_rounding_is_to_the_nearest_five_halalas(self):
		"""BR-024, using exactly the algorithm ERPNext applies to rounded_total.

		An exact half rounds *down* — that is what
		``round_based_on_smallest_currency_fraction`` does, and matching the
		invoice matters more than which way the half goes (D-023).
		"""
		# The two exact halves below (10.025, and 47.125 by another route) are
		# decided by `System Settings.rounding_method`, not by BR-024, which is
		# silent on a bill landing between two steps. `setup/test_fixtures`
		# pins it to Banker's Rounding so this table means something.
		cases = {
			10.00: 10.00,
			10.01: 10.00,
			10.02: 10.00,
			10.03: 10.05,
			10.024: 10.00,
			10.025: 10.00,
			10.026: 10.05,
			47.13: 47.15,
			47.17: 47.15,
		}
		for raw, expected in cases.items():
			self.assertAlmostEqual(totals.round_to_step(raw), expected, places=2, msg=f"{raw}")

	def test_percentage_discount(self):
		self.assertEqual(totals.discount_amount(100, "percentage", 10), 10)

	def test_an_amount_discount_cannot_exceed_the_subtotal(self):
		self.assertEqual(totals.discount_amount(40, "amount", 100), 40)

	def test_a_percentage_over_100_is_refused(self):
		with self.assertRaises(frappe.ValidationError):
			totals.discount_amount(100, "percentage", 150)

	def test_discount_applies_before_tax(self):
		"""FR-10.4 — taxing before discounting over-collects VAT."""
		order = _StubOrder(
			[frappe._dict(amount=100, status="pending")],
			discount_type="percentage",
			discount_value=10,
		)

		original = totals.tax_rate_for
		totals.tax_rate_for = lambda _profile: 15.0
		try:
			totals.calculate(order)
		finally:
			totals.tax_rate_for = original

		self.assertEqual(order.subtotal, 100)
		self.assertEqual(order.discount_amount, 10)
		self.assertEqual(order.tax_amount, 13.5)  # 15% of 90, not of 100
		self.assertEqual(order.total_amount, 103.5)

	def test_voided_lines_are_excluded(self):
		order = _StubOrder(
			[
				frappe._dict(amount=25, status="pending"),
				frappe._dict(amount=25, status="void"),
			]
		)
		original = totals.tax_rate_for
		totals.tax_rate_for = lambda _p: 0.0
		try:
			totals.calculate(order)
		finally:
			totals.tax_rate_for = original

		self.assertEqual(order.subtotal, 25)


class TestIdempotency(OrderTestBase):
	"""09 §8 — a replayed queue_id must never create a second document."""

	def test_replaying_create_order_returns_the_same_order(self):
		queue_id = str(uuid.uuid4())

		first = api.create_order(order_type=self.order_type, pos_profile=self.profile, queue_id=queue_id)
		second = api.create_order(order_type=self.order_type, pos_profile=self.profile, queue_id=queue_id)

		self.assertEqual(first["order_name"], second["order_name"])
		self.assertTrue(second.get("already_processed"))
		self.assertEqual(
			frappe.db.count("Restaurant Order", {"offline_queue_id": queue_id}),
			1,
		)

	def test_replaying_add_item_does_not_duplicate_the_line(self):
		created = api.create_order(order_type=self.order_type, pos_profile=self.profile)
		queue_id = str(uuid.uuid4())

		api.add_item(created["order_name"], item=self.item, qty=1, queue_id=queue_id)
		api.add_item(created["order_name"], item=self.item, qty=1, queue_id=queue_id)

		order = frappe.get_doc("Restaurant Order", created["order_name"])
		self.assertEqual(len(order.items), 1)

	def test_replaying_cancel_order_is_accepted_and_changes_nothing(self):
		"""The offline queue defers this one, so it is replayed by design.

		Cancelling twice would otherwise hit the "already cancelled" guard and
		the queue would mark a perfectly good entry as failed.
		"""
		created = api.create_order(order_type=self.order_type, pos_profile=self.profile)
		queue_id = str(uuid.uuid4())

		first = api.cancel_order(created["order_name"], reason="RPOS test", queue_id=queue_id)
		second = api.cancel_order(created["order_name"], reason="RPOS test", queue_id=queue_id)

		self.assertEqual(second["status"], first["status"])
		self.assertTrue(second.get("already_processed"))

		order = frappe.get_doc("Restaurant Order", created["order_name"])
		self.assertEqual(order.status, "cancelled")

	def test_two_different_queue_ids_both_apply(self):
		created = api.create_order(order_type=self.order_type, pos_profile=self.profile)

		api.add_item(created["order_name"], item=self.item, qty=1, queue_id=str(uuid.uuid4()))
		api.add_item(created["order_name"], item=self.item, qty=1, queue_id=str(uuid.uuid4()))

		# Both were applied — on one line since `D-352`, which is what two asks
		# for the same thing are. What must not happen is one of them being lost.
		order = frappe.get_doc("Restaurant Order", created["order_name"])
		self.assertEqual(sum(line.qty for line in order.items), 2)


class TestTableIsPerOrderType(OrderTestBase):
	"""`requires_table` is a setting, not a rule about dine-in.

	Plenty of restaurants run dine-in with no table plan: the customer takes a
	seat and the cashier rings it up. Forcing a table on every dine-in order
	would make the app unusable for them.
	"""

	def setUp(self):
		self.original = frappe.db.get_value("Restaurant Order Type", self.dine_in, "requires_table")

	def tearDown(self):
		frappe.db.set_value("Restaurant Order Type", self.dine_in, "requires_table", self.original)
		frappe.db.set_value("Restaurant Order Type", self.dine_in, "requires_cover_count", 1)
		frappe.clear_cache(doctype="Restaurant Order Type")

	def _seat_nobody(self):
		frappe.db.set_value("Restaurant Order Type", self.dine_in, "requires_table", 0)
		frappe.db.set_value("Restaurant Order Type", self.dine_in, "requires_cover_count", 0)
		frappe.clear_cache(doctype="Restaurant Order Type")

	def test_dine_in_without_tables_opens_straight_away(self):
		self._seat_nobody()

		order = self._order(order_type=self.dine_in)

		self.assertIsNone(order.table)
		self.assertEqual(order.status, "draft")

	def test_the_order_still_belongs_to_the_terminal_s_hall(self):
		"""The section is what tells the kitchen where to carry it (D-040)."""
		self._seat_nobody()

		order = self._order(order_type=self.dine_in)

		self.assertEqual(order.section, self.section)

	def test_a_table_may_still_be_given(self):
		"""Off means optional, not forbidden — the floor pane can still seat it."""
		self._seat_nobody()
		table = frappe.db.get_value("Restaurant Table", {"section": self.section, "is_active": 1}, "name")
		frappe.db.set_value("Restaurant Table", table, {"status": "available", "current_order": None})

		order = self._order(order_type=self.dine_in, table=table)

		self.assertEqual(order.table, table)


class TestCoverCountIsItsOwnSetting(OrderTestBase):
	"""BR-064 / FR-2.1a — counting guests is not the same question as seating them.

	Plenty of restaurants seat people without counting them, and the two flags
	move independently. Coupling them meant a dine-in type with tables switched
	off still refused every order for a guest count nobody was asked for.
	"""

	def setUp(self):
		self.original = frappe.db.get_value(
			"Restaurant Order Type", self.dine_in, ["requires_table", "requires_cover_count"], as_dict=True
		)
		frappe.db.set_value("Restaurant Order Type", self.dine_in, "requires_table", 0)
		frappe.clear_cache(doctype="Restaurant Order Type")

	def tearDown(self):
		frappe.db.set_value("Restaurant Order Type", self.dine_in, dict(self.original))
		frappe.clear_cache(doctype="Restaurant Order Type")

	def _covers(self, wanted: int) -> None:
		frappe.db.set_value("Restaurant Order Type", self.dine_in, "requires_cover_count", wanted)
		frappe.clear_cache(doctype="Restaurant Order Type")

	def test_no_table_but_still_counting_guests_asks_for_a_number(self):
		self._covers(1)

		with self.assertRaises(frappe.ValidationError):
			self._order(order_type=self.dine_in)

	def test_the_number_is_accepted_without_a_table(self):
		self._covers(1)

		order = self._order(order_type=self.dine_in, cover_count=4)

		self.assertEqual(order.cover_count, 4)
		self.assertIsNone(order.table)

	def test_neither_setting_means_neither_question(self):
		self._covers(0)

		order = self._order(order_type=self.dine_in)

		self.assertEqual(order.cover_count, 0)
		self.assertIsNone(order.table)


class TestRemovingBeforeTheKitchenSeesIt(OrderTestBase):
	"""FR-2.5 — a mis-tap is not a void.

	The customer says rice and means bulgur, or the finger lands one button
	over. Until the ticket prints that is composing an order, and a reason box
	on every correction costs seconds at every till in the shop.
	"""

	def test_a_pending_line_comes_off_with_no_reason(self):
		order = self._order()
		service.add_item(order, item=self.item, qty=1)

		service.add_item(order, item=self.item, qty=1)
		service.remove_item(order, item_idx=1)

		self.assertEqual(len(order.items), 1)

	def test_the_total_follows(self):
		order = self._order()
		service.add_item(order, item=self.item, qty=1)
		service.add_item(order, item=self.item, qty=1)
		both = order.total_amount

		service.remove_item(order, item_idx=2)

		self.assertEqual(len(order.items), 1)
		self.assertLess(order.total_amount, both)

	def test_it_leaves_no_trail(self):
		"""Adding a line is not audited either; this is the same act."""
		order = self._order()
		service.add_item(order, item=self.item, qty=1)

		service.add_item(order, item=self.item, qty=1)
		service.remove_item(order, item_idx=1)

		entries = frappe.get_all("POS Audit Log", filters={"restaurant_order": order.name})
		self.assertFalse(entries, entries)

	def test_a_sent_line_is_refused_and_pointed_at_the_void(self):
		order = self._order()
		row = service.add_item(order, item=self.item, qty=1)
		row.status = "sent"
		order.save(ignore_permissions=True)

		with self.assertRaises(frappe.ValidationError):
			service.remove_item(order, item_idx=1)

	def test_a_closed_order_is_refused(self):
		order = self._order()
		service.add_item(order, item=self.item, qty=1)
		frappe.db.set_value("Restaurant Order", order.name, "status", "closed")
		order.reload()

		with self.assertRaises(frappe.ValidationError):
			service.remove_item(order, item_idx=1)

	def test_voiding_a_sent_line_still_wants_a_reason(self):
		"""The rule did not go away; it moved to where the food is real."""
		order = self._order()
		row = service.add_item(order, item=self.item, qty=1)
		row.status = "sent"
		order.save(ignore_permissions=True)

		with self.assertRaises(frappe.ValidationError):
			service.void_item(order, item_idx=1, reason="")


class TheClockMayStepBackBetweenOpeningAndPaying(OrderTestBase):
	"""`D-261` — a correction of a second must not refuse a sale.

	The rule it relaxes is there to catch nonsense: a bill closed yesterday and
	opened today. It was a strict comparison, which also catches the clock being
	corrected between the two `now_datetime()` calls that stamp one bill — and
	that is not a hypothetical. Sampling this machine's clock for twenty seconds
	caught it stepping **back 1.218 seconds**, and a payment was refused on a bill
	opened and settled inside the same second.
	"""

	def test_a_bill_settled_a_second_before_it_opened_still_saves(self):
		order = self._order()
		opened = get_datetime(order.opened_at)

		order.closed_at = opened - timedelta(seconds=1)
		order.save(ignore_permissions=True)

		self.assertTrue(order.closed_at)

	def test_a_bill_closed_before_it_opened_by_any_real_margin_is_still_refused(self):
		"""The nonsense the rule was written for is still nonsense."""
		order = self._order()

		order.closed_at = get_datetime(order.opened_at) - timedelta(hours=1)

		with self.assertRaises(frappe.ValidationError):
			order.save(ignore_permissions=True)
