# Copyright (c) 2026, RPOS and contributors
# For license information, please see license.txt

"""The business day, and the tills that work inside it.

Two rules carry the weight here.

**Credit never enters the count** (D-029, D-046). A delivery platform already
took the customer's money, so it must not be counted into the cash a drawer is
expected to hold — otherwise every close shows a shortfall the size of the day's
app orders and the variance figure stops meaning anything.

**The two levels are separate** (D-047). A till session is one cashier and one
drawer; a business day is the branch. Closing one is not closing the other.

Refs: FR-8.1..8.3, BR-040..BR-045, D-029, D-046, D-047
"""

from unittest.mock import patch

import frappe
from frappe.utils import add_to_date, flt, now_datetime

from restaurant_pos.tests.integration import RPOSTestCase
from restaurant_pos.tests.test_order import BRANCH, ITEM, OrderTestBase
from restaurant_pos.tests.test_payment import CASH, _ensure_fiscal_year
from restaurant_pos.utils import kitchen, payment, printing, reporting, returns
from restaurant_pos.utils import order as orders
from restaurant_pos.utils import shift as service
from restaurant_pos.utils.sale_doc import SALE, SALE_ITEM

#: Somebody other than whoever opened the drawer. Written onto the bill after it
#: is paid — the one field the drawer's count reads to decide whose sale it was.
SECOND_CASHIER = "rpos-second-cashier@example.com"


#: A second dish, priced under the first, so *ranked by money* can be told from
#: *ranked any other way*. The suite ships one item (`setup/test_fixtures`), and
#: one item cannot show an order.
SECOND_DISH = "RPOS-TEST-SOUP"
SECOND_DISH_RATE = 7


def _a_second_dish() -> str:
	"""Create it once, and price it on the list the suite sells from."""
	from restaurant_pos.tests.test_order import TEST_PRICE_LIST

	if not frappe.db.exists("Item", SECOND_DISH):
		frappe.get_doc(
			{
				"doctype": "Item",
				"item_code": SECOND_DISH,
				"item_name": "RPOS Test Soup",
				"pos_display_name_ar": "شوربة الاختبار",
				"item_group": frappe.db.get_value("Item Group", {"is_group": 0}, "name"),
				"stock_uom": "Nos",
				"is_stock_item": 0,
				"is_sales_item": 1,
				"include_item_in_manufacturing": 0,
			}
		).insert(ignore_permissions=True)

	priced = frappe.db.get_value(
		"Item Price", {"item_code": SECOND_DISH, "price_list": TEST_PRICE_LIST}, "name"
	)
	if priced:
		frappe.db.set_value("Item Price", priced, "price_list_rate", SECOND_DISH_RATE)
	else:
		frappe.get_doc(
			{
				"doctype": "Item Price",
				"item_code": SECOND_DISH,
				"price_list": TEST_PRICE_LIST,
				"selling": 1,
				"price_list_rate": SECOND_DISH_RATE,
			}
		).insert(ignore_permissions=True)

	return SECOND_DISH


class ShiftTestBase(OrderTestBase):
	def setUp(self):
		self.settlement = frappe.db.get_value("Branch", BRANCH, "settlement_required")
		self.shift_type = frappe.db.get_value("Branch", BRANCH, "shift_type")
		self.finish_orders = frappe.db.get_value("Branch", BRANCH, "close_open_orders_with_day")
		self.warn_at = frappe.db.get_value("Branch", BRANCH, "carried_orders_warning_at")

		# **Set, not merely remembered.** These tests assert what a branch does at
		# closing time, and reading the answer off the site made the assertion
		# depend on what an earlier run happened to leave committed there — which
		# it did: the test site held `0`, so four tests about a day that *refuses*
		# to close ran against a branch that allows it, and the whole suite went
		# red while the module alone passed. A test that owns its rule sets it
		# (`D-155` — the same lesson, one field over).
		frappe.db.set_value(
			"Branch", BRANCH, {"close_open_orders_with_day": 1, "carried_orders_warning_at": 100}
		)
		self._clear()

	def tearDown(self):
		frappe.db.set_value(
			"Branch",
			BRANCH,
			{
				"settlement_required": self.settlement,
				"shift_type": self.shift_type or "single",
				# Restored, or a test that turned it off leaves every later one
				# closing days over open bills without meaning to.
				"close_open_orders_with_day": self.finish_orders,
				"carried_orders_warning_at": self.warn_at,
			},
		)
		self._clear()
		# The suite's other modules expect the terminal to be selling.
		from restaurant_pos.tests.test_order import _ensure_shift

		_ensure_shift(self.profile)

	def _clear(self) -> None:
		"""Leave no open day or drawer behind for the next test to trip over."""
		for name in frappe.get_all(
			"POS Opening Entry", filters={"pos_profile": self.profile, "status": "Open"}, pluck="name"
		):
			frappe.db.set_value("POS Opening Entry", name, "status", "Closed")

		for name in frappe.get_all(
			"Restaurant Shift", filters={"branch": BRANCH, "status": "open"}, pluck="name"
		):
			frappe.db.set_value("Restaurant Shift", name, "status", "closed")

	def _sold_by(self, cashier: str):
		"""A real sale, paid in cash, filed under ``cashier`` — the name the counts read."""
		_ensure_fiscal_year()
		order = self._order()
		orders.add_item(order, item=ITEM, qty=1)
		order.reload()
		payment.process_payment(order, payments=[{"method": CASH, "amount": order.total_amount}])
		frappe.db.set_value("Restaurant Order", order.name, "cashier", cashier, update_modified=False)
		return frappe.get_doc("Restaurant Order", order.name)

	def _open_bill(self):
		"""A bill with a dish on it: a blank one holds no day (`D-498`)."""
		order = self._order()
		orders.add_item(order, item=ITEM, qty=1)
		return order

	def _opened(self, shift_type: str) -> str:
		frappe.db.set_value("Branch", BRANCH, "shift_type", shift_type)
		return service.open_till(pos_profile=self.profile, opening_floats={"Cash": 100})["entry"]

	def _refund_one(self, order) -> dict:
		row = frappe.db.get_value(SALE_ITEM, {"parent": order.sales_invoice}, "name")
		return returns.create_return(order, items=[{"row": row, "qty": 1}], reason_code="goods_returned")


class TestReadingTheReportDoesNotPopTheDrawer(ShiftTestBase):
	"""D-237 — the X report is read on screen, and the cash stays locked up.

	The drawer opens for a count (`D-093`), which is somebody standing at the
	till with the notes in their hand. A cashier glancing at the figures
	mid-shift, or a manager reading them over their shoulder, must not throw the
	cash drawer open in front of a queue.
	"""

	def _opened(self) -> list:
		from unittest.mock import patch

		from restaurant_pos.api import shift as endpoint

		opened: list = []
		with patch("restaurant_pos.utils.printing.open_drawer", side_effect=lambda *a, **k: opened.append(a)):
			entry = service.open_till(pos_profile=self.profile)["entry"]
			opened.clear()
			endpoint.get_till_summary(entry)
			read_only = list(opened)

			endpoint.get_till_summary(entry, for_counting=1)
			counting = list(opened)

		return [read_only, counting]

	def test_reading_leaves_it_shut_and_counting_opens_it(self):
		read_only, counting = self._opened()

		self.assertEqual(read_only, [], "reading the figures must not open the drawer")
		self.assertEqual(len(counting), 1, "the closing screen still opens it to be counted")


