# Copyright (c) 2026, RPOS and contributors
# For license information, please see license.txt

"""A year is not closed over till sales the accounts do not have (`D-507`)."""

from unittest.mock import patch

import frappe
from erpnext.accounts.doctype.period_closing_voucher.period_closing_voucher import PeriodClosingVoucher
from frappe.utils import add_days, getdate, nowdate

from restaurant_pos.tests.test_order import BRANCH
from restaurant_pos.tests.test_posting import PostingTestBase
from restaurant_pos.utils import period_close, posting
from restaurant_pos.utils.sale_doc import SALE


class TestClosingThePeriod(PostingTestBase):
	def setUp(self):
		super().setUp()
		self.company = frappe.db.get_value("Branch", BRANCH, "company")

	def _waiting(self, until=None) -> list:
		found = period_close.unposted_days(self.company, until or nowdate())
		return [row for row in found if row.branch == BRANCH and row.date == getdate()]

	def _voucher(self, until=None):
		return frappe.get_doc(
			{
				"doctype": "Period Closing Voucher",
				"company": self.company,
				"period_end_date": until or nowdate(),
			}
		)

	def test_it_is_refused_over_a_sale_not_posted_and_names_the_branch(self):
		self._sold(qty=1)

		# ERPNext's own checks are not what is asked here; that ours is wired is.
		with (
			patch.object(PeriodClosingVoucher, "validate"),
			self.assertRaisesRegex(frappe.ValidationError, BRANCH),
		):
			self._voucher().run_method("validate")

	def test_a_period_that_ended_before_the_sale_is_not_held_by_it(self):
		self._sold(qty=1)

		self.assertTrue(self._waiting())
		self.assertFalse(self._waiting(add_days(nowdate(), -1)))

	def test_what_is_posted_holds_nothing(self):
		self._sold(qty=1)
		self._post()

		self.assertFalse(self._waiting())

	def test_a_posting_that_failed_still_holds_it_and_says_the_whole_amount(self):
		order = self._sold(qty=2)
		with patch.object(posting, "_post_stock", side_effect=frappe.ValidationError("no cost")):
			(batch,) = self._post()
		self.assertEqual((batch.accounting_status, batch.status), ("Posted", "Failed"))

		(row,) = self._waiting()
		paid = frappe.db.get_value(SALE, order.sales_invoice, ["rounded_total", "grand_total"])
		self.assertAlmostEqual(row.total, paid[0] or paid[1], places=2)

	def test_a_year_closed_over_the_sale_refuses_it_and_reopened_takes_it(self):
		"""What the demo met: the day was forgotten open and the year closed first."""
		self._sold(qty=1)
		closed = self._voucher()
		closed.name = "TEST-PCV-507"
		closed.docstatus = 1
		closed.db_insert()

		(batch,) = self._post()
		self.assertEqual((batch.accounting_status, batch.status), ("Failed", "Failed"))

		frappe.db.delete("Period Closing Voucher", {"name": closed.name})
		(batch,) = self._post()
		self.assertEqual(batch.status, "Posted", batch.error)
