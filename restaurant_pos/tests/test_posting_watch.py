# Copyright (c) 2026, RPOS and contributors
# For license information, please see license.txt

"""The accountant's four cards (`D-432`).

What the accountant depends on: a card counts what is wrong and nothing else,
a click lands on the list behind the number, the scheduler card notices a
scheduler that stopped, and a cashier is not shown any of it.
"""

from unittest.mock import patch

import frappe
from frappe.utils import add_to_date, now_datetime

from restaurant_pos.api import posting_watch as api
from restaurant_pos.tests.integration import RPOSTestCase
from restaurant_pos.tests.test_order import BRANCH, _make_cashier
from restaurant_pos.utils import posting_watch


class TheAccountantsCards(RPOSTestCase):
	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def test_a_day_open_over_a_day_is_counted_and_a_long_evening_is_not(self):
		before = posting_watch.days_left_open()["value"]
		for hours in (25, 20):
			opened = add_to_date(now_datetime(), hours=-hours)
			frappe.get_doc(
				{
					"doctype": "Restaurant Shift",
					"title": f"Watch {hours}",
					"branch": BRANCH,
					"shift_date": opened.date(),
					"shift_type": "full_day",
					"status": "open",
					"opened_by": "Administrator",
					"opened_at": opened,
				}
			).insert(ignore_permissions=True)

		card = posting_watch.days_left_open()

		self.assertEqual(
			card["value"], before + 1, "the forgotten day; an evening past midnight is a day at work"
		)
		self.assertEqual(card["route"], ["List", "Restaurant Shift"])
		self.assertEqual(card["route_options"]["status"], "open")

	def _failed(self, **values):
		batch = frappe.get_doc(
			{
				"doctype": "POS Posting Batch",
				"branch": BRANCH,
				"posting_date": "2020-01-05",
				"company": frappe.db.get_value("Branch", BRANCH, "company"),
				"status": "Failed",
				"accounting_status": "Failed",
				"stock_status": "Failed",
				"error": "the books are closed",
				**values,
			}
		)
		return batch.insert(ignore_permissions=True).name

	def _warned(self) -> dict:
		return {row["key"]: row for row in posting_watch.warnings()}

	def test_the_home_page_is_told_what_failed_why_and_what_to_press(self):
		sales = self._failed()
		stock = self._failed(posting_date="2020-01-06", accounting_status="Posted")

		warned = self._warned()

		self.assertIn(BRANCH, warned[sales]["title"])
		self.assertEqual(warned[sales]["detail"], "the books are closed")
		self.assertEqual(warned[sales]["action"]["args"], {"branch": BRANCH})
		self.assertTrue(callable(frappe.get_attr(warned[sales]["action"]["method"])))
		self.assertNotEqual(warned[stock]["title"].split(BRANCH)[0], warned[sales]["title"].split(BRANCH)[0])

	def test_and_of_a_day_left_open(self):
		opened = add_to_date(now_datetime(), days=-400)
		day = frappe.get_doc(
			{
				"doctype": "Restaurant Shift",
				"title": "Watch",
				"branch": BRANCH,
				"shift_date": opened.date(),
				"shift_type": "full_day",
				"status": "open",
				"opened_by": "Administrator",
				"opened_at": opened,
			}
		).insert(ignore_permissions=True)

		self.assertIn(BRANCH, self._warned()[day.name]["title"])

	def test_only_to_who_reads_the_batches_and_only_of_their_branches(self):
		name = self._failed()
		with patch.object(posting_watch.reporting, "branches", return_value=["Somewhere else"]):
			self.assertNotIn(name, self._warned())

		frappe.set_user(_make_cashier())
		self.assertEqual(posting_watch.warnings(), [])

	def test_a_failed_batch_is_counted_and_opens_the_failed_list(self):
		card = posting_watch.failed_batches()

		self.assertEqual(card["value"], frappe.db.count("POS Posting Batch", {"status": "Failed"}))
		self.assertEqual(
			(card["route"], card["route_options"]), (["List", "POS Posting Batch"], {"status": "Failed"})
		)

	def test_stock_below_zero_is_counted_in_the_branches_warehouses_only(self):
		warehouse = frappe.db.get_value("Branch", BRANCH, "default_warehouse")
		with patch.object(frappe.db, "count", return_value=3) as counted:
			card = posting_watch.negative_stock()

		self.assertEqual(card["value"], 3)
		doctype, filters = counted.call_args.args
		self.assertEqual(doctype, "Bin")
		self.assertIn(warehouse, filters["warehouse"][1])
		self.assertEqual(filters["actual_qty"], ("<", 0))

	def test_the_scheduler_card_says_off_stopped_or_running(self):
		with patch("frappe.utils.scheduler.is_scheduler_disabled", return_value=True):
			self.assertEqual(posting_watch.scheduler_state(), "Scheduler off")

		with patch("frappe.utils.scheduler.is_scheduler_disabled", return_value=False):
			self._last_ran(add_to_date(now_datetime(), hours=-3))
			self.assertTrue(posting_watch.scheduler_state().startswith("Scheduler stopped since"))

			self._last_ran(now_datetime())
			self.assertEqual(posting_watch.scheduler_state(), "Scheduler running")

	def _last_ran(self, moment):
		"""Every job as last run at ``moment`` — rolled back with the test."""
		for name in frappe.get_all("Scheduled Job Type", filters={"stopped": 0}, pluck="name"):
			frappe.db.set_value("Scheduled Job Type", name, "last_execution", moment, update_modified=False)

	def test_a_cashier_sees_none_of_it(self):
		frappe.set_user(_make_cashier())
		for card in (api.failed_batches, api.days_left_open, api.negative_stock, api.scheduler_state):
			with self.subTest(card=card.__name__), self.assertRaises(frappe.PermissionError):
				card()