class TestTheFinancialReport(ShiftTestBase):
	"""`D-219` — what the X and Z reports print, taken from the pro tills and Vitec's.

	Each figure here is one the user's own Vitec report shows, or one Toast,
	Foodics and Lightspeed put on theirs and Vitec's lacks.
	"""

	def test_a_method_says_what_it_took_and_what_it_gave_back(self):
		"""The net alone cannot tell a quiet shift from a busy one with a refund in it."""
		entry = self._opened("multi")
		order = self._sold_by(frappe.session.user)
		refund = self._refund_one(order)

		cash = next(row for row in service.summarise_till(entry)["by_method"] if row["method"] == CASH)

		self.assertAlmostEqual(cash["taken"], flt(order.total_amount), places=2)
		self.assertAlmostEqual(cash["refunded"], refund["refund_amount"], places=2)
		self.assertAlmostEqual(cash["sales"], cash["taken"] - cash["refunded"], places=2)

	def test_the_methods_and_the_tax_both_end_at_the_net_sales(self):
		"""`D-497` — three cash figures and no total read as a wrong report."""
		entry = self._opened("multi")
		first = self._sold_by(frappe.session.user)
		self._sold_by(frappe.session.user)
		self._refund_one(first)

		report = service.summarise_till(entry)
		cash = next(row for row in report["by_method"] if row["method"] == CASH)

		self.assertEqual(cash["bills"], 2, "a return is no bill")
		self.assertAlmostEqual(report["methods_total"], report["net_sales"], places=2)
		self.assertAlmostEqual(sum(row["gross"] for row in report["taxes"]), report["net_sales"], places=2)
		for row in report["taxes"]:
			self.assertAlmostEqual(row["net"] + row["tax"] + row["rounding"], row["gross"], places=2)

	def test_the_tax_table_adds_up_to_what_was_charged(self):
		entry = self._opened("multi")
		order = self._sold_by(frappe.session.user)

		taxes = service.summarise_till(entry)["taxes"]

		self.assertTrue(taxes)
		gross = sum(row["gross"] for row in taxes)
		self.assertAlmostEqual(gross, reporting.billed(frappe.get_doc(SALE, order.sales_invoice)), places=2)

	def test_a_voided_line_is_counted_by_what_it_was_worth(self):
		entry = self._opened("multi")
		order = self._sold_by(frappe.session.user)
		before = service.summarise_till(entry)
		line = order.items[0]
		frappe.db.set_value("Restaurant Order Item", line.name, "status", "void", update_modified=False)

		after = service.summarise_till(entry)

		self.assertEqual(after["voids"] - before["voids"], 1)
		self.assertAlmostEqual(after["void_amount"] - before["void_amount"], flt(line.amount), places=2)

	def test_a_clock_that_stepped_back_does_not_leave_the_bill_out_of_its_drawer(self):
		"""`D-297` — the gate lost runs to this: paid in the second after the drawer opened."""
		entry = self._opened("multi")
		opened = frappe.db.get_value("POS Opening Entry", entry, "period_start_date")
		order = self._order()
		orders.add_item(order, item=ITEM, qty=1)
		order.reload()

		with patch("restaurant_pos.utils.payment.now_datetime", return_value=add_to_date(opened, seconds=-2)):
			payment.process_payment(order, payments=[{"method": CASH, "amount": order.total_amount}])

		self.assertEqual(frappe.db.get_value("Restaurant Order", order.name, "closed_at"), opened)
		self.assertIn(order.name, [row["name"] for row in service._ended_in([opened, now_datetime()])])

	def test_an_open_bill_is_counted_by_its_amount_in_the_day(self):
		outcome = service.open_till(pos_profile=self.profile)
		before = service.summarise(outcome["shift"])["open_amount"]
		order = self._order()
		orders.add_item(order, item=ITEM, qty=1)
		order.reload()

		after = service.summarise(outcome["shift"])["open_amount"]

		self.assertAlmostEqual(after - before, flt(order.total_amount), places=2)

	def test_the_day_lists_each_drawer_it_counted_and_the_difference(self):
		# **No write to the branch here.** Closing a drawer commits, so a setting
		# written before it outlived the test: this test's first version left the
		# test site's branch personal and counting, and the payment and refund
		# suites run next found no drawer to sell into. The count is asked for
		# through the profile the close reads instead.
		entry = service.open_till(pos_profile=self.profile, opening_floats={CASH: 100})["entry"]
		self._sold_by(frappe.session.user)
		expected = service.summarise_till(entry)["till_expected"]
		read_profile = service._profile

		def counting(pos_profile):
			profile = read_profile(pos_profile)
			profile.settlement_required = 1
			return profile

		with patch.object(service, "_profile", side_effect=counting):
			service.close_till(opening_entry=entry, counted={CASH: expected + 5}, variance_reason="RPOS test")
		day = frappe.db.get_value("POS Opening Entry", entry, "rpos_restaurant_shift")

		till = next(row for row in service.summarise(day)["tills"] if row["user"] == frappe.session.user)
		self.assertAlmostEqual(till["difference"], 5, places=2)
		self.assertAlmostEqual(till["counted"] - till["expected"], 5, places=2)


class TestTheZReportPrintsItself(ShiftTestBase):
	"""`D-219` — Z comes out of the printer when a drawer or a day is closed.

	The user's customers print the report at the close; a close that left it to
	somebody remembering a button is a close with no paper most nights.
	"""

	def _closed_with_a_count(self, entry: str, counted: float) -> None:
		read_profile = service._profile

		def counting(pos_profile):
			profile = read_profile(pos_profile)
			profile.settlement_required = 1
			return profile

		with patch.object(service, "_profile", side_effect=counting):
			service.close_till(opening_entry=entry, counted={CASH: counted}, variance_reason="RPOS test")

	def test_closing_a_drawer_queues_its_z(self):
		entry = service.open_till(pos_profile=self.profile)["entry"]

		# A terminal with a printer; one without queues no Z (`D-364`).
		with (
			patch.object(service.printing, "_cashier_printer", return_value="PRT-TEST"),
			patch.object(service.printing, "enqueue_print") as queued,
		):
			service.close_till(opening_entry=entry)

		queued.assert_called_once_with("print_shift_report", pos_profile=self.profile, opening_entry=entry)

	def test_closing_the_day_queues_the_day_s_z_and_not_each_drawer_s(self):
		"""The drawers the close sweeps up were counted by nobody — the day's page says so."""
		outcome = service.open_till(pos_profile=self.profile)

		# A terminal with a printer; one without queues no Z (`D-364`).
		with (
			patch.object(service.printing, "_cashier_printer", return_value="PRT-TEST"),
			patch.object(service.printing, "enqueue_print") as queued,
		):
			service.close_day(shift_name=outcome["shift"], pos_profile=self.profile)

		queued.assert_called_once_with("print_shift_report", pos_profile=self.profile, shift=outcome["shift"])

	def test_the_paper_carries_the_z_number_and_both_kinds_of_cancellation(self):
		"""Rendered, not asserted about (`D-253`).

		A key the template names and the report does not carry is not a blank on
		the page — `format` raises on it, and the one thing the Z must never do is
		fail to come out after the money has been counted. So the page is built.
		"""
		from restaurant_pos.utils import printing

		outcome = service.open_till(pos_profile=self.profile)
		order = self._order()
		orders.add_item(order, item=ITEM, qty=1)
		order.reload()
		orders.add_item(order, item=ITEM, qty=1)
		orders.remove_item(order, item_idx=order.items[0].idx)
		service.close_day(shift_name=outcome["shift"], force=True)

		context = printing.shift_report_context(pos_profile=self.profile, shift=outcome["shift"])
		template = frappe.db.get_value(
			"POS Print Template", {"template_type": "shift_report", "is_default": 1}, "name"
		)
		html = printing.render_html(template, context)

		self.assertIn("إلغاء قبل المطبخ", html)
		self.assertIn(str(context["report"]["z_number"]), html)
		self.assertEqual(context["kind"], "Z")

	def test_a_closed_drawer_s_report_carries_its_count(self):
		entry = service.open_till(pos_profile=self.profile, opening_floats={CASH: 100})["entry"]
		expected = service.summarise_till(entry)["till_expected"]

		self._closed_with_a_count(entry, expected + 5)

		(till,) = service.summarise_till(entry)["tills"]
		self.assertAlmostEqual(till["difference"], 5, places=2)


