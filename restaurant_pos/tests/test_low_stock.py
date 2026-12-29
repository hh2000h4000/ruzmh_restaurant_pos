# Copyright (c) 2026, RPOS and contributors
# For license information, please see license.txt

"""What is running out is counted right, and said once (`D-479`)."""

from unittest.mock import patch

import frappe
from frappe.utils import flt, now_datetime

from restaurant_pos.restaurant_pos.report.items_to_buy import items_to_buy as report
from restaurant_pos.tests.test_order import BRANCH, ITEM
from restaurant_pos.tests.test_recipes import RECIPE, RecipeTestBase
from restaurant_pos.tests.test_returns import REASON
from restaurant_pos.utils import bell, low_stock, posting, report_email, returns

BEEF, _UOM, PER_DISH, _RATE = RECIPE[0]
MAIL = ("rpos_report_emails", report_email.LOW_STOCK, report_email.DAY)


class LowStockTestBase(RecipeTestBase):
	def setUp(self):
		super().setUp()
		self.kept = frappe.db.get_value("Branch", BRANCH, MAIL, as_dict=True)
		frappe.db.delete(low_stock.ALERT)
		frappe.db.delete("Item Reorder", {"warehouse": self.warehouse})
		self.start = self._left_unwatched()

	def tearDown(self):
		frappe.db.set_value("Branch", BRANCH, self.kept)
		frappe.db.delete(low_stock.ALERT)
		frappe.db.delete("Item Reorder", {"warehouse": self.warehouse})
		super().tearDown()

	def _left_unwatched(self) -> float:
		self._level(1)
		left = self._row().left
		frappe.db.delete("Item Reorder", {"warehouse": self.warehouse})
		return left

	def _level(self, level: float, qty: float = 20, item: str = BEEF) -> None:
		frappe.db.delete("Item Reorder", {"warehouse": self.warehouse, "parent": item})
		frappe.get_doc(
			{
				"doctype": "Item Reorder",
				"parent": item,
				"parenttype": "Item",
				"parentfield": "reorder_levels",
				"warehouse": self.warehouse,
				"warehouse_reorder_level": level,
				"warehouse_reorder_qty": qty,
				"material_request_type": "Purchase",
			}
		).db_insert()

	def _row(self, item: str = BEEF):
		return next(row for row in low_stock.watched([BRANCH]) if row.item == item)

	def _check(self) -> list[list[str]]:
		"""Run the check; what each ring named."""
		with patch.object(low_stock.bell, "ring_office") as ring:
			low_stock.check()
		return [call.args[3] for call in ring.call_args_list]


class WhatIsLeftOfAnIngredient(LowStockTestBase):
	def test_a_dish_paid_for_takes_its_recipe_before_the_day_is_posted_and_once_after(self):
		self._level(1)
		self._sold(qty=2)
		expected = flt(self.start - 2 * PER_DISH, 3)
		self.assertEqual(self._row().left, expected)

		posting.post_branch(BRANCH)
		self.assertEqual(self._row().left, expected)

	def test_a_day_whose_accounts_posted_and_stock_did_not_is_still_counted(self):
		self._level(1)
		self._sold(qty=2)
		with patch.object(posting, "_stock_entry", side_effect=frappe.ValidationError("the shelf is wrong")):
			posting.post_branch(BRANCH)

		self.assertEqual(self._row().left, flt(self.start - 2 * PER_DISH, 3))

	def test_a_dish_thrown_away_gives_nothing_back_and_one_put_back_does(self):
		self._level(1)
		for wasted, kept in ((1, PER_DISH), (0, 0)):
			with self.subTest(wasted=wasted):
				before = self._row().left
				order = self._sold(qty=1)
				row = returns.returnable(order)["items"][0]["row"]
				returns.create_return(
					order, items=[{"row": row, "qty": 1, "wasted": wasted}], reason_code=REASON
				)
				self.assertEqual(self._row().left, flt(before - kept, 3))

	def test_what_to_buy_leaves_out_what_is_ordered(self):
		self._level(self.start + 5, qty=20)
		self.assertEqual(self._row().buy, 20)
		self._level(self.start + 50, qty=20)
		self.assertEqual(self._row().buy, 50)

		frappe.db.set_value("Bin", {"item_code": BEEF, "warehouse": self.warehouse}, "ordered_qty", 60)
		row = self._row()
		self.assertEqual((row.state, row.ordered, row.buy), (low_stock.LOW, 60, 0))
		frappe.db.set_value("Bin", {"item_code": BEEF, "warehouse": self.warehouse}, "ordered_qty", 0)


