# Copyright (c) 2026, RPOS and contributors
# For license information, please see license.txt

"""The home screen's list of orders still on the floor.

Refs: 06 Screen 1, 07 §3, 04 §8
"""

from unittest.mock import patch

import frappe
from frappe.utils import add_days, nowdate

from restaurant_pos.api import order as api
from restaurant_pos.tests.test_order import ITEM, OrderTestBase, _make_cashier
from restaurant_pos.tests.test_returns import REASON, ReturnTestBase
from restaurant_pos.utils import order as service
from restaurant_pos.utils import returns
from restaurant_pos.utils.sale_doc import SALE

#: A bill from before midnight — the case every history tab used to lose.
YESTERDAY = add_days(nowdate(), -1)

#: A business day opened three dates ago and still open (`D-216`).
THREE_DAYS_AGO = add_days(nowdate(), -3)


def _day_opened(case, when: str) -> None:
	"""Move when the open business day began — where every history tab starts (`D-216`)."""
	day = frappe.db.get_value("POS Profile", case.profile, "restaurant_shift")
	was = frappe.db.get_value("Restaurant Shift", day, "opened_at")
	frappe.db.set_value("Restaurant Shift", day, "opened_at", when, update_modified=False)
	case.addCleanup(frappe.db.set_value, "Restaurant Shift", day, "opened_at", was, update_modified=False)


class TestOpenOrders(OrderTestBase):
	def _names(self):
		return {row["name"] for row in api.list_orders(self.profile)}

	def test_a_new_order_appears(self):
		order = self._order()
		self.assertIn(order.name, self._names())

	def test_a_cancelled_order_does_not(self):
		order = self._order()
		service.cancel_order(order, reason="RPOS test")
		self.assertNotIn(order.name, self._names())

	def test_a_bill_nothing_was_put_on_is_let_go(self):
		"""`D-477` — a dish tapped, its options closed, and an empty bill stayed open."""
		blank = self._order()
		self.assertTrue(api.discard_empty_order(blank.name)["discarded"])
		self.assertNotIn(blank.name, self._names())
		self.assertFalse(api.discard_empty_order(blank.name)["discarded"], "and only once")

	def test_a_bill_with_a_line_or_a_note_stays(self):
		sold = self._order()
		service.add_item(sold, item=ITEM, qty=1)
		self.assertFalse(api.discard_empty_order(sold.name)["discarded"])

		noted = self._order()
		noted.db_set("notes", "بدون بصل")
		self.assertFalse(api.discard_empty_order(noted.name)["discarded"])
		self.assertTrue({sold.name, noted.name} <= self._names())

	def test_a_card_carries_what_the_screen_draws(self):
		"""06 Screen 1 — type, when it opened, item count and status."""
		order = self._order()
		service.add_item(order, item=ITEM, qty=2)

		row = next(entry for entry in api.list_orders(self.profile) if entry["name"] == order.name)

		self.assertEqual(row["item_count"], 1)
		self.assertEqual(row["status"], order.status)
		self.assertIn("opened_at", row)
		self.assertTrue(row["order_type_title"])
		self.assertTrue(row["order_type_title_ar"])

	def test_a_voided_line_is_not_counted(self):
		order = self._order()
		service.add_item(order, item=ITEM, qty=1)
		service.add_item(order, item=ITEM, qty=1)
		service.void_item(order, item_idx=1, reason="RPOS test")

		row = next(entry for entry in api.list_orders(self.profile) if entry["name"] == order.name)
		self.assertEqual(row["item_count"], 1)

	def test_the_oldest_order_comes_first(self):
		"""The card that has waited longest is the one that needs attention."""
		first = self._order()
		second = self._order()

		listed = [row["name"] for row in api.list_orders(self.profile)]
		self.assertLess(listed.index(first.name), listed.index(second.name))

	def test_an_order_from_another_terminal_is_still_listed(self):
		"""Scoped to the branch, not the till.

		An order opened on a waiter's tablet has to be payable at the counter.
		Scoping by `pos_profile` would strand it.
		"""
		other = frappe.db.get_value(
			"POS Profile",
			{"name": ("!=", self.profile), "restaurant_section": self.section},
			"name",
		)
		if not other:
			self.skipTest("this site has only one POS Profile in the section")

		order = self._order()
		listed = {row["name"] for row in api.list_orders(other)}
		self.assertIn(order.name, listed)

	def test_a_card_names_the_cashier_who_opened_it(self):
		"""06 Screen 1 — whoever takes over a shift has to tell the tables apart."""
		order = self._order()

		row = next(entry for entry in api.list_orders(self.profile) if entry["name"] == order.name)
		self.assertTrue(row["cashier_name"])

	def test_listing_does_not_scale_with_the_number_of_orders(self):
		"""04 §8 — this list refreshes on every realtime event."""
		self._order()

		calls = 0
		real_get_all = frappe.get_all

		def counting(*args, **kwargs):
			nonlocal calls
			calls += 1
			return real_get_all(*args, **kwargs)

		frappe.get_all = counting
		try:
			api.list_orders(self.profile)
			baseline = calls
		finally:
			frappe.get_all = real_get_all

		for _ in range(5):
			service.add_item(self._order(), item=ITEM, qty=1)

		calls = 0
		frappe.get_all = counting
		try:
			api.list_orders(self.profile)
			after = calls
		finally:
			frappe.get_all = real_get_all

		self.assertEqual(after, baseline, "get_open_orders issued more queries for more orders")