class TestOpening(ShiftTestBase):
	def test_a_terminal_with_nothing_open_says_so(self):
		frappe.db.set_value("POS Profile", self.profile, "restaurant_shift", None)

		state = service.shift_state(self.profile)

		self.assertFalse(state["day"]["open"])
		self.assertFalse(state["till"]["open"])

	def test_taking_the_drawer_opens_the_day_too(self):
		"""One button in the morning, not two (FR-8.1)."""
		outcome = service.open_till(pos_profile=self.profile)

		state = service.shift_state(self.profile)
		self.assertTrue(state["day"]["open"])
		self.assertTrue(state["till"]["open"])
		self.assertEqual(state["day"]["shift"], outcome["shift"])

	def test_the_terminal_is_pointed_at_the_day(self):
		"""BR-044 — the terminal cannot sell until this is true."""
		outcome = service.open_till(pos_profile=self.profile)

		self.assertEqual(
			frappe.db.get_value("POS Profile", self.profile, "restaurant_shift"), outcome["shift"]
		)

	def test_the_till_records_which_day_it_belongs_to(self):
		"""D-047 — ERPNext has no business day, so we give its entry one."""
		outcome = service.open_till(pos_profile=self.profile)

		self.assertEqual(
			frappe.db.get_value("POS Opening Entry", outcome["entry"], "rpos_restaurant_shift"),
			outcome["shift"],
		)

	def test_a_second_day_is_never_opened(self):
		"""Two days would split one day of takings across two reports."""
		first = service.open_day(pos_profile=self.profile)

		again = service.open_day(pos_profile=self.profile)

		self.assertTrue(again["joined"])
		self.assertEqual(again["shift"], first["shift"])

	def test_a_single_drawer_branch_shares_it(self):
		"""BR-041 — one drawer, and the next cashier finds it rather than a lock."""
		frappe.db.set_value("Branch", BRANCH, "shift_type", "single")
		first = service.open_till(pos_profile=self.profile)

		again = service.open_till(pos_profile=self.profile)

		self.assertTrue(again["joined"])
		self.assertEqual(again["entry"], first["entry"])

	def test_a_credit_float_is_refused_quietly(self):
		"""A float on a platform method would inflate a drawer that holds nothing."""
		self.assertEqual(service._clean_floats({"Cash": 200, "Jahez": 500}), {"Cash": 200.0})

	def test_an_unknown_method_is_refused_loudly(self):
		with self.assertRaises(frappe.ValidationError):
			service._clean_floats({"Nonesuch": 100})


class TestASharedDrawerCountsEveryone(ShiftTestBase):
	"""`BR-041`, `D-218` — in a `single` branch the drawer is the terminal's, not a person's.

	The next cashier joins the one already open — which is how Vitec works and
	how the user's customers cover a cashier gone to the store for ten minutes.
	The count read only the sales **under the opener's name**, so everything the
	one covering took was in the drawer and missing from what it was expected to
	hold: a shortage nobody could explain, on the branch set up to share.
	"""

	def test_a_sale_by_whoever_joined_counts_in_the_shared_drawer(self):
		entry = self._opened("single")
		before = service.summarise_till(entry)["till_expected"]

		order = self._sold_by(SECOND_CASHIER)

		self.assertAlmostEqual(
			service.summarise_till(entry)["till_expected"] - before, flt(order.total_amount), places=2
		)

	def test_and_so_does_a_refund_they_paid_out_of_it(self):
		entry = self._opened("single")
		order = self._sold_by(SECOND_CASHIER)
		row = frappe.db.get_value(SALE_ITEM, {"parent": order.sales_invoice}, "name")
		before = service.summarise_till(entry)

		refund = returns.create_return(order, items=[{"row": row, "qty": 1}], reason_code="goods_returned")
		frappe.db.set_value(SALE, refund["credit_note"], "owner", SECOND_CASHIER, update_modified=False)
		after = service.summarise_till(entry)

		self.assertAlmostEqual(after["returns"] - before["returns"], refund["refund_amount"], places=2)

	def test_two_sold_and_one_given_back_is_two_bills_and_one_return(self):
		"""`D-493` — it read «two bills» with the return nowhere, and the net left to be worked out."""
		entry = self._opened("multi")
		self._sold_by(frappe.session.user)
		order = self._sold_by(frappe.session.user)
		before = service.summarise_till(entry)
		row = frappe.db.get_value(SALE_ITEM, {"parent": order.sales_invoice}, ["name", "qty"], as_dict=True)

		refund = returns.create_return(
			order, items=[{"row": row.name, "qty": row.qty}], reason_code="goods_returned"
		)["refund_amount"]
		after = service.summarise_till(entry)

		self.assertEqual(after["orders"]["closed"], before["orders"]["closed"])
		self.assertEqual(after["returns_count"] - before["returns_count"], 1)
		self.assertAlmostEqual(after["sales"], before["sales"], places=2)
		self.assertAlmostEqual(after["net_sales"], before["net_sales"] - refund, places=2)
		self.assertAlmostEqual(after["net_sales"], after["sales"] - after["returns"], places=2)

		sold, left = before["top_items"][0], after["top_items"][0]
		self.assertEqual(sold["item"], left["item"])
		self.assertAlmostEqual(left["qty"], sold["qty"] - row.qty)
		self.assertAlmostEqual(left["amount"], sold["amount"] - flt(order.items[0].amount), places=2)

	def test_the_report_says_what_each_of_them_took(self):
		"""FR-8.3 — counted once for everybody, and still traced to a name, as Vitec's report does."""
		entry = self._opened("single")
		order = self._sold_by(SECOND_CASHIER)

		row = next(
			row for row in service.summarise_till(entry)["by_cashier"] if row["user"] == SECOND_CASHIER
		)

		self.assertEqual(row["count"], 1)
		self.assertAlmostEqual(row["sales"], flt(order.total_amount), places=2)

	def test_a_second_drawer_is_refused_and_the_first_is_named(self):
		"""`D-218`, `D-483` — the user's own stood open at another terminal. On a shared
		drawer it was ERPNext that refused, without a word of where."""
		elsewhere = frappe._dict(
			name="POS-OPE-ELSEWHERE", pos_profile="RPOS Far Terminal", period_start_date=now_datetime()
		)

		branch_of = service.terminal_branch.branch_of
		for shift_type in ("multi", "single"):
			frappe.db.set_value("Branch", BRANCH, "shift_type", shift_type)
			with (
				self.subTest(shift_type=shift_type),
				patch.object(service, "_drawers_of", return_value=[elsewhere]),
				patch.object(
					service.terminal_branch,
					"branch_of",
					lambda name: "Far Branch" if name == elsewhere.pos_profile else branch_of(name),
				),
				self.assertRaisesRegex(frappe.ValidationError, "RPOS Far Terminal in Far Branch"),
			):
				service.open_till(pos_profile=self.profile)

	def test_a_personal_drawer_still_counts_only_its_own_cashier(self):
		"""`multi` — each cashier's drawer is theirs, and somebody else's sale is not in it."""
		entry = self._opened("multi")
		before = service.summarise_till(entry)["till_expected"]

		self._sold_by(SECOND_CASHIER)

		self.assertAlmostEqual(service.summarise_till(entry)["till_expected"], before, places=2)