class ItIsSaidOnce(LowStockTestBase):
	def test_low_once_out_once_and_again_only_when_it_was_clearly_back(self):
		self._level(self.start - PER_DISH)
		self.assertEqual(self._check(), [], "above its level")

		self._sold(qty=1)
		self.assertEqual(len(self._check()), 1, "at its level")
		self.assertEqual(self._check(), [], "said already")

		self._level(self.start - 1.05 * PER_DISH)
		self.assertEqual(self._check(), [], "a hair above it is not back")
		self._level(self.start)
		self.assertEqual(self._check(), [], "so it is not news again")

		self._level((self.start - PER_DISH) / 2)
		self.assertEqual(self._check(), [])
		self._level(self.start)
		self.assertEqual(len(self._check()), 1, "it was well above, and fell again")

		frappe.db.set_value(
			"Bin", {"item_code": BEEF, "warehouse": self.warehouse}, "actual_qty", 0, update_modified=False
		)
		self.assertEqual(len(self._check()), 1, "out is said on its own")
		self.assertEqual(self._check(), [])

	def test_everything_that_ran_low_together_is_one_message(self):
		frappe.db.set_value("Branch", BRANCH, dict(zip(MAIL, ("owner@example.com", 1, 0), strict=True)))
		for code, *_rest in RECIPE:
			self._level(100000, item=code)

		with patch.object(report_email.frappe, "sendmail") as sendmail:
			(detail,) = self._check()

		sendmail.assert_called_once()
		sent = sendmail.call_args.kwargs
		self.assertEqual(sent["recipients"], ["owner@example.com"])
		html = frappe.get_template("templates/emails/rpos_low_stock.html").render(sent["args"])
		for code, *_rest in RECIPE:
			self.assertIn(code, detail)
			self.assertIn(code, html)

	def test_branches_on_one_store_room_are_one_mail_to_each_address(self):
		"""Three branches, one shelf, one owner: it was three mails of one bag (`D-481`)."""
		names = [BRANCH, "_Low A", "_Low B"]
		needs = frappe.db.get_value(
			"Branch", BRANCH, ["default_warehouse", "default_cost_center"], as_dict=True
		)
		for name in names[1:]:
			frappe.get_doc({"doctype": "Branch", "branch": name, **needs}).insert(ignore_permissions=True)
			self.addCleanup(frappe.delete_doc, "Branch", name, force=True, ignore_permissions=True)
		for name, emails in zip(
			names, ("owner@example.com", "Owner@example.com", "owner@example.com\nb@example.com"), strict=True
		):
			frappe.db.set_value("Branch", name, dict(zip(MAIL, (emails, 1, 0), strict=True)))
		self._level(100000)

		real = low_stock.places
		shelf = {self.warehouse: names}
		with (
			patch.object(
				low_stock, "places", lambda among=None: shelf if among and among[0] in names else real(among)
			),
			patch.object(report_email.frappe, "sendmail") as sendmail,
		):
			self._check()

		sent = [call.kwargs for call in sendmail.call_args_list]
		self.assertEqual(
			sorted(email.lower() for mail in sent for email in mail["recipients"]),
			["b@example.com", "owner@example.com"],
			"nobody is written to twice",
		)
		for mail in sent:
			self.assertEqual([row.item for row in mail["args"]["to_buy"]], [BEEF])
		self.assertIn("_Low A", next(m for m in sent if "owner@example.com" in m["recipients"])["subject"])

	def test_a_mail_of_two_store_rooms_says_which(self):
		rows = [
			frappe._dict(item_name="Milk", uom="Nos", warehouse=name, left=1, level=2, ordered=0, buy=5)
			for name in ("Store A", "Store B")
		]
		template = frappe.get_template("templates/emails/rpos_low_stock_rows.html")
		self.assertIn("Store B", template.render({"to_buy": rows}))
		self.assertNotIn("Store A", template.render({"to_buy": rows[:1]}))

	def test_a_branch_that_did_not_ask_gets_no_mail(self):
		self._level(100000)
		for emails, asked in (("owner@example.com", 0), ("", 1)):
			with self.subTest(emails=emails, asked=asked):
				frappe.db.delete(low_stock.ALERT)
				frappe.db.set_value("Branch", BRANCH, dict(zip(MAIL, (emails, asked, 0), strict=True)))
				with patch.object(report_email.frappe, "sendmail") as sendmail:
					self._check()
				sendmail.assert_not_called()

	def test_the_office_bell_opens_the_report(self):
		self._level(100000)
		with patch(
			"frappe.desk.doctype.notification_log.notification_log.enqueue_create_notification"
		) as ring:
			low_stock.check()
		self.assertEqual(ring.call_args.args[1]["link"], "/desk/query-report/Items%20to%20Buy")

	def test_the_bell_tells_what_is_out_from_what_is_low(self):
		row = lambda name, state: frappe._dict(item_name=name, state=state)  # noqa: E731
		self.assertEqual(low_stock._subject([row("Milk", low_stock.OUT)]), "Out of stock: Milk")
		self.assertEqual(
			low_stock._subject([row("Milk", low_stock.OUT)] + [row(n, low_stock.LOW) for n in "ABCD"]),
			"Out of stock: Milk · Running out: A, B, C and 1 more",
		)

	def test_the_bell_reaches_every_role_that_should_hear_and_administrator(self):
		people = {"Administrator": True}
		for role, hears in (
			("Restaurant Admin", True),
			("Accounts Manager", True),
			("POS Cashier", False),
		):
			user = frappe.get_doc(
				{
					"doctype": "User",
					"email": f"{frappe.scrub(role)}.bell@example.com",
					"first_name": role,
					"send_welcome_email": 0,
				}
			).insert(ignore_permissions=True, ignore_if_duplicate=True)
			user.db_set("user_type", "System User")
			frappe.get_doc(
				{
					"doctype": "Has Role",
					"parent": user.name,
					"parenttype": "User",
					"parentfield": "roles",
					"role": role,
				}
			).db_insert()
			self.addCleanup(frappe.delete_doc, "User", user.name, force=True)
			people[user.name] = hears

		subject = frappe.generate_hash()
		bell.ring_office("Report", low_stock.REPORT, subject, None)
		heard = frappe.get_all("Notification Log", filters={"subject": subject}, pluck="for_user")
		self.assertEqual({name: name in heard for name in people}, people)


