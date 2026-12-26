# Copyright (c) 2026, RPOS and contributors
# For license information, please see license.txt

"""Splitting and merging a bill the shop's own offer has touched (BR-067, `D-466`)."""

import frappe

from restaurant_pos.tests.test_promotions import PromotionTestBase
from restaurant_pos.utils import order as service


class AnOfferDoesNotLockTheBill(PromotionTestBase):
	def _three(self):
		order = self._bill(3)
		self.assertGreater(order.promotion_amount, 0)
		return order

	def test_each_side_is_offered_again_and_the_preview_says_so(self):
		self._promotion()
		order = self._three()
		before = order.total_amount
		rows = [{"idx": order.items[0].idx, "qty": 1}]

		preview = service.preview_split(order, rows)
		self.assertEqual(order.items[0].qty, 3, "a preview moves nothing")

		target = frappe.get_doc("Restaurant Order", service.split_order(order, rows)["target"])
		order.reload()
		self.assertGreater(target.promotion_amount, 0)
		self.assertAlmostEqual(order.total_amount, preview["source"]["total_amount"], places=2)
		self.assertAlmostEqual(target.total_amount, preview["target"]["total_amount"], places=2)
		self.assertAlmostEqual(order.total_amount + target.total_amount, before, delta=0.05)

	def test_an_offer_with_a_minimum_leaves_a_bill_too_small_for_it(self):
		order = self._bill(3)
		self._promotion(min_order_amount=order.subtotal)
		service.totals.calculate(order)
		order.save(ignore_permissions=True)
		self.assertGreater(order.promotion_amount, 0)
		rows = [{"idx": order.items[0].idx, "qty": 1}]

		preview = service.preview_split(order, rows)
		service.split_order(order, rows)
		order.reload()
		self.assertEqual(order.promotion_amount, 0)
		self.assertAlmostEqual(order.total_amount, preview["source"]["total_amount"], places=2)

	def test_two_offered_bills_merge(self):
		self._promotion()
		source, target = self._three(), self._bill(1)
		together = source.total_amount + target.total_amount

		service.merge_orders(source, target)
		target.reload()
		self.assertAlmostEqual(target.total_amount, together, delta=0.05)

	def test_a_coupon_is_not_lost_with_the_bill_that_closes(self):
		offer = self._promotion(requires_coupon=1)
		coupon = frappe.get_doc(
			{"doctype": "POS Coupon", "coupon_code": "RPOSTESTMERGE", "promotion": offer.name, "is_active": 1}
		).insert(ignore_permissions=True)
		source, target = self._bill(1), self._bill(1)
		source.db_set("coupon", coupon.name)

		with self.assertRaisesRegex(frappe.ValidationError, "coupon"):
			service.merge_orders(source, target)

		# The bill that stays keeps its own.
		service.merge_orders(target, source)
		source.reload()
		self.assertEqual(source.coupon, coupon.name)