class TestTheDrawer(ShiftTestBase):
	def test_the_opening_float_is_expected_in_it(self):
		outcome = service.open_till(pos_profile=self.profile, opening_floats={"Cash": 200})

		report = service.summarise_till(outcome["entry"])

		cash = next(row for row in report["by_method"] if row["method"] == "Cash")
		self.assertEqual(cash["opening"], 200.0)
		self.assertEqual(cash["expected"], 200.0)
		self.assertEqual(report["till_expected"], 200.0)

	def test_closing_it_writes_an_erpnext_closing_entry(self):
		"""D-047 — the count belongs in ERPNext own POS reconciliation."""
		outcome = service.open_till(pos_profile=self.profile, opening_floats={"Cash": 200})

		closed = service.close_till(opening_entry=outcome["entry"])

		self.assertTrue(closed["closing_entry"])
		self.assertEqual(frappe.db.get_value("POS Closing Entry", closed["closing_entry"], "docstatus"), 1)
		self.assertEqual(frappe.db.get_value("POS Opening Entry", outcome["entry"], "status"), "Closed")

	def test_a_closed_drawer_cannot_be_closed_again(self):
		outcome = service.open_till(pos_profile=self.profile)
		service.close_till(opening_entry=outcome["entry"])

		with self.assertRaises(frappe.ValidationError):
			service.close_till(opening_entry=outcome["entry"])

	def test_closing_the_drawer_leaves_the_day_open(self):
		"""The whole point of two levels: the next cashier keeps selling."""
		outcome = service.open_till(pos_profile=self.profile)

		service.close_till(opening_entry=outcome["entry"])

		state = service.shift_state(self.profile)
		self.assertTrue(state["day"]["open"])
		self.assertFalse(state["till"]["open"])

	def test_a_difference_demands_a_reason(self):
		frappe.db.set_value("Branch", BRANCH, "settlement_required", 1)
		outcome = service.open_till(pos_profile=self.profile, opening_floats={"Cash": 200})

		with self.assertRaises(frappe.ValidationError):
			service.close_till(opening_entry=outcome["entry"], counted={"Cash": 190})

	def test_the_difference_is_recorded(self):
		frappe.db.set_value("Branch", BRANCH, "settlement_required", 1)
		outcome = service.open_till(pos_profile=self.profile, opening_floats={"Cash": 200})

		closed = service.close_till(
			opening_entry=outcome["entry"], counted={"Cash": 190}, variance_reason="نقص في الصرافة"
		)

		self.assertEqual(closed["settlement"]["variance"], -10.0)
		row = frappe.get_all(
			"POS Closing Entry Detail",
			filters={"parent": closed["closing_entry"], "mode_of_payment": "Cash"},
			fields=["expected_amount", "closing_amount", "difference"],
		)[0]
		self.assertEqual(row.expected_amount, 200.0)
		self.assertEqual(row.closing_amount, 190.0)
		self.assertEqual(row.difference, -10.0)
		self.assertEqual(
			frappe.db.get_value("POS Closing Entry", closed["closing_entry"], "rpos_variance_reason"),
			"نقص في الصرافة",
		)

	def test_without_settlement_there_is_nothing_to_explain(self):
		"""BR-042 — a shop that does not count has no difference to account for."""
		frappe.db.set_value("Branch", BRANCH, "settlement_required", 0)
		outcome = service.open_till(pos_profile=self.profile, opening_floats={"Cash": 200})

		closed = service.close_till(opening_entry=outcome["entry"])

		self.assertFalse(closed["settlement"]["settlement_required"])
		self.assertEqual(closed["settlement"]["variance"], 0.0)


class TestTheZNumber(ShiftTestBase):
	"""An unbroken run of closes, per branch (`D-253`).

	A Z number's whole job is that the days form a run with no holes in it: a
	missing number is a close somebody may have removed, and a repeated one is two
	days that cannot be told apart. So what is asserted is the run — not that any
	one day got any one number, which depends on what the site closed before.
	"""

	def test_each_close_takes_the_next_number(self):
		first = service.open_till(pos_profile=self.profile)
		service.close_day(shift_name=first["shift"])
		second = service.open_till(pos_profile=self.profile)
		service.close_day(shift_name=second["shift"])

		numbers = [
			frappe.db.get_value("Restaurant Shift", day["shift"], "z_number") for day in (first, second)
		]

		self.assertEqual(numbers[1], numbers[0] + 1)

	def test_a_day_still_open_has_none(self):
		"""Which is what an X report is: figures taken before a number exists."""
		outcome = service.open_till(pos_profile=self.profile)

		self.assertFalse(service.summarise(outcome["shift"])["z_number"])

	def test_the_closed_day_keeps_its_refunds(self):
		"""`05` — ``total_returns`` is "calculated at close", beside the sales and voids."""
		outcome = service.open_till(pos_profile=self.profile)
		order = self._sold_by(frappe.session.user)
		refund = self._refund_one(order)
		service.close_day(shift_name=outcome["shift"])

		self.assertEqual(
			frappe.db.get_value("Restaurant Shift", outcome["shift"], "total_returns"),
			abs(refund["refund_amount"]),
		)

	def test_the_closed_day_carries_it_onto_the_report(self):
		outcome = service.open_till(pos_profile=self.profile)
		service.close_day(shift_name=outcome["shift"])

		report = service.summarise(outcome["shift"])

		self.assertEqual(
			report["z_number"],
			frappe.db.get_value("Restaurant Shift", outcome["shift"], "z_number"),
		)
		self.assertGreater(report["z_number"], 0)


