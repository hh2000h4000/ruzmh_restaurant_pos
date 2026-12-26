# Copyright (c) 2026, RPOS and contributors
# For license information, please see license.txt

"""What one line, and one split, can hold (`D-466`)."""

import frappe

from restaurant_pos.tests.test_order import ITEM, OrderTestBase
from restaurant_pos.utils import order as service
from restaurant_pos.utils import totals


class ALineHoldsSoMuch(OrderTestBase):
	def test_what_no_line_can_hold_is_refused(self):
		order = self._order()
		service.add_item(order, item=ITEM, qty=1)
		for qty in (0, -1, 0.0001, 10_000, 1e9, float("nan"), float("inf")):
			with self.subTest(qty=qty):
				with self.assertRaises(frappe.ValidationError):
					service.add_item(order, item=ITEM, qty=qty)
				with self.assertRaises(frappe.ValidationError):
					service.set_item_qty(order, item_idx=1, qty=qty)

	def test_weight_and_a_large_order_are_taken(self):
		order = self._order()
		self.assertEqual(service.add_item(order, item=ITEM, qty=0.25).qty, 0.25)
		self.assertEqual(service.add_item(order, item=ITEM, qty=500).qty, 500)

	def test_joined_adds_are_bounded_together(self):
		order = self._order()
		service.add_item(order, item=ITEM, qty=9_000, join=True)
		with self.assertRaises(frappe.ValidationError):
			service.add_item(order, item=ITEM, qty=1_000, join=True)

	def test_a_bill_is_not_split_between_a_million(self):
		self.assertEqual(len(totals.split_evenly(100, totals.MAX_WAYS)), totals.MAX_WAYS)
		with self.assertRaises(frappe.ValidationError):
			totals.split_evenly(100, 1_000_000)
