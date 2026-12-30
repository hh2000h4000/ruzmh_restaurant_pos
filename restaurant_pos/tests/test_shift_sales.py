# Copyright (c) 2026, RPOS and contributors
# For license information, please see license.txt

"""A line per drawer, saying what its own Z says (`D-502`)."""

import frappe
from frappe.utils import today

from restaurant_pos.restaurant_pos.report.shift_sales import shift_sales as report
from restaurant_pos.tests.test_payment import CASH
from restaurant_pos.tests.test_shift import ShiftTestBase
from restaurant_pos.utils import shift as service


class TestTheShifts(ShiftTestBase):
	def _row(self, entry: str) -> dict | None:
		rows = report.execute({"from_date": today(), "to_date": today()})[1]
		return next((row for row in rows if row.get("opening") == entry), None)

	def _says_what_its_z_says(self, entry: str) -> dict:
		row, z = self._row(entry), service.summarise_till(entry)
		self.assertEqual(row["bills"], z["orders"]["closed"])
		self.assertEqual(row["returns_count"], z["returns_count"])
		for ours, theirs in (("total", "sales"), ("returns", "returns"), ("net", "net_sales")):
			self.assertAlmostEqual(row[ours], z[theirs], places=2, msg=ours)
		self.assertAlmostEqual(row["sales"] + row["tax"] + row["rounding"], row["total"], places=2)
		return row

	def test_a_drawer_reads_as_its_z_does_while_open_and_once_counted(self):
		entry = service.open_till(pos_profile=self.profile, opening_floats={CASH: 100})["entry"]
		self._refund_one(self._sold_by(frappe.session.user))

		row = self._says_what_its_z_says(entry)
		self.assertEqual((row["bills"], row["returns_count"]), (1, 1))
		self.assertIsNone(row.get("counted"))
		self.assertIsNone(row.get("closed_at"))

		expected = service.summarise_till(entry)["till_expected"]
		service.close_till(opening_entry=entry, counted={CASH: expected})
		row = self._says_what_its_z_says(entry)
		self.assertAlmostEqual(row["counted"], expected, places=2)
		self.assertTrue(row["closed_at"])

	def test_each_drawer_has_its_own_line_and_the_last_one_adds_them(self):
		first = service.open_till(pos_profile=self.profile, opening_floats={CASH: 100})["entry"]
		self._sold_by(frappe.session.user)
		service.close_till(
			opening_entry=first, counted={CASH: service.summarise_till(first)["till_expected"]}
		)
		second = service.open_till(pos_profile=self.profile, opening_floats={CASH: 100})["entry"]

		self.assertEqual(self._row(first)["bills"], 1)
		self.assertEqual(self._row(second)["bills"], 0)
		*lines, total = report.execute({"from_date": today(), "to_date": today()})[1]
		self.assertAlmostEqual(total["net"], sum(line["net"] for line in lines), places=2)