class TestTheDishesThatSoldBest(ShiftTestBase):
	"""`FR-8.3`, `D-254` — the last figure that requirement asked for.

	Ranked by money, like the weekly product mix: two reports that answer *what
	sold best* and put them in different orders are two reports somebody has to
	reconcile.
	"""

	def test_the_dish_that_took_more_is_first(self):
		"""**Two dishes, deliberately.**

		The first version of this test sold one dish and asserted the list was in
		descending order — which one row satisfies whichever way it is sorted. A
		mutation that reversed the ranking passed it, and the test was worth
		nothing until a second dish was on the bill.
		"""
		entry = self._opened("multi")
		cheap = _a_second_dish()
		order = self._order()
		orders.add_item(order, item=ITEM, qty=4)
		orders.add_item(order, item=cheap, qty=1)
		order.reload()
		payment.process_payment(order, payments=[{"method": CASH, "amount": order.total_amount}])

		top = service.summarise_till(entry)["top_items"]

		self.assertEqual([row["item"] for row in top][:2], [ITEM, cheap])
		self.assertLessEqual(len(top), service.TOP_ITEMS)

	def test_a_withdrawn_plate_is_not_a_sale(self):
		entry = self._opened("multi")
		order = self._sold_by(frappe.session.user)
		before = sum(row["amount"] for row in service.summarise_till(entry)["top_items"])

		line = order.items[0]
		frappe.db.set_value("Restaurant Order Item", line.name, "status", "void", update_modified=False)

		after = sum(row["amount"] for row in service.summarise_till(entry)["top_items"])
		self.assertLess(after, before, "a void is counted on its own line, not among the sales")

	def test_the_same_dish_on_two_bills_is_one_line(self):
		entry = self._opened("multi")
		self._sold_by(frappe.session.user)
		first = service.summarise_till(entry)["top_items"]
		self._sold_by(frappe.session.user)

		second = service.summarise_till(entry)["top_items"]

		self.assertEqual(len(second), len(first), "a second bill of the same dish adds no row")
		self.assertGreater(second[0]["qty"], first[0]["qty"])


class TestLinesTakenOffBeforeTheKitchenSawThem(ShiftTestBase):
	"""`D-253` — a pattern worth printing, not a loss worth subtracting.

	Removing a line before the ticket prints asks for no reason and no permission
	on purpose (`utils/order.remove_item`); nothing was cooked and no money moved.
	It is still on the report, because a cashier who builds and wipes bills all
	day is something a manager has to be able to see.
	"""

	def test_it_is_counted_by_what_the_line_was_worth(self):
		outcome = service.open_till(pos_profile=self.profile)
		before = service.summarise(outcome["shift"])
		order = self._order()
		orders.add_item(order, item=ITEM, qty=2)
		order.reload()
		amount = flt(order.items[0].amount)

		orders.add_item(order, item=ITEM, qty=1)
		orders.remove_item(order, item_idx=order.items[0].idx)

		after = service.summarise(outcome["shift"])
		self.assertEqual(after["removals"] - before["removals"], 1)
		self.assertAlmostEqual(after["removal_amount"] - before["removal_amount"], amount, places=2)

	def test_it_is_never_added_to_the_voids(self):
		"""Summed together they would report a loss that never happened."""
		outcome = service.open_till(pos_profile=self.profile)
		before = service.summarise(outcome["shift"])
		order = self._order()
		orders.add_item(order, item=ITEM, qty=1)
		order.reload()

		orders.add_item(order, item=ITEM, qty=1)
		orders.remove_item(order, item_idx=order.items[0].idx)

		after = service.summarise(outcome["shift"])
		self.assertEqual(after["voids"], before["voids"])
		self.assertAlmostEqual(after["void_amount"], before["void_amount"], places=2)


class TestEndOfDay(ShiftTestBase):
	def test_an_open_order_blocks_it(self):
		outcome = service.open_till(pos_profile=self.profile)
		self._open_bill()

		with self.assertRaises(frappe.ValidationError):
			service.close_day(shift_name=outcome["shift"])

	def test_a_blank_bill_does_not_and_is_cancelled_with_its_number(self):
		"""`D-498` — the user's own day stood behind order 6, which nothing was ever put on."""
		day = service.open_till(pos_profile=self.profile)["shift"]
		blank = self._order()
		named = self._order(call_name="RPOS Guest")

		report = service.summarise(day)
		self.assertEqual([row["name"] for row in report["open_orders"]], [named.name])
		self.assertEqual(report["orders"]["still_open"], 1)

		orders.cancel_order(named, reason="RPOS test")
		service.close_day(shift_name=day)

		blank.reload()
		self.assertEqual((blank.status, blank.cancel_reason), ("cancelled", "Nothing was ordered"))
		self.assertTrue(blank.daily_number)

	def test_a_branch_may_let_bills_run_past_midnight(self):
		"""D-105 — the restaurant decides what an open bill means at closing.

		A tab that runs late, or a numbered bill emptied and reused for the next
		customer, is an ordinary evening in some restaurants. In others a bill
		still open at the end of the night is an incident. The setting is the
		difference, and neither answer is wrong.
		"""
		frappe.db.set_value("Branch", BRANCH, "close_open_orders_with_day", 0)
		outcome = service.open_till(pos_profile=self.profile)
		order = self._open_bill()

		service.close_day(shift_name=outcome["shift"])

		self.assertEqual(frappe.db.get_value("Restaurant Shift", outcome["shift"], "status"), "closed")
		self.assertNotIn(
			frappe.db.get_value("Restaurant Order", order.name, "status"),
			("closed", "cancelled"),
			"the bill carries over rather than being settled by the day ending",
		)

	def test_a_carried_over_bill_still_takes_items_tomorrow(self):
		"""The rule this replaced refused, and refusing was wrong (`D-105`).

		`assert_mutable` still asks for an open till, which is what closed the
		original hole — paying a held draft with no shift open. What it does not
		ask any more is which day the bill was opened on.
		"""
		from restaurant_pos.tests.test_order import ITEM
		from restaurant_pos.utils import order as orders

		frappe.db.set_value("Branch", BRANCH, "close_open_orders_with_day", 0)
		yesterday = service.open_till(pos_profile=self.profile)
		order = self._open_bill()
		service.close_day(shift_name=yesterday["shift"])

		# A new day, a new drawer — the cashier is at work and the bill is on the
		# floor in front of them.
		service.open_till(pos_profile=self.profile)
		order.reload()

		orders.add_item(order, item=ITEM, qty=1)

		self.assertTrue(order.items)

	def test_a_manager_may_close_over_it(self):
		outcome = service.open_till(pos_profile=self.profile)
		self._open_bill()

		service.close_day(shift_name=outcome["shift"], force=True)

		self.assertEqual(frappe.db.get_value("Restaurant Shift", outcome["shift"], "status"), "closed")

	def test_the_report_says_which_rule_this_branch_keeps(self):
		"""So the screen can name the reason instead of drawing a dead button.

		`D-074` — a control that refuses and explains nothing is the report a
		cashier cannot act on, and the till has three different things to say
		about an open bill here depending on the branch and the reader.
		"""
		outcome = service.open_till(pos_profile=self.profile)

		self.assertTrue(service.summarise(outcome["shift"])["must_finish_orders"])

		frappe.db.set_value("Branch", BRANCH, "close_open_orders_with_day", 0)
		self.assertFalse(service.summarise(outcome["shift"])["must_finish_orders"])

	def test_it_sweeps_up_a_drawer_left_open(self):
		"""The cashier who went home is not coming back to count it."""
		outcome = service.open_till(pos_profile=self.profile, opening_floats={"Cash": 200})

		closed = service.close_day(shift_name=outcome["shift"], force=True)

		self.assertEqual(len(closed["closed_tills"]), 1)
		self.assertEqual(frappe.db.get_value("POS Opening Entry", outcome["entry"], "status"), "Closed")

	def test_it_stops_the_terminal_selling(self):
		"""BR-044 — a till pointed at a closed day must refuse the next order."""
		outcome = service.open_till(pos_profile=self.profile)

		service.close_day(shift_name=outcome["shift"], force=True)

		self.assertIsNone(frappe.db.get_value("POS Profile", self.profile, "restaurant_shift"))

	def test_the_form_can_neither_close_a_day_nor_open_it_again(self):
		"""`D-488` — closed on the form, it had no Z, no totals and nothing posted."""
		shift = service.open_day(pos_profile=self.profile)["shift"]

		day = frappe.get_doc("Restaurant Shift", shift)
		day.status = "closed"
		with self.assertRaises(frappe.ValidationError):
			day.save()

		day.reload()
		day.notes = "Quiet evening"
		day.save()

		service.close_day(shift_name=shift)
		day.reload()
		self.assertTrue(day.z_number)
		day.status = "open"
		with self.assertRaises(frappe.ValidationError):
			day.save()

	def test_a_closed_day_cannot_be_closed_again(self):
		outcome = service.open_till(pos_profile=self.profile)
		service.close_day(shift_name=outcome["shift"], force=True)

		with self.assertRaises(frappe.ValidationError):
			service.close_day(shift_name=outcome["shift"], force=True)


