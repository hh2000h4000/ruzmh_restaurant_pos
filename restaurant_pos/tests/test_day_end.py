# Copyright (c) 2026, RPOS and contributors
# For license information, please see license.txt

"""The day that closes itself at its branch's hour (`D-469`)."""

from datetime import datetime, timedelta
from unittest.mock import patch

import frappe

from restaurant_pos.tests.test_order import BRANCH
from restaurant_pos.tests.test_shift import ShiftTestBase
from restaurant_pos.utils import day_end
from restaurant_pos.utils import shift as service

FOUR = timedelta(hours=4)
FIELDS = (
	"rpos_auto_close_day",
	"rpos_auto_close_at",
	"rpos_auto_close_over_orders",
	"rpos_auto_close_drawers",
)


class TestTheDayThatClosesItself(ShiftTestBase):
	def setUp(self):
		super().setUp()
		self.kept = frappe.db.get_value("Branch", BRANCH, FIELDS, as_dict=True)
		self._set(1, "04:00:00", 0)

		self.day = service.open_till(pos_profile=self.profile)["shift"]
		# Opened yesterday at four in the afternoon; it is now four in the morning.
		self.now = datetime.combine(datetime.now().date(), datetime.min.time()) + FOUR + timedelta(minutes=2)
		self._opened_at(self.now - timedelta(hours=12))

	def tearDown(self):
		frappe.db.set_value("Branch", BRANCH, self.kept)
		super().tearDown()

	def _set(self, on, at, over_orders, drawers=1):
		values = (on, at, over_orders, drawers)
		frappe.db.set_value("Branch", BRANCH, dict(zip(FIELDS, values, strict=True)))

	def _opened_at(self, moment):
		frappe.db.set_value("Restaurant Shift", self.day, "opened_at", moment)

	def _run(self, now=None) -> list:
		"""What the office was told. Commits are the job's own, and not this suite's."""
		with (
			patch.object(day_end, "now_datetime", return_value=now or self.now),
			patch.object(day_end.bell, "ring_office") as ring,
			patch.object(frappe.db, "commit"),
			patch.object(frappe.db, "rollback"),
		):
			day_end.close_due()
		return [call.args[2:] for call in ring.call_args_list if call.args[1] == self.day]

	def _status(self):
		return frappe.db.get_value("Restaurant Shift", self.day, "status")

	def test_it_closes_with_its_drawer_and_says_it_was_the_system(self):
		told = self._run()

		day = frappe.get_doc("Restaurant Shift", self.day)
		self.assertEqual(day.status, "closed")
		self.assertTrue(day.closed_automatically)
		self.assertTrue(day.z_number)
		self.assertFalse(service._tills_of(self.day, status="Open"))
		self.assertEqual(len(told), 1)

	def test_an_open_drawer_waits_for_its_count_unless_the_branch_says_otherwise(self):
		self._set(1, "04:00:00", 1, drawers=0)

		self.assertEqual(len(self._run()), 1)
		self.assertEqual(self._status(), "open")
		self.assertTrue(service._tills_of(self.day, status="Open"), "nobody counted it, so nobody closed it")

		# Handed back in the morning: the next night closes the day.
		service.close_till(opening_entry=service._tills_of(self.day, status="Open")[0])
		self._run(self.now + timedelta(days=1))
		self.assertEqual(self._status(), "closed")

	def test_an_open_bill_holds_it_for_the_night_and_the_office_hears_once(self):
		order = self._open_bill()

		self.assertEqual(len(self._run()), 1)
		self.assertEqual(self._status(), "open")

		# Paid at last, mid-service: the day does not close under the cashier.
		frappe.db.set_value("Restaurant Order", order.name, "status", "cancelled")
		self.assertEqual(self._run(self.now + timedelta(minutes=30)), [])
		self.assertEqual(self._status(), "open")

		self._run(self.now + timedelta(days=1))
		self.assertEqual(self._status(), "closed")

	def test_over_open_bills_when_the_branch_says_so_and_the_bill_carries_over(self):
		self._set(1, "04:00:00", 1)
		order = self._open_bill()

		self._run()

		self.assertEqual(self._status(), "closed")
		self.assertNotIn(
			frappe.db.get_value("Restaurant Order", order.name, "status"), ("closed", "cancelled")
		)

	def test_not_before_its_hour_nor_a_day_opened_after_it(self):
		self._run(self.now - timedelta(minutes=5))
		self.assertEqual(self._status(), "open")

		self._opened_at(self.now - timedelta(minutes=1))
		self._run()
		self.assertEqual(self._status(), "open")

	def test_off_or_without_an_hour_nothing_closes(self):
		for setting in ((0, "04:00:00", 1), (1, None, 1)):
			with self.subTest(setting=setting):
				self._set(*setting)
				self._run()
				self.assertEqual(self._status(), "open")

	def test_midnight_is_an_hour(self):
		self._set(1, "00:00:00", 0)
		self._run(self.now - FOUR)
		self.assertEqual(self._status(), "closed")

	def test_hours_late_it_does_not_close_over_a_branch_that_is_selling(self):
		"""The server was off at four, or the owner set the hour at noon."""
		order = self._order()
		frappe.db.set_value("Restaurant Order", order.name, "status", "cancelled")
		late = self.now + timedelta(hours=8)
		sold = self.now + timedelta(hours=7)
		frappe.db.set_value("Restaurant Order", order.name, "creation", sold, update_modified=False)

		self._run(late)
		self.assertEqual(self._status(), "open")

		frappe.db.set_value("Restaurant Shift", self.day, "auto_close_tried_at", None)
		frappe.db.set_value(
			"Restaurant Order", order.name, "creation", self.now - FOUR, update_modified=False
		)
		self._run(late)
		self.assertEqual(self._status(), "closed")
