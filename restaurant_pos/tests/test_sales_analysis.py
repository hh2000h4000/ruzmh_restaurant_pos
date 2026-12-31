# Copyright (c) 2026, RPOS and contributors
# For license information, please see license.txt

"""However it is grouped, it is the same money the other reports say (`D-503`)."""

from unittest.mock import patch

import frappe
from frappe.utils import add_days, flt, get_datetime, today

from restaurant_pos.restaurant_pos.report.daily_sales import daily_sales
from restaurant_pos.restaurant_pos.report.item_sales import item_sales
from restaurant_pos.restaurant_pos.report.payment_types import payment_types
from restaurant_pos.restaurant_pos.report.sales_analysis import sales_analysis as report
from restaurant_pos.tests.test_drawer_variances import _another_method
from restaurant_pos.tests.test_order import ITEM
from restaurant_pos.tests.test_payment import CASH
from restaurant_pos.tests.test_shift import ShiftTestBase
from restaurant_pos.utils import order as orders
from restaurant_pos.utils import payment
from restaurant_pos.utils import shift as service
from restaurant_pos.utils.sale_doc import SALE

DAY = {"from_date": today(), "to_date": today()}


class TestTheSameMoneyEveryWay(ShiftTestBase):
	def setUp(self):
		super().setUp()
		self.entry = service.open_till(pos_profile=self.profile, opening_floats={CASH: 100})["entry"]
		self._charge_vat()

	def _run(
		self, group_by: str, figures: str = "bills,qty,sales,tax,rounding,total", across: str = "", **more
	):
		return report.execute({**DAY, "group_by": group_by, "figures": figures, "across": across, **more})

	def _lines(self, group_by: str, **more) -> tuple[list[dict], dict]:
		*rows, total = self._run(group_by, **more)[1]
		return rows, total

	def _paid_two_ways(self):
		order = self._order()
		orders.add_item(order, item=ITEM, qty=1)
		order.reload()
		# Left behind by the test before: the payment commits.
		card = "RPOS test card"
		second = card if frappe.db.exists("Mode of Payment", card) else _another_method(self.profile)
		part = flt(order.total_amount / 3, 2)
		paid = [
			{"method": CASH, "amount": part},
			{"method": second, "amount": flt(order.total_amount - part, 2)},
		]
		with patch.object(payment, "_validate_methods"):
			payment.process_payment(order, payments=paid)
		order.reload()
		return order, part, second

	def test_every_grouping_adds_up_to_the_day(self):
		self._refund_one(self._sold_by(frappe.session.user))
		self._sold_by(frappe.session.user)
		day = daily_sales.execute(DAY)[1][-1]
		self.assertGreater(day["tax"], 0)

		for name in report.DIMENSIONS:
			with self.subTest(group_by=name):
				rows, total = self._lines(name)
				self.assertAlmostEqual(total["total"], day["net"], places=2)
				self.assertEqual(total["bills"], day["bills"])
				for figure in ("qty", "sales", "tax", "rounding", "total"):
					self.assertAlmostEqual(
						sum(row[figure] for row in rows), total[figure], places=2, msg=figure
					)

	def test_a_bill_paid_two_ways_is_shared_as_it_was_paid(self):
		order, part, second = self._paid_two_ways()

		rows, _total = self._lines("invoice,payment")
		mine = {row["payment"]: row for row in rows if row["invoice"] == order.sales_invoice}
		self.assertAlmostEqual(mine[CASH]["total"], part, places=2)
		self.assertAlmostEqual(mine[second]["total"], flt(order.total_amount) - part, places=2)
		self.assertAlmostEqual(mine[CASH]["qty"] + mine[second]["qty"], 1, places=2)
		self.assertEqual(self._lines("payment")[1]["bills"], self._lines("invoice")[1]["bills"])

		columns, table, message = self._run("item", across="payment")
		self.assertIn("paid two ways", message)
		took = {row["method"]: row["net"] for row in payment_types.execute(DAY)[1]}
		for column in columns:
			if column["fieldname"].startswith("across_"):
				self.assertAlmostEqual(table[-1][column["fieldname"]], took[column["label"]], places=2)

	def test_a_year_read_in_batches_is_the_same_year(self):
		self._paid_two_ways()
		self._sold_by(frappe.session.user)
		asked = {"figures": ",".join(report.FIGURES), "across": "payment", "levels": 1}
		whole = self._run("day,shift,invoice,item", **asked)
		with patch.object(report, "BATCH", 1):
			self.assertEqual(self._run("day,shift,invoice,item", **asked), whole)

	def test_too_many_lines_are_refused_as_soon_as_they_are_too_many(self):
		self._sold_by(frappe.session.user)
		self._sold_by(frappe.session.user)
		with patch.object(report, "MOST_ROWS", 1), self.assertRaises(frappe.ValidationError):
			self._run("invoice")

	def test_rounding_dish_by_dish_does_not_move_a_halala_between_the_methods(self):
		"""100 in cash and 30 by card read 100.01 and 29.99, on a real bill."""
		rows = [
			dict.fromkeys(report.SUMS, 0.0) | {"sales": sales, "tax": tax, "total": flt(sales + tax, 2)}
			for sales, tax in ((83.48, 12.52), (17.14, 2.57), (8.94, 1.35), (3.48, 0.52))
		]
		shared = report._by_payment(rows, [("Cash", 100.0), ("mada", 30.0)])
		for method, took in (("Cash", 100.0), ("mada", 30.0)):
			mine = [row for row in shared if row["payment"] == method]
			self.assertAlmostEqual(sum(row["total"] for row in mine), took, places=6)
			self.assertAlmostEqual(sum(row["sales"] + row["tax"] for row in mine), took, places=6)
		for at, row in enumerate(rows):
			parts = shared[at * 2 : at * 2 + 2]
			for figure in ("sales", "tax", "total"):
				self.assertAlmostEqual(sum(part[figure] for part in parts), row[figure], places=6)

	def test_a_shift_s_lines_are_its_z_s(self):
		self._refund_one(self._sold_by(frappe.session.user))
		rows, _total = self._lines("shift")
		mine = next(row for row in rows if row["shift"] == self.entry)
		self.assertAlmostEqual(mine["total"], service.summarise_till(self.entry)["net_sales"], places=2)

	def test_the_cost_is_the_item_report_s_and_only_for_who_may_read_it(self):
		self._sold_by(frappe.session.user)
		theirs = item_sales.execute({**DAY, "show_cost": 1})[1][-1]
		ours = self._run("item", "cost,profit,margin")[1][-1]
		for figure in ("cost", "profit", "margin"):
			self.assertAlmostEqual(ours[figure], theirs[figure], places=2, msg=figure)

		with self.patch_right(False):
			columns, rows, message = self._run("item", "sales,cost,profit,margin")
		self.assertEqual([column["fieldname"] for column in columns], ["item", "sales"])
		self.assertFalse(set(rows[-1]) & set(report.COSTED))
		self.assertTrue(message)

	def patch_right(self, may: bool):
		return patch.object(report.reporting, "may_read", return_value=may)

	def test_a_bill_s_discount_is_all_on_its_lines(self):
		order = self._sold_by(frappe.session.user)
		came_off = {"discount_amount": 3.33, "loyalty_amount": 1.11}
		frappe.db.set_value("Restaurant Order", order.name, came_off)
		rows, _total = self._lines("invoice,item", figures="discount,manual_discount,loyalty")
		mine = [row for row in rows if row["invoice"] == order.sales_invoice]
		for figure, amount in (("discount", 3.33), ("loyalty", 1.11), ("manual_discount", 2.22)):
			self.assertAlmostEqual(sum(row[figure] for row in mine), amount, places=2, msg=figure)

	def test_each_level_says_what_is_in_it(self):
		"""A day over its shifts, over their bills, over their items."""
		self._refund_one(self._sold_by(frappe.session.user))
		self._sold_by(frappe.session.user)
		dims = ["day", "shift", "invoice", "item"]
		plain, total = self._lines(",".join(dims))
		*rows, last = self._run(",".join(dims), levels=1)[1]

		self.assertEqual(last, total)
		self.assertEqual([row["indent"] for row in rows[:4]], [0, 1, 2, 3])
		self.assertEqual(
			[
				{name: value for name, value in row.items() if name != "indent"}
				for row in rows
				if row["indent"] == 3
			],
			plain,
		)
		for depth, name in enumerate(dims):
			level = [row for row in rows if row["indent"] == depth]
			self.assertEqual({key for key in dims if key in level[0]}, set(dims[: depth + 1]))
			for figure in ("qty", "sales", "tax", "rounding", "total"):
				self.assertAlmostEqual(sum(row[figure] for row in level), total[figure], places=2, msg=name)
		self.assertEqual(rows[0]["bills"], total["bills"])

	def test_half_past_midnight_ends_its_day(self):
		"""An evening reads 13:42 then 00:30, by the hour and by the minute."""
		tomorrow = add_days(today(), 1)
		for moment in (f"{tomorrow} 00:30:00", f"{today()} 13:42:59"):
			order = self._sold_by(frappe.session.user)
			frappe.db.set_value("Restaurant Order", order.name, "closed_at", moment)
		night = {(order.branch, get_datetime(today()).date()): get_datetime(f"{tomorrow} 01:00:00")}

		for name, times in (("time", ["13:42", "00:30"]), ("hour", ["13:00", "00:00"])):
			for dims in (f"day,{name}", name, f"{name},item"):
				with (
					self.subTest(group_by=dims),
					patch.object(report.reporting, "_nights", return_value=(night, [])),
				):
					read = [row[name] for row in self._lines(dims)[0]]
					self.assertEqual(list(dict.fromkeys(at for at in read if at in times)), times)
					self.assertEqual(read[-1], times[-1])

	def test_no_line_is_without_a_name(self):
		"""A bill with no table, no customer and no offer, and its rounding with no group."""
		self._sold_by(frappe.session.user)
		for dims in ("offer,item_group,item", "coupon,table,customer"):
			for row in self._run(dims, levels=1)[1][:-1]:
				named = [row[name] for name in dims.split(",")[: row["indent"] + 1]]
				self.assertTrue(all(named), named)

	def test_a_column_it_does_not_have_is_refused(self):
		for asked in (
			{"group_by": "owner"},
			{"figures": "valuation"},
			{"across": "item"},
			{"group_by": "payment", "across": "payment"},
		):
			with self.subTest(**asked), self.assertRaises(frappe.ValidationError):
				report.execute({**DAY, **asked})

	def test_with_nothing_chosen_it_opens_on_the_bills_and_their_items(self):
		self._sold_by(frappe.session.user)
		names = [column["fieldname"] for column in report.execute(dict(DAY))[0]]
		self.assertEqual(
			names, ["day", "shift", "invoice", "item", "qty", "price", "sales", "total", "cost", "profit"]
		)


class TestAskingForAClosedDrawersPaper(ShiftTestBase):
	def test_a_cashier_prints_the_open_one_and_only_a_reader_the_closed(self):
		from restaurant_pos.api import shift as api

		entry = service.open_till(pos_profile=self.profile, opening_floats={CASH: 100})["entry"]
		with (
			patch.object(api.printing, "receipt_printer", return_value="printer"),
			patch.object(api.printing, "enqueue_print") as queued,
			patch.object(api.reporting, "may_read", return_value=False),
		):
			self.assertIn(self.profile, api.print_till_report(entry)["message"])
			service.close_till(
				opening_entry=entry, counted={CASH: service.summarise_till(entry)["till_expected"]}
			)
			queued.reset_mock()
			self.assertRaises(frappe.PermissionError, api.print_till_report, entry)
			queued.assert_not_called()

			with patch.object(api.reporting, "may_read", return_value=True):
				api.print_till_report(entry)
			queued.assert_called_once_with(
				"print_shift_report", pos_profile=self.profile, opening_entry=entry
			)