class TestOneBranchCannotReadAnother(ShiftTestBase):
	"""`summarise_till` checked no branch while `summarise` beside it did.

	Found by `test_api_surface`, which walks every whitelisted endpoint looking
	for a guard. A cashier restricted to one branch could name another branch's
	opening entry and read its takings — and `get_till_summary` opens the cash
	drawer as it answers (`D-093`), so it popped that branch's drawer too.
	"""

	CASHIER = "rpos_other_branch@example.com"
	#: A real Branch, because `User Permission` validates the link — restricting
	#: someone to a branch that does not exist is refused before the test starts.
	OTHER = "_RPOS Other Branch"

	def setUp(self):
		super().setUp()
		if not frappe.db.exists("Branch", self.OTHER):
			# Company, warehouse and cost centre are mandatory on a Branch here
			# (`setup/install.py`), so it is copied from the real one rather
			# than invented — the test is about the branch check, not about
			# what a second branch would be configured with.
			like = frappe.db.get_value(
				"Branch", BRANCH, ["company", "default_warehouse", "default_cost_center"], as_dict=True
			)
			frappe.get_doc({"doctype": "Branch", "branch": self.OTHER, **like}).insert(
				ignore_permissions=True
			)
		if not frappe.db.exists("User", self.CASHIER):
			frappe.get_doc(
				{
					"doctype": "User",
					"email": self.CASHIER,
					"first_name": "RPOS Other Branch",
					"send_welcome_email": 0,
					"roles": [{"role": "POS Cashier"}],
				}
			).insert(ignore_permissions=True)

	def tearDown(self):
		frappe.set_user("Administrator")
		for name in frappe.get_all(
			"User Permission", filters={"user": self.CASHIER, "allow": "Branch"}, pluck="name"
		):
			frappe.delete_doc("User Permission", name, force=True, ignore_permissions=True)
		super().tearDown()

	def test_a_till_summary_is_refused_across_branches(self):
		entry = service.open_till(pos_profile=self.profile)["entry"]

		# Restricted to a branch that is not the one holding this drawer.
		frappe.get_doc(
			{
				"doctype": "User Permission",
				"user": self.CASHIER,
				"allow": "Branch",
				"for_value": self.OTHER,
			}
		).insert(ignore_permissions=True)

		frappe.set_user(self.CASHIER)
		with self.assertRaises(frappe.PermissionError):
			service.summarise_till(entry)


class TheDayDoesNotCloseOverBillsOnATickBox(ShiftTestBase):
	"""`D-156` — the branch setting was a suggestion, and this is why.

	`D-105` gave the restaurant the rule: with `close_open_orders_with_day` on,
	**the day does not end while a bill is open**. The rule was enforced — and
	then handed away. `close_day` took a `force` flag that nothing guarded, the
	close-day screen drew *"close the day anyway"* beside the count whenever a
	bill was open, and `can_close_shift` ships **on** for a plain cashier. So
	the branch could set the rule and any cashier could tick past it.

	A day closed over bills nobody meant to carry cannot be undone. The way past
	is a right now, and these run **as the users who do or do not hold it** —
	Administrator passes every permission check on the first line
	(`06_git_testing_rules.md`), so asserting as Administrator would prove that
	the flag still exists and nothing more.
	"""

	CASHIER = "rpos_day_cashier@example.com"
	MANAGER = "rpos_day_manager@example.com"

	def setUp(self):
		super().setUp()
		from restaurant_pos.setup.defaults import PERMISSION_SETS, create_default_data

		if not frappe.db.exists("POS Permission Set", "POS Manager"):
			create_default_data()

		# The shipped answer is what is under test, not whatever an earlier test
		# left on the row (`D-013` — defaults are never re-applied after install).
		for role in ("POS Cashier", "POS Manager"):
			frappe.db.set_value(
				"POS Permission Set",
				role,
				"can_close_day_with_open_orders",
				PERMISSION_SETS[role]["can_close_day_with_open_orders"],
			)

		self._user(self.CASHIER, "POS Cashier", "RPOS Day Cashier")
		self._user(self.MANAGER, "POS Manager", "RPOS Day Manager")
		frappe.local.rpos_permission_cache = {}

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.local.rpos_permission_cache = {}
		super().tearDown()

	def _user(self, email: str, role: str, name: str) -> None:
		if not frappe.db.exists("User", email):
			frappe.get_doc(
				{
					"doctype": "User",
					"email": email,
					"first_name": name,
					"send_welcome_email": 0,
					"roles": [{"role": role}],
				}
			).insert(ignore_permissions=True)

	def _as(self, user: str) -> None:
		frappe.set_user(user)
		frappe.local.rpos_permission_cache = {}

	def _a_day_with_a_bill_left_open(self, user: str) -> str:
		"""Opened by this user, so `can_close_others_shift` never enters into it.

		Closing somebody else's day is a different right (`BR-045`), and a test
		that tripped over it would be reporting the wrong refusal.
		"""
		self._as(user)
		outcome = service.open_till(pos_profile=self.profile)
		self._open_bill()
		return outcome["shift"]

	def test_a_cashier_cannot_tick_past_it(self):
		"""The defect, exactly: `can_close_shift` is on for every cashier."""
		day = self._a_day_with_a_bill_left_open(self.CASHIER)

		with self.assertRaises(frappe.PermissionError):
			service.close_day(shift_name=day, force=True)

		self.assertEqual(frappe.db.get_value("Restaurant Shift", day, "status"), "open")

	def test_and_is_still_refused_plainly_without_the_flag(self):
		"""The ordinary answer stays a validation error, not a permission one.

		The cashier has not done anything they may not do — there are bills to
		settle, and the message has to be about the bills.
		"""
		day = self._a_day_with_a_bill_left_open(self.CASHIER)

		with self.assertRaises(frappe.ValidationError):
			service.close_day(shift_name=day)

	def test_a_manager_may(self):
		day = self._a_day_with_a_bill_left_open(self.MANAGER)

		service.close_day(shift_name=day, force=True)

		self.assertEqual(frappe.db.get_value("Restaurant Shift", day, "status"), "closed")

	def test_where_the_branch_allows_it_nobody_needs_the_right(self):
		"""`D-105` — with the setting off there is nothing to be let past.

		The cashier closes the day and the bills carry over, which is the whole
		point of the setting. Asking for a manager here would make the setting
		mean the opposite of what it says.
		"""
		frappe.db.set_value("Branch", BRANCH, "close_open_orders_with_day", 0)
		day = self._a_day_with_a_bill_left_open(self.CASHIER)

		service.close_day(shift_name=day)

		self.assertEqual(frappe.db.get_value("Restaurant Shift", day, "status"), "closed")


