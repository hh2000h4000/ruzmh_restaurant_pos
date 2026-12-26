# Copyright (c) 2026, RPOS and contributors
# For license information, please see license.txt

"""What every sales report over a period asks for, asked once.

Three reports walk the same path — which bills were settled in this window, in
this branch, of this order type, and which refunds were paid out against them —
and they must walk it identically or the item report and the day report will
disagree about the same fortnight. So the walk lives here (`CLAUDE.md` §5.5).

**The dating is `D-217`'s**, the same rule the drawer and the day already use: a
sale counts in the period its bill was settled, whatever day opened it, and a
refund counts in the period it was paid out, against a sale of any age.

**And a day is the branch's business day**, not the calendar's (`D-468`): `Period`.

Refs: FR-11.2, D-217, D-243, D-468
"""

from datetime import date, datetime, time, timedelta

import frappe
from frappe import _
from frappe.utils import add_days, flt, get_datetime, getdate, now_datetime

from restaurant_pos.utils.bulk import get_all_in
from restaurant_pos.utils.sale_doc import SALE

#: A bill that took money. Cancelled ones sold nothing.
SETTLED = "closed"

#: Between the last moment of one day and the first of the next: a bill paid in a
#: day's last second was on no report at all (`D-452`).
TICK = timedelta(microseconds=1)


def dates(filters) -> tuple[date, date]:
	"""The two days asked for, checked."""
	if not filters.from_date or not filters.to_date:
		frappe.throw(_("Choose the days to report on."))

	first, last = getdate(filters.from_date), getdate(filters.to_date)
	if first > last:
		frappe.throw(_("From Date cannot be after To Date."))
	return first, last


class Period:
	"""The days a report covers, each as long as the branch's own day was (`D-468`).

	A café opens in the afternoon and closes at three. Cut at midnight, that one
	evening was two half days on every report and matched no Z. So a day runs
	from its opening to its close and carries the date it was opened on; with no
	day open across it, midnight divides as it always did.

	**A day still running past the next date stops at twenty-four hours.** Somebody
	forgot to close it, and a week filed under last Thursday would hide the week.
	`forgotten` names those; one closed on the next date, however late, is whole.

	Each branch keeps its own nights, so nothing here is one pair of times:
	`reach` is wide enough for all of them, and `holds` decides.
	"""

	def __init__(self, first: date, last: date, *, by_date: bool = False):
		self.first, self.last = first, last
		#: Everything any branch's days could hold — for the query, not the answer.
		self.reach = [_midnight(first), _midnight(add_days(last, 2)) - TICK]
		self._nights, self.forgotten = ({}, []) if by_date else _nights(add_days(first, -1), last)
		self._spans: dict[str | None, tuple[datetime, datetime]] = {}
		branches = {branch for branch, _opened_on in self._nights}
		self._only = branches.pop() if len(branches) == 1 else None

	def span(self, branch: str | None) -> tuple[datetime, datetime]:
		"""The first and last moment of the period in this branch."""
		if branch not in self._spans:
			self._spans[branch] = (
				self._starts(branch, self.first),
				self._starts(branch, add_days(self.last, 1)) - TICK,
			)
		return self._spans[branch]

	def holds(self, branch: str | None, moment) -> bool:
		start, end = self.span(branch)
		return start <= get_datetime(moment) <= end

	def day_of(self, branch: str | None, moment) -> date:
		"""The business day a moment belongs to."""
		on = getdate(moment)
		return on if get_datetime(moment) >= self._starts(branch, on) else add_days(on, -1)

	def _starts(self, branch: str | None, on: date) -> datetime:
		"""When a date's trade begins: once the night before has closed."""
		closed = self._nights.get((branch or self._only, add_days(on, -1)))
		return closed + TICK if closed else _midnight(on)


def _nights(first: date, last: date) -> tuple[dict[tuple[str, date], datetime], list[date]]:
	"""When each day opened in this range closed, if past midnight; and those forgotten open."""
	nights, forgotten = {}, set()
	for day in frappe.get_all(
		"Restaurant Shift",
		filters={"opened_at": ("between", [_midnight(first), _midnight(add_days(last, 1)) - TICK])},
		fields=["branch", "opened_at", "closed_at"],
	):
		on = day.opened_at.date()
		closed = day.closed_at or now_datetime()
		if closed.date() > add_days(on, 1):
			forgotten.add(on)
			closed = day.opened_at + timedelta(days=1)
		if closed.date() > on:
			nights[(day.branch, on)] = max(closed, nights.get((day.branch, on), closed))
	return nights, sorted(forgotten)


