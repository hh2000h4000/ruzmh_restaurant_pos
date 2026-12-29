# Copyright (c) 2026, RPOS and contributors
# For license information, please see license.txt

"""A report's day is the branch's own, from opening to close (`D-468`).

The whole evening through the real endpoints is in `test_a_day_at_the_till`;
these hold where one day ends and the next begins.
"""

import unittest
from datetime import date, datetime
from unittest.mock import patch

import frappe

from restaurant_pos.utils import reporting

FIFTH, SIXTH, SEVENTH = date(2026, 3, 5), date(2026, 3, 6), date(2026, 3, 7)


def _at(day: int, hour: int, minute: int = 0) -> datetime:
	return datetime(2026, 3, day, hour, minute)


def _period(first, last, *shifts, now=None, **options) -> reporting.Period:
	rows = [frappe._dict(branch=b, opened_at=opened, closed_at=closed) for b, opened, closed in shifts]
	with (
		patch.object(reporting.frappe, "get_all", return_value=rows),
		patch.object(reporting, "now_datetime", return_value=now or _at(20, 12)),
	):
		return reporting.Period(first, last, **options)


class TestTheBusinessDay(unittest.TestCase):
	def test_an_evening_that_closes_at_three_is_one_day(self):
		evening = ("A", _at(5, 16), _at(6, 3))
		period = _period(FIFTH, FIFTH, evening)

		self.assertTrue(period.holds("A", _at(5, 23, 50)))
		self.assertTrue(period.holds("A", _at(6, 2, 59)))
		self.assertTrue(period.holds("A", _at(6, 3)), "the closing's own moment")
		self.assertFalse(period.holds("A", _at(6, 3, 1)))
		self.assertEqual(period.day_of("A", _at(6, 2)), FIFTH)

	def test_the_next_day_starts_where_it_ended_and_nothing_falls_between(self):
		evening = ("A", _at(5, 16), _at(6, 3))
		first, second = _period(FIFTH, FIFTH, evening), _period(SIXTH, SIXTH, evening)

		for moment in (_at(6, 2, 59), _at(6, 3), _at(6, 3, 1), _at(6, 9), _at(6, 23, 59)):
			with self.subTest(moment=moment):
				self.assertEqual(first.holds("A", moment) + second.holds("A", moment), 1)

	def test_a_day_closed_before_midnight_is_the_calendar_s(self):
		period = _period(FIFTH, FIFTH, ("A", _at(5, 9), _at(5, 23)))

		self.assertTrue(period.holds("A", _at(5, 23, 59)))
		self.assertFalse(period.holds("A", _at(6, 0)))

	def test_a_day_forgotten_open_stops_at_twenty_four_hours_and_is_named(self):
		"""Still open, or closed at last two dates on: the sales of the week stay on their own dates."""
		for closed in (None, _at(7, 3)):
			with self.subTest(closed=closed):
				period = _period(FIFTH, SEVENTH, ("A", _at(5, 16), closed))
				self._stops(period)
				self.assertEqual(period.forgotten, [FIFTH])

	def test_a_shop_that_never_shuts_keeps_the_minutes_past_twenty_four_hours(self):
		period = _period(FIFTH, FIFTH, ("A", _at(5, 8), _at(6, 8, 10)))

		self.assertEqual(period.day_of("A", _at(6, 8, 5)), FIFTH)
		self.assertEqual(period.forgotten, [])

	def test_an_evening_still_open_is_whole_and_not_forgotten(self):
		period = _period(FIFTH, FIFTH, ("A", _at(5, 16), None), now=_at(6, 1))

		self.assertTrue(period.holds("A", _at(6, 0, 59)))
		self.assertEqual(period.forgotten, [])

	def test_after_midnight_today_is_still_the_open_evening(self):
		for opened, expected in ((_at(5, 16), FIFTH), (_at(6, 9), SIXTH), (_at(1, 9), SIXTH)):
			with (
				self.subTest(opened=opened),
				patch.object(
					reporting.frappe, "get_all", return_value=[frappe._dict(branch="A", opened_at=opened)]
				),
				patch.object(reporting, "getdate", return_value=SIXTH),
			):
				self.assertEqual(reporting.business_today(), expected)

	def test_a_branch_still_open_does_not_hold_its_neighbour_back(self):
		"""`D-492` — asked for the whole site, one café open past midnight kept every branch in yesterday."""
		rows = [frappe._dict(branch="A", opened_at=_at(5, 16)), frappe._dict(branch="B", opened_at=_at(6, 0))]
		with (
			patch.object(reporting.frappe, "get_all", return_value=rows),
			patch.object(reporting, "getdate", return_value=SIXTH),
		):
			self.assertEqual(reporting.business_today(["A"]), FIFTH)
			self.assertEqual(reporting.business_today(["B"]), SIXTH)

	def _stops(self, period) -> None:
		self.assertEqual(period.day_of("A", _at(6, 15)), FIFTH)
		self.assertEqual(period.day_of("A", _at(6, 17)), SIXTH)
		self.assertEqual(period.day_of("A", _at(7, 1)), SEVENTH)

	def test_each_branch_keeps_its_own_nights(self):
		period = _period(FIFTH, FIFTH, ("A", _at(5, 16), _at(6, 3)), ("B", _at(5, 16), _at(6, 1)))

		self.assertTrue(period.holds("A", _at(6, 2)))
		self.assertFalse(period.holds("B", _at(6, 2)))
		self.assertFalse(period.holds("C", _at(6, 0)))

	def test_by_date_midnight_divides(self):
		period = _period(FIFTH, FIFTH, ("A", _at(5, 16), _at(6, 3)), by_date=True)

		self.assertFalse(period.holds("A", _at(6, 0)))
		self.assertEqual(period.day_of("A", _at(6, 2)), SIXTH)