class TheReport(LowStockTestBase):
	def _items(self, show: str) -> dict:
		_columns, rows, _note = report.execute({"branch": BRANCH, "show": show})
		return {row["item"]: row["problem"] for row in rows}

	def test_it_lists_what_is_low_what_has_a_level_and_what_has_none(self):
		self._level(1)
		self.assertNotIn(BEEF, self._items("low"))
		self.assertIn(BEEF, self._items("all"))

		gaps = self._items("gaps")
		self.assertNotIn(BEEF, gaps)
		self.assertIn(RECIPE[1][0], gaps, "in a recipe, with no level")
		self.assertNotIn(ITEM, gaps, "it has a recipe")

		self._level(100000)
		self.assertIn(BEEF, self._items("low"))

	def test_it_says_when_the_check_has_stopped(self):
		job = {"method": "restaurant_pos.utils.low_stock.check"}
		for last_run, stopped in (("2020-01-01 00:00:00", True), (now_datetime(), False)):
			frappe.db.set_value("Scheduled Job Type", job, "last_execution", last_run)
			self.assertEqual("is not running" in report.execute({})[2], stopped)

	def test_the_check_leaves_the_site_s_cache_alone(self):
		frappe.cache.set_value("rpos_test_cache", "kept")
		self._level(100000)
		self._check()
		frappe.local.cache.clear()
		self.assertEqual(frappe.cache.get_value("rpos_test_cache"), "kept")

	def test_a_mail_that_reaches_nobody_is_said(self):
		for asked, emails, can_send, said in (
			(1, "", True, True),
			(1, "owner@example.com", False, True),
			(1, "owner@example.com", True, False),
			(0, "", False, False),
		):
			with (
				self.subTest(asked=asked, emails=emails, can_send=can_send),
				patch.object(report_email, "_can_send", return_value=can_send),
			):
				frappe.db.set_value("Branch", BRANCH, dict(zip(MAIL, (emails, asked, 0), strict=True)))
				branch = frappe.get_doc("Branch", BRANCH)
				branch.run_method("onload")
				self.assertEqual("rpos_email_missing" in (branch.get("__onload") or {}), said)
				self.assertEqual("email of" in report.execute({"branch": BRANCH})[2], said)

	def test_it_counts_what_it_is_blind_to(self):
		blind = len(self._items("gaps"))
		self.assertGreater(blind, 0)
		self.assertIn(f"{blind} items cannot be watched", report.execute({"branch": BRANCH})[2])

	def test_the_day_s_mail_carries_the_list(self):
		self._level(100000)
		html = frappe.get_template("templates/emails/rpos_low_stock_rows.html").render(
			{"to_buy": report_email._to_buy(BRANCH)}
		)
		self.assertIn(BEEF, html)