def business_today() -> date:
	"""The date tonight's sales are under: yesterday's, while its day is still open."""
	yesterday = add_days(getdate(), -1)
	open_since = frappe.get_all("Restaurant Shift", filters={"status": "open"}, pluck="opened_at")
	return yesterday if yesterday in {opened.date() for opened in open_since} else getdate()


def _midnight(on: date) -> datetime:
	return datetime.combine(on, time.min)


def window(filters) -> Period:
	"""The reported period, in business days unless the calendar's were asked for."""
	return Period(*dates(filters), by_date=filters.count_day_by == "date")


def scope(filters) -> dict:
	"""The branch, the till and the order type, as filters on `Restaurant Order`.

	**The till is the device the bill was rung up on** (`D-279`) — three tills
	in one branch are three answers to «who sold this?», and every bill already
	carried its `pos_profile`. Here, so every report that walks settled bills
	offers it at once rather than fourteen of them learning it one by one.
	"""
	chosen = {}
	if filters.branch:
		chosen["branch"] = filters.branch
	if filters.pos_profile:
		chosen["pos_profile"] = filters.pos_profile
	if filters.order_type:
		chosen["order_type"] = filters.order_type
	return chosen


def settled_orders(filters, period: Period, fields: list[str]) -> list[frappe._dict]:
	"""Bills settled inside the period, in scope, with the fields asked for.

	`branch` and `closed_at` always come with them: they say which day it was.
	"""
	orders = frappe.get_all(
		"Restaurant Order",
		filters={
			**scope(filters),
			"status": SETTLED,
			"closed_at": ("between", period.reach),
			"sales_invoice": ("is", "set"),
		},
		fields=list(dict.fromkeys([*fields, "branch", "closed_at"])),
	)
	return [row for row in orders if period.holds(row.branch, row.closed_at)]


def refunds(filters, period: Period) -> list[frappe._dict]:
	"""Refunds paid out inside the period, against a sale of any age (`D-217`).

	Each with its `name`, its `branch` and when it was paid out (`at`). Scoped
	through the bill they reverse, because a credit note carries no branch of its
	own — the same walk `utils/returns` makes to find a refund's order.
	"""
	credits = frappe.get_all(
		SALE,
		filters={
			"is_return": 1,
			"docstatus": 1,
			"posting_date": ("between", [moment.date() for moment in period.reach]),
			"return_against": ("is", "set"),
		},
		fields=["name", "return_against", "posting_date", "posting_time"],
	)
	if not credits:
		return []

	branch_of = {
		row.sales_invoice: row.branch
		for row in get_all_in(
			"Restaurant Order",
			filters={
				**scope(filters),
				"sales_invoice": ("in", list({row.return_against for row in credits})),
			},
			fields=["sales_invoice", "branch"],
		)
	}

	found = []
	for row in credits:
		if row.return_against not in branch_of:
			continue
		branch = branch_of[row.return_against]
		at = _midnight(row.posting_date) + row.posting_time
		if period.holds(branch, at):
			found.append(frappe._dict(name=row.name, branch=branch, at=at))
	return found


def credit_notes(filters, period: Period) -> list[str]:
	"""The same refunds, by name alone."""
	return [row.name for row in refunds(filters, period)]


#: What `offers_on` reads from a bill.
OFFER_FIELDS = ["promotion", "promotion_amount", "promotion_split"]


def offers_on(order) -> dict[str, float]:
	"""Each offer on a bill and what it took off (`D-450`).

	A bill settled before the split was kept says one name and the whole, so it
	still reads that way.
	"""
	split = frappe.parse_json(order.promotion_split or "{}")
	if split:
		return {name: flt(amount) for name, amount in split.items() if flt(amount)}
	return (
		{order.promotion: flt(order.promotion_amount)}
		if order.promotion and flt(order.promotion_amount)
		else {}
	)


def paid_back(filters, period: Period) -> dict[str, float]:
	"""What each sale's guest was handed back inside the period, by the sale's invoice."""
	credits = credit_notes(filters, period)
	back: dict[str, float] = {}
	for note in (
		get_all_in(
			SALE,
			filters={"name": ("in", credits)},
			fields=["return_against", "rounded_total", "grand_total"],
		)
		if credits
		else []
	):
		back[note.return_against] = back.get(note.return_against, 0.0) + abs(
			flt(note.rounded_total or note.grand_total)
		)
	return back