class TheCashierHoldingTheDrawerCanHandItBack(ShiftTestBase):
	"""`D-157` — and none of them could.

	`close_till` submits a `POS Closing Entry`, and ERPNext's `on_submit` reaches
	`update_opening_entry`, which loads the `POS Opening Entry` fresh and **saves
	it as whoever is standing there**. No POS role has desk rights on an
	accounting document — that is deliberate (`08_Security.md` §1) — so every
	real cashier died there on a bare `PermissionError`: no message, no number,
	and the drawer still open. And with it every end of day, because closing the
	day sweeps the drawers up first.

	It went unseen for the same reason `D-144` did: **every test in this module
	ran as Administrator**, who passes every permission check on the first line.
	So these run as a cashier, and they are the only ones here that do.
	"""

	CASHIER = "rpos_drawer_cashier@example.com"

	def setUp(self):
		super().setUp()
		from restaurant_pos.tests.test_order import _make_cashier

		_make_cashier()
		if not frappe.db.exists("User", self.CASHIER):
			frappe.get_doc(
				{
					"doctype": "User",
					"email": self.CASHIER,
					"first_name": "RPOS Drawer Cashier",
					"send_welcome_email": 0,
					"roles": [{"role": "POS Cashier"}],
				}
			).insert(ignore_permissions=True)

		frappe.set_user(self.CASHIER)
		frappe.local.rpos_permission_cache = {}

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.local.rpos_permission_cache = {}
		super().tearDown()

	def test_a_cashier_can_close_their_own_drawer(self):
		outcome = service.open_till(pos_profile=self.profile, opening_floats={"Cash": 200})

		closed = service.close_till(opening_entry=outcome["entry"])

		self.assertEqual(frappe.db.get_value("POS Opening Entry", outcome["entry"], "status"), "Closed")
		self.assertEqual(frappe.db.get_value("POS Closing Entry", closed["closing_entry"], "docstatus"), 1)

	def test_the_count_is_filed_under_the_cashier_who_made_it(self):
		"""The rights are borrowed for the submit alone (`D-144`, `D-157`).

		If the whole call ran as Administrator the books would say Administrator
		counted the drawer, which is the one thing a reconciliation must not say.
		"""
		outcome = service.open_till(pos_profile=self.profile, opening_floats={"Cash": 200})

		closed = service.close_till(opening_entry=outcome["entry"])

		self.assertEqual(
			frappe.db.get_value("POS Closing Entry", closed["closing_entry"], "owner"), self.CASHIER
		)
		# And the session is given straight back.
		self.assertEqual(frappe.session.user, self.CASHIER)

	def test_a_cashier_can_end_the_day(self):
		"""The sweep is the part that reaches ERPNext, so it is the part that broke."""
		outcome = service.open_till(pos_profile=self.profile, opening_floats={"Cash": 200})

		service.close_day(shift_name=outcome["shift"])

		self.assertEqual(frappe.db.get_value("Restaurant Shift", outcome["shift"], "status"), "closed")
		self.assertEqual(frappe.db.get_value("POS Opening Entry", outcome["entry"], "status"), "Closed")


class CarryingTooManyIsSaidNotRefused(ShiftTestBase):
	"""`D-158` — the pile gets mentioned; the day still closes.

	`D-105` lets a branch carry bills past midnight, and nothing else ever
	forces one closed — so *"carries over"* becomes *"for ever"*: three bills
	abandoned a night is a thousand in a year. The floor is unbounded by date on
	purpose (`D-146`), so the till reads all of them on every refresh. Measured
	on the test site: 1,155 open bills draw in 0.62s, 3,155 in 4.31s, 5,155 in
	8.35s.

	**A ceiling stood here for an hour and it was the wrong shape.** The user
	rejected it and was right: ending the business day is an accounting act and
	a long list is a technical complaint, so refusing the first for the second
	would strand a manager at two in the morning over something recoverable at
	any time. These hold the shape the answer settled into — **the number is
	said, to the person who can act on it, and nothing is refused.**
	"""

	def _carrying(self, warn_at: int, bills: int) -> str:
		frappe.db.set_value(
			"Branch", BRANCH, {"close_open_orders_with_day": 0, "carried_orders_warning_at": warn_at}
		)
		outcome = service.open_till(pos_profile=self.profile)
		for _ in range(bills):
			self._open_bill()
		return outcome["shift"]

	def test_the_day_closes_however_many_are_carried(self):
		"""The whole point: this never stands between a manager and their day."""
		day = self._carrying(warn_at=2, bills=5)

		service.close_day(shift_name=day)

		self.assertEqual(frappe.db.get_value("Restaurant Shift", day, "status"), "closed")

	def test_over_the_number_the_report_says_so(self):
		day = self._carrying(warn_at=2, bills=5)

		report = service.summarise(day)

		self.assertTrue(report["carrying_too_many"])
		self.assertEqual(report["carry_over_warning_at"], 2)
		# And it is a warning, not the thing that refuses.
		self.assertFalse(report["blocked_by_open_orders"])

	def test_under_it_nothing_is_said(self):
		day = self._carrying(warn_at=5, bills=2)

		self.assertFalse(service.summarise(day)["carrying_too_many"])

	def test_the_number_itself_is_not_over_it(self):
		day = self._carrying(warn_at=3, bills=3)

		self.assertFalse(service.summarise(day)["carrying_too_many"])

	def test_zero_means_never_mention_it(self):
		"""A branch that really does want them to pile up is not nagged."""
		day = self._carrying(warn_at=0, bills=5)

		self.assertFalse(service.summarise(day)["carrying_too_many"])

	def test_a_branch_that_finishes_its_orders_is_never_warned(self):
		"""There is nothing to carry, so there is nothing to say about it — and
		the refusal that *does* apply is `D-105`'s, not this."""
		frappe.db.set_value(
			"Branch", BRANCH, {"close_open_orders_with_day": 1, "carried_orders_warning_at": 1}
		)
		outcome = service.open_till(pos_profile=self.profile)
		self._open_bill()
		self._order()

		report = service.summarise(outcome["shift"])

		self.assertFalse(report["carrying_too_many"])
		self.assertTrue(report["blocked_by_open_orders"])