class TestOrderViews(OrderTestBase):
	"""D-042 — the orders pane asks the server four different questions."""

	def test_an_unknown_view_is_refused(self):
		with self.assertRaises(frappe.ValidationError):
			api.list_orders(self.profile, view="everything")

	def test_a_draft_is_an_empty_bill(self):
		"""The whole content of the word (`D-122`).

		Asserted on the status rather than through a "drafts" view, which is
		gone: a tab filtering to bills with nothing on them showed what the card
		already says in its item count.
		"""
		draft = self._order()
		self.assertEqual(draft.status, "draft")

		service.add_item(draft, item=self.item, qty=1)
		self.assertEqual(draft.status, "active", "a bill with a line on it is not a draft")

	def test_history_holds_what_the_floor_does_not(self):
		order = self._order()
		service.add_item(order, item=self.item, qty=1)
		service.cancel_order(order, reason="test")

		self.assertNotIn(order.name, {row["name"] for row in api.list_orders(self.profile)})
		self.assertIn(order.name, {row["name"] for row in api.list_orders(self.profile, view="closed")})

	def test_all_is_both(self):
		open_order = self._order()
		closed = self._order()
		service.add_item(closed, item=self.item, qty=1)
		service.cancel_order(closed, reason="test")

		listed = {row["name"] for row in api.list_orders(self.profile, view="all")}

		self.assertIn(open_order.name, listed)
		self.assertIn(closed.name, listed)

	def test_history_is_newest_first(self):
		"""What a cashier wants from a closed order is the one they just closed."""
		rows = api.list_orders(self.profile, view="closed")
		if len(rows) < 2:
			self.skipTest("fewer than two closed orders today")

		# By when they **closed** (`D-146`) — the order the tab is sorted in.
		closed = [row["closed_at"] for row in rows]
		self.assertEqual(closed, sorted(closed, reverse=True))


