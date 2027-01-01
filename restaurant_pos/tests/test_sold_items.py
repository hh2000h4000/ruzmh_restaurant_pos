# Copyright (c) 2026, RPOS and contributors
# For license information, please see license.txt

"""An item taken off the menu does not take back what was sold of it (`D-508`)."""

from unittest.mock import patch

import frappe
from frappe.utils import add_days, nowdate

from restaurant_pos.tests.test_order import BRANCH, ITEM
from restaurant_pos.tests.test_posting import PostingTestBase
from restaurant_pos.tests.test_recipes import RECIPE
from restaurant_pos.utils import posting, returns
from restaurant_pos.utils.sale_doc import SALE, SALE_ITEM


class TestAnItemWithdrawnAfterItWasSold(PostingTestBase):
	def _withdraw(self, item=ITEM, **values):
		kept = frappe.db.get_value("Item", item, ["disabled", "end_of_life"], as_dict=True)
		self.addCleanup(frappe.db.set_value, "Item", item, kept)
		frappe.db.set_value("Item", item, values or {"disabled": 1})

	def _give_back(self, order):
		row = frappe.db.get_value(SALE_ITEM, {"parent": order.sales_invoice}, "name")
		return returns.create_return(order, items=[{"row": row, "qty": 1}], reason_code="goods_returned")

	def test_the_day_is_posted_whole_and_the_item_stays_withdrawn(self):
		ingredient = RECIPE[0][0]
		self._sold(qty=2)
		self._withdraw()
		self._withdraw(ingredient)

		(batch,) = self._post()

		self.assertEqual(batch.status, "Posted", batch.error)
		self.assertTrue(batch.sales_invoice and batch.stock_issue)
		for item in (ITEM, ingredient):
			self.assertEqual(frappe.get_cached_doc("Item", item).disabled, 1)

	def test_so_is_one_past_its_end_of_life_and_the_date_is_kept(self):
		yesterday = add_days(nowdate(), -1)
		self._sold(qty=1)
		self._withdraw(end_of_life=yesterday)

		(batch,) = self._post()

		self.assertEqual(batch.status, "Posted", batch.error)
		self.assertEqual(str(frappe.db.get_value("Item", ITEM, "end_of_life")), yesterday)

	def test_a_posting_that_fails_leaves_it_withdrawn(self):
		self._sold(qty=1)
		self._withdraw()
		with patch.object(posting, "_post_accounts", side_effect=frappe.ValidationError("no account")):
			(batch,) = self._post()

		self.assertEqual(batch.accounting_status, "Failed")
		self.assertEqual(frappe.db.get_value("Item", ITEM, "disabled"), 1)

	def test_a_bill_holding_it_is_paid(self):
		order = self._payable_order(qty=1)
		self._withdraw()
		self._withdraw(RECIPE[0][0])

		self._pay(order)

		order.reload()
		self.assertEqual(frappe.db.get_value(SALE, order.sales_invoice, "docstatus"), 1)

	def test_and_it_is_given_back(self):
		order = self._sold(qty=1)
		self._withdraw()

		self._give_back(order)

		self.assertTrue(
			frappe.db.exists(SALE, {"return_against": order.sales_invoice, "docstatus": 1, "is_return": 1})
		)


class TestAPostingThatNeverStarted(PostingTestBase):
	"""The day was closed and its job was lost: no batch, so nothing failed and nothing rang."""

	def _open_days(self) -> list[str]:
		return frappe.get_all("Restaurant Shift", {"branch": BRANCH, "status": "open"}, pluck="name")

	def _claimed(self, order):
		return frappe.db.get_value(SALE, order.sales_invoice, "rpos_posting_batch")

	def test_the_hourly_retry_posts_a_branch_with_no_day_open(self):
		order = self._sold(qty=1)
		for day in self._open_days():
			frappe.db.set_value("Restaurant Shift", day, "status", "closed")

		posting.retry_unfinished()

		self.assertEqual(frappe.db.get_value(posting.BATCH, self._claimed(order), "status"), "Posted")

	def test_and_the_dates_before_the_day_now_open_and_not_its_own(self):
		old, new = self._sold(qty=1), self._sold(qty=1)
		frappe.db.set_value(SALE, old.sales_invoice, "posting_date", add_days(nowdate(), -1))
		for day in self._open_days():
			frappe.db.set_value("Restaurant Shift", day, "opened_at", f"{nowdate()} 00:00:01")

		posting.retry_unfinished()

		self.assertTrue(self._claimed(old))
		self.assertFalse(self._claimed(new))