class ADisabledTerminalStopsTakingMoney(ShiftTestBase):
	"""`D-302` — ERPNext's **Disabled** tick on the POS Profile, which RPOS never read.

	A manager ticked it believing the terminal was stopped, and it kept selling.
	Disabled through `_profile`, not on the site: closing a drawer commits, and
	a tick written to the record would outlive the test.
	"""

	def _disabled(self):
		read_profile = service._profile

		def disabled(pos_profile):
			profile = read_profile(pos_profile)
			profile.disabled = 1
			return profile

		return patch.object(service, "_profile", side_effect=disabled)

	def test_it_opens_no_drawer(self):
		with self._disabled(), self.assertRaisesRegex(frappe.ValidationError, "disabled"):
			service.open_till(pos_profile=self.profile)

	def test_it_takes_no_order_and_says_why(self):
		service.open_till(pos_profile=self.profile)

		with self._disabled():
			self.assertFalse(service.may_sell(self.profile))
			with self.assertRaisesRegex(frappe.ValidationError, "disabled"):
				service.assert_may_sell(self.profile)

	def test_a_drawer_already_open_on_it_can_still_be_closed(self):
		"""Or the notes in it would belong to no count at all."""
		entry = service.open_till(pos_profile=self.profile)["entry"]

		with self._disabled(), patch.object(service.printing, "enqueue_print"):
			service.close_till(opening_entry=entry)

		self.assertEqual(frappe.db.get_value("POS Opening Entry", entry, "status"), "Closed")


class ClosingADrawerCommitsNothingInTheSuite(RPOSTestCase):
	"""ERPNext's closing commits in a `finally`; the suite's hook takes it out.

	Without it every test that closed a drawer committed everything it had made,
	and the test site kept it (`D-398`). A commit releases the savepoint, so the
	rollback to it below would fail instead of undoing the row.
	"""

	def test_the_row_made_before_closing_is_rolled_back(self):
		from erpnext.accounts.doctype.pos_closing_entry import pos_closing_entry

		frappe.db.savepoint("before_closing")
		note = frappe.get_doc({"doctype": "ToDo", "description": "RPOS closing commit probe"}).insert()
		# What `POS Closing Entry.on_submit` calls, with the empty list ours sends.
		pos_closing_entry.consolidate_pos_invoices()
		frappe.db.rollback(save_point="before_closing")

		self.assertFalse(frappe.db.exists("ToDo", note.name))


class TheDrawerOpensOnTheDefaultMethod(RPOSTestCase):
	"""`docs/17` break 4 — the order was written `` `default` desc `` (a reserved
	word, quoted by hand), which Frappe 16 refuses outright. Here a method sits
	*above* the default one, so ordering by position alone would pick it."""

	def test_the_marked_default_wins_over_the_first_row(self):
		from restaurant_pos.setup.test_fixtures import PROFILE
		from restaurant_pos.utils import cash_movement

		cash = frappe.db.get_value(
			"POS Payment Method",
			{"parent": PROFILE, "parenttype": "POS Profile", "default": 1},
			"mode_of_payment",
		)
		other = frappe.get_all("Mode of Payment", filters={"name": ("!=", cash)}, pluck="name", limit=1)
		if not other:
			self.skipTest("no second payment method on this site")
		frappe.get_doc(
			{
				"doctype": "POS Payment Method",
				"parent": PROFILE,
				"parenttype": "POS Profile",
				"parentfield": "payments",
				"idx": 0,
				"mode_of_payment": other[0],
				"default": 0,
			}
		).db_insert()

		self.assertEqual(service._default_method(PROFILE), cash)
		self.assertEqual(cash_movement._cash_method(PROFILE), cash)


class TheReportToldApart(ShiftTestBase):
	"""`D-473` — four figures a tester read wrong, or that were wrong."""

	def _paid_by_card(self):
		_ensure_fiscal_year()
		order = self._order()
		orders.add_item(order, item=ITEM, qty=1)
		order.reload()
		card = self._card()
		payment.process_payment(order, payments=[{"method": card, "amount": order.total_amount}])
		return frappe.get_doc("Restaurant Order", order.name)

	def _card(self) -> str:
		name = "RPOS Test Card"
		company = frappe.db.get_value("POS Profile", self.profile, "company")
		if not frappe.db.exists("Mode of Payment", name):
			account = frappe.db.get_value("Company", company, "default_cash_account")
			frappe.get_doc(
				{
					"doctype": "Mode of Payment",
					"mode_of_payment": name,
					"type": "Bank",
					"accounts": [{"company": company, "default_account": account}],
				}
			).insert(ignore_permissions=True)
		profile = frappe.get_doc("POS Profile", self.profile)
		if name not in [row.mode_of_payment for row in profile.payments]:
			profile.append("payments", {"mode_of_payment": name})
			profile.save(ignore_permissions=True)
		return name

	def test_card_money_is_not_in_the_drawer(self):
		entry = self._opened("multi")
		cash = self._sold_by(frappe.session.user)
		card = self._paid_by_card()

		report = service.summarise_till(entry)

		self.assertAlmostEqual(report["cash_expected"], 100 + flt(cash.total_amount), places=2)
		self.assertAlmostEqual(report["non_cash_expected"], flt(card.total_amount), places=2)
		self.assertAlmostEqual(report["drawer"]["taken"], flt(cash.total_amount), places=2)

		made_of = printing.shift_report_context(opening_entry=entry, pos_profile=self.profile)["made_of"]
		self.assertAlmostEqual(made_of["cash"], report["cash_expected"], places=2)
		self.assertAlmostEqual(made_of["non_cash"], flt(card.total_amount), places=2)

	def test_a_bill_paid_two_ways_is_counted_under_each(self):
		entry = self._opened("multi")
		order = self._order()
		orders.add_item(order, item=ITEM, qty=1)
		order.reload()
		card = self._card()
		payment.process_payment(
			order,
			payments=[
				{"method": CASH, "amount": 1},
				{"method": card, "amount": flt(order.total_amount) - 1},
			],
		)

		report = service.summarise_till(entry)

		bills = {row["method"]: row["bills"] for row in report["by_method"]}
		self.assertEqual((bills[CASH], bills[card]), (1, 1))
		self.assertEqual(report["orders"]["closed"], 1)

	def test_an_order_cancelled_after_the_kitchen_is_counted_by_what_it_was_worth(self):
		entry = self._opened("multi")
		before = service.summarise_till(entry)
		order = self._order()
		orders.add_item(order, item=ITEM, qty=1)
		order.reload()
		kitchen.send_to_kitchen(order)
		order.reload()
		worth = flt(order.items[0].amount)
		orders.cancel_order(order, reason="left")

		after = service.summarise_till(entry)

		self.assertEqual(after["voids"] - before["voids"], 1)
		self.assertAlmostEqual(after["void_amount"] - before["void_amount"], worth, places=2)

	def test_the_closing_entry_carries_net_vat_and_quantity(self):
		entry = self._opened("multi")
		sold = [self._sold_by(frappe.session.user) for _ in range(2)]
		self._refund_one(sold[0])
		expected = service.summarise_till(entry)

		closed = service.close_till(
			opening_entry=entry, counted={row["method"]: row["expected"] for row in expected["by_method"]}
		)

		closing = frappe.get_doc("POS Closing Entry", closed["closing_entry"])
		invoice = frappe.get_doc(SALE, sold[1].sales_invoice)
		for field in ("net_total", "grand_total", "total_taxes_and_charges"):
			self.assertAlmostEqual(closing.get(field), invoice.get(field), places=2, msg=field)
		self.assertAlmostEqual(closing.total_quantity, 1, places=2)
		self.assertAlmostEqual(
			sum(row.amount for row in closing.taxes), invoice.total_taxes_and_charges, places=2
		)