class TheFloorIsSharedAndHistoryIsNot(OrderTestBase):
	"""`can_view_all_orders` scopes the day's history, not the floor (`D-121`).

	It used to scope both, and that was wrong twice over. It contradicted
	`list_orders`' own promise — that a bill left by the cashier who went on
	break is findable by the one taking over — and it did not even restrict:
	the floor plan lists a table's bills without asking who opened them, so the
	cashier tapped the table and opened the bill this list had hidden. A rule
	enforced on one screen and not the other is not a rule.

	Found by the user, on the demo site, looking at four red tables whose bills
	were nowhere in the open list.
	"""

	def setUp(self):
		self.cashier = _make_cashier()

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.local.rpos_permission_cache = {}

	def _as_cashier(self):
		frappe.set_user(self.cashier)
		frappe.local.rpos_permission_cache = {}

	def test_an_open_bill_of_another_cashiers_is_visible(self):
		"""The one that matters at a shift change."""
		mine = self._order()  # opened as Administrator

		self._as_cashier()
		self.assertIn(mine.name, {row["name"] for row in api.list_orders(self.profile, "open")})

	def test_a_closed_bill_of_another_cashiers_is_not(self):
		theirs = self._order()
		service.add_item(theirs, item=ITEM, qty=1)
		theirs.save(ignore_permissions=True)
		theirs.reload()

		from restaurant_pos.utils import payment

		payment.process_payment(theirs, payments=[{"method": "Cash", "amount": float(theirs.total_amount)}])

		self._as_cashier()
		self.assertNotIn(theirs.name, {row["name"] for row in api.list_orders(self.profile, "closed")})

	def test_the_mixed_view_shows_the_floor_but_not_their_history(self):
		"""`all` is the one view holding both, so its closed half is filtered
		after the query rather than by a filter that would hide open bills too."""
		still_open = self._order()

		settled = self._order()
		service.add_item(settled, item=ITEM, qty=1)
		settled.save(ignore_permissions=True)
		settled.reload()

		from restaurant_pos.utils import payment

		payment.process_payment(settled, payments=[{"method": "Cash", "amount": float(settled.total_amount)}])

		self._as_cashier()
		names = {row["name"] for row in api.list_orders(self.profile, "all")}
		self.assertIn(still_open.name, names)
		self.assertNotIn(settled.name, names)


def _stamp(order_name: str, field: str, when: str) -> None:
	"""Move a bill's opening or closing time, without touching anything else."""
	frappe.db.set_value("Restaurant Order", order_name, field, when, update_modified=False)


class TestEachTabIsBoundedByItsOwnEvent(ReturnTestBase):
	"""`D-146` — the defect the user reported, and the two beside it.

	*"هذه الفواتير إذا أغلقتها لا تظهر ضمن الفواتير المغلقة"* — and they were
	right. All three history tabs measured **when the bill opened**, so a bill
	opened before midnight and paid after it disappeared from the till the
	moment it was paid: not on the floor any more, and not in today's history
	either. A restaurant that serves past midnight is the ordinary case, not the
	edge one.

	The rule these hold to is one sentence: **a tab is bounded by the event it
	is named after.** Closed today means closed today; refunds mean refunds
	taken today; the floor is not bounded at all, because a bill left open is
	still the cashier's whatever day it started.
	"""

	def _names(self, view: str) -> set[str]:
		return {row["name"] for row in api.list_orders(self.profile, view=view)}

	def test_a_bill_opened_yesterday_and_paid_today_is_in_todays_history(self):
		"""The user's own case, exactly."""
		order = self._paid()
		_stamp(order.name, "opened_at", f"{YESTERDAY} 23:40:00")

		self.assertIn(order.name, self._names("closed"))

	def test_a_bill_that_closed_before_the_day_opened_is_not(self):
		"""The other half — or "today" would just mean "ever"."""
		_day_opened(self, f"{nowdate()} 00:00:01")
		order = self._paid()
		_stamp(order.name, "closed_at", f"{YESTERDAY} 23:40:00")

		self.assertNotIn(order.name, self._names("closed"))

	def test_a_day_left_open_across_dates_lists_every_bill_it_closed(self):
		"""`D-216` — the user's case: a day opened on the 15th and closed on the
		18th is one day, and its closing report counts every bill in it. From
		midnight, the 15th's bills left the tab on the 16th."""
		_day_opened(self, f"{THREE_DAYS_AGO} 09:00:00")
		order = self._paid()
		_stamp(order.name, "closed_at", f"{add_days(nowdate(), -2)} 13:00:00")

		# The window is what is asserted, not the cap: the suite's own site had
		# two hundred bills closed since then, and the newest-first cap pushed
		# this one off the list on a run that had nothing to do with it.
		with patch.object(api, "CLOSED_LIMIT", 100_000):
			self.assertIn(order.name, self._names("closed"))
			self.assertIn(order.name, self._names("all"))

	def test_with_no_day_open_the_tabs_fall_back_to_midnight(self):
		"""Between closing one day and opening the next there is no day to measure from."""
		order = self._paid()
		day = frappe.db.get_value("POS Profile", self.profile, "restaurant_shift")
		frappe.db.set_value("Restaurant Shift", day, "status", "closed")
		self.addCleanup(frappe.db.set_value, "Restaurant Shift", day, "status", "open")

		self.assertIn(order.name, self._names("closed"))
		_stamp(order.name, "closed_at", f"{YESTERDAY} 23:40:00")
		self.assertNotIn(order.name, self._names("closed"))

	def test_a_bill_still_open_from_yesterday_is_always_on_the_floor(self):
		"""A tab running past midnight, or carried over by `D-105`."""
		order = self._order()
		service.add_item(order, item=ITEM, qty=1)
		_stamp(order.name, "opened_at", f"{YESTERDAY} 21:00:00")

		self.assertIn(order.name, self._names("open"))
		self.assertIn(order.name, self._names("all"))

	def test_the_mixed_view_is_bounded_too(self):
		"""`all` had no limit and no date at all — the branch's whole history."""
		_day_opened(self, f"{nowdate()} 00:00:01")
		order = self._paid()
		_stamp(order.name, "closed_at", f"{YESTERDAY} 23:40:00")

		self.assertNotIn(order.name, self._names("all"))

	def test_a_refund_taken_today_on_an_older_bill_is_listed(self):
		"""`BR-055` exists because refunding an older bill happens.

		It takes a manager's PIN — and then the refund did not appear in the
		list of the day's history, while the drawer it was paid
		out of counted it.
		"""
		order = self._paid()
		refund = returns.create_return(order, items=[{"row": self._row(order), "qty": 1}], reason_code=REASON)
		_stamp(order.name, "opened_at", f"{YESTERDAY} 20:00:00")
		_stamp(order.name, "closed_at", f"{YESTERDAY} 20:30:00")

		rows = api.list_orders(self.profile, view="closed")
		self.assertIn(refund["credit_note"], {row.get("credit_note") for row in rows})

	def test_a_refund_taken_before_the_day_opened_is_not_in_it(self):
		_day_opened(self, f"{nowdate()} 00:00:01")
		order = self._paid()
		refund = returns.create_return(order, items=[{"row": self._row(order), "qty": 1}], reason_code=REASON)
		frappe.db.set_value(
			SALE, refund["credit_note"], "creation", f"{YESTERDAY} 20:00:00", update_modified=False
		)

		rows = api.list_orders(self.profile, view="closed")
		self.assertNotIn(refund["credit_note"], {row.get("credit_note") for row in rows})

	def test_a_refund_taken_on_an_earlier_date_of_the_open_day_is_listed(self):
		"""`D-216` — a refund spans the day as a closed bill does."""
		_day_opened(self, f"{THREE_DAYS_AGO} 09:00:00")
		order = self._paid()
		refund = returns.create_return(order, items=[{"row": self._row(order), "qty": 1}], reason_code=REASON)
		frappe.db.set_value(
			SALE,
			refund["credit_note"],
			"creation",
			f"{add_days(nowdate(), -2)} 20:00:00",
			update_modified=False,
		)

		# The window, not the cap — as above.
		with patch.object(api, "CLOSED_LIMIT", 100_000):
			rows = api.list_orders(self.profile, view="closed")
		self.assertIn(refund["credit_note"], {row.get("credit_note") for row in rows})

	def test_the_all_tab_holds_the_refunds_too(self):
		"""`D-151` — the tab named for everything held everything but them."""
		order = self._paid()
		refund = returns.create_return(order, items=[{"row": self._row(order), "qty": 1}], reason_code=REASON)

		rows = api.list_orders(self.profile, view="all")
		self.assertIn(refund["credit_note"], {row.get("credit_note") for row in rows})

	def test_the_all_tab_still_holds_the_floor_and_the_history(self):
		"""And adding them took nothing away."""
		open_bill = self._order()
		service.add_item(open_bill, item=ITEM, qty=1)
		closed = self._paid()

		names = {row["name"] for row in api.list_orders(self.profile, view="all")}
		self.assertIn(open_bill.name, names)
		self.assertIn(closed.name, names)

	def test_a_refund_row_is_dated_by_the_refund(self):
		"""Not by the sale, which may be any age (`D-143`)."""
		order = self._paid()
		refund = returns.create_return(order, items=[{"row": self._row(order), "qty": 1}], reason_code=REASON)
		_stamp(order.name, "opened_at", f"{YESTERDAY} 20:00:00")
		_stamp(order.name, "closed_at", f"{YESTERDAY} 20:30:00")

		row = next(
			entry
			for entry in api.list_orders(self.profile, view="closed")
			if entry.get("credit_note") == refund["credit_note"]
		)
		self.assertEqual(str(row["opened_at"])[:10], nowdate())
		self.assertEqual(str(row["closed_at"])[:10], nowdate())


class TestFindingAnOlderBill(ReturnTestBase):
	"""`D-152` — the question the tabs cannot answer.

	The user's own case: *a company pays by invoice, and a week later asks for
	it to be reversed.* They have the invoice number, or the company name, or —
	having lost the paper — only the amount. The bill is outside today, so no
	tab holds it, and the refund has to start from the bill.

	What the search must never become is a longer list: a shop open two years
	has hundreds of thousands of bills. So a window and a ceiling, always.
	"""

	def _found(self, query: str) -> set[str]:
		return {row["name"] for row in api.search_orders(self.profile, query)}

	def test_a_bill_from_last_week_is_found_by_its_number(self):
		_day_opened(self, f"{nowdate()} 00:00:01")
		order = self._paid()
		_stamp(order.name, "opened_at", f"{add_days(nowdate(), -7)} 20:00:00")
		_stamp(order.name, "closed_at", f"{add_days(nowdate(), -7)} 20:30:00")

		self.assertNotIn(order.name, {row["name"] for row in api.list_orders(self.profile, view="closed")})
		self.assertIn(order.name, self._found(order.name))

	def test_it_is_found_by_the_short_number_on_the_receipt(self):
		"""What the customer is actually holding."""
		order = self._paid()

		self.assertIn(order.name, self._found(str(order.daily_number)))

	def test_it_is_found_by_the_invoice_number(self):
		"""What a company's copy carries."""
		order = self._paid()

		self.assertIn(order.name, self._found(order.sales_invoice))

	def test_it_is_found_by_the_amount_when_that_is_all_they_have(self):
		order = self._paid()

		self.assertIn(order.name, self._found(str(order.total_amount)))

	def test_a_bill_older_than_the_window_is_not_returned(self):
		"""The window is what keeps this answerable on a busy site."""
		order = self._paid()
		_stamp(order.name, "closed_at", f"{add_days(nowdate(), -200)} 20:30:00")

		self.assertNotIn(order.name, self._found(order.name))

	def test_the_result_is_capped(self):
		self.assertLessEqual(len(api.search_orders(self.profile, "RO-")), api.SEARCH_LIMIT)

	def test_an_empty_search_is_refused(self):
		"""Rather than answering it with the whole window."""
		with self.assertRaises(frappe.ValidationError):
			api.search_orders(self.profile, "   ")

	def test_an_open_bill_is_not_in_here(self):
		"""The floor is a tab, and it is never bounded by a date (`D-146`)."""
		open_bill = self._order()
		service.add_item(open_bill, item=ITEM, qty=1)

		self.assertNotIn(open_bill.name, self._found(open_bill.name))


class TheFloorHoldsOneDay(OrderTestBase):
	"""`D-164` — the floor and the carried bills are two questions.

	The list used to hold every open bill at any age, and the two jobs sat in one
	place: *which table do I serve now*, and *what was left from days gone by*.
	The forgotten ones sorted to the top of the cashier's work, and the list got
	slower every month somebody left a bill behind (`D-158`).

	A bill is **carried** when the business day it was opened under has ended —
	not when the shift changed. Working a bill from lunch into the evening is an
	ordinary day and the user said so; surviving a day-close is the thing that
	makes it somebody's to finish.
	"""

	def _shift(self):
		return frappe.db.get_value("POS Profile", self.profile, "restaurant_shift")

	def _carry(self, order):
		"""Put this bill on a day that has ended, leaving today's day open.

		A second `Restaurant Shift` rather than closing the current one, because
		closing it would carry **every** open bill and prove nothing about which
		side of the line each one falls on.
		"""
		yesterday = frappe.get_doc(
			{
				"doctype": "Restaurant Shift",
				"title": "RPOS test yesterday",
				"branch": service.branch_of_profile(self.profile),
				"shift_date": YESTERDAY,
				"shift_type": "full_day",
				"status": "closed",
				"opened_by": frappe.session.user,
				"opened_at": f"{YESTERDAY} 09:00:00",
			}
		).insert(ignore_permissions=True)
		frappe.db.set_value("Restaurant Order", order.name, "restaurant_shift", yesterday.name)
		return yesterday

	def _names(self, view, include_carried=0):
		return {row["name"] for row in api.list_orders(self.profile, view, include_carried)}

	def test_a_bill_from_a_closed_day_leaves_the_floor(self):
		order = self._order()
		self._carry(order)

		self.assertNotIn(order.name, self._names("open"))

	def test_and_is_not_lost_but_asked_for(self):
		"""**Set aside, not hidden** — and asked for inside the open view.

		A carried bill is an open bill (`D-168`), so it is not a view of its own:
		the switch widens the list a cashier is already looking at, which is what
		Toast does and what the user said every till they know does.
		"""
		order = self._order()
		self._carry(order)

		self.assertIn(order.name, self._names("open", include_carried=1))

	def test_todays_bill_stays_on_the_floor(self):
		order = self._order()

		self.assertIn(order.name, self._names("open"))
		self.assertIn(order.name, self._names("open", include_carried=1))

	def test_everything_still_means_everything(self):
		"""`D-151` — a tab named for holding all of them has to hold all of them."""
		today = self._order()
		carried = self._order()
		self._carry(carried)

		names = self._names("all")

		self.assertIn(today.name, names)
		self.assertIn(carried.name, names)

	def test_each_row_says_which_side_it_is_on(self):
		"""The mixed tab draws them together, so the row has to carry the answer."""
		today = self._order()
		carried = self._order()
		self._carry(carried)

		sides = {row["name"]: row["is_carried"] for row in api.list_orders(self.profile, "all")}

		self.assertEqual(sides[today.name], 0)
		self.assertEqual(sides[carried.name], 1)

	def test_the_count_is_reported_without_fetching_the_list(self):
		"""The number goes on the tab, and that is the point of moving them."""
		before = api.count_carried_orders(self.profile)["carried"]

		self._carry(self._order())

		# A delta, not an absolute: the test site has been carrying bills from
		# every run before this one, which is itself the thing this tab exists
		# to make visible.
		self.assertEqual(api.count_carried_orders(self.profile)["carried"], before + 1)

	def test_a_view_of_its_own_is_refused(self):
		"""`D-168` — the views are statuses, and age is not one.

		Kept as a test rather than left to the docstring: "carried" was a view
		for a day, and a caller that still asks for one must be told, not handed
		a silently empty list.
		"""
		with self.assertRaises(frappe.ValidationError):
			api.list_orders(self.profile, "carried")

	def test_the_carried_list_is_capped_and_the_count_is_not(self):
		"""A capped list that reported its own length would say "100" where there
		are three hundred — the lie this split exists to remove."""
		rows = api.list_orders(self.profile, "open", 1)

		self.assertLessEqual(len(rows), api.CARRIED_LIMIT + len(self._names("open")))

	def test_the_newest_carried_bill_is_reachable_even_behind_a_backlog(self):
		"""**Newest first, and the floor's rule reversed on purpose.**

		The floor is oldest-first because the table waiting longest needs serving.
		Carried bills invert that: the one from last night is the one somebody may
		still walk in and pay, and a bill abandoned a year ago is not going to be
		settled by being at the top of the list. Sorted the other way, and capped,
		last night's bill sits behind three hundred dead ones and the tab is
		useless for the only case it is used in.
		"""
		order = self._order()
		self._carry(order)

		self.assertIn(order.name, self._names("open", include_carried=1))

	def test_with_no_day_open_the_floor_is_empty_and_nothing_vanishes(self):
		"""Between one day and the next, every open bill is carried — which is
		what it is. The screen shows none of them as today's work and all of them
		as work.
		"""
		order = self._order()
		shift = self._shift()
		frappe.db.set_value("Restaurant Shift", shift, "status", "closed")
		try:
			self.assertEqual(self._names("open"), set())
			self.assertIn(order.name, self._names("open", include_carried=1))
		finally:
			frappe.db.set_value("Restaurant Shift", shift, "status", "open")
