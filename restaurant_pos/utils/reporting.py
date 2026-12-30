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
from restaurant_pos.utils.permissions import allowed_branches, allowed_companies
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

	def __init__(self, first: date, last: date, *, by_date: bool = False, among: list[str] | None = None):
		self.first, self.last = first, last
		#: Everything any branch's days could hold — for the query, not the answer.
		self.reach = [_midnight(first), _midnight(add_days(last, 2)) - TICK]
		self._nights, self.forgotten = ({}, []) if by_date else _nights(add_days(first, -1), last, among)
		self._spans: dict[str | None, tuple[datetime, datetime]] = {}
		self._begins: dict[tuple, datetime] = {}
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
		if (branch, on) not in self._begins:
			closed = self._nights.get((branch or self._only, add_days(on, -1)))
			self._begins[branch, on] = closed + TICK if closed else _midnight(on)
		return self._begins[branch, on]


def _nights(
	first: date, last: date, among: list[str] | None
) -> tuple[dict[tuple[str, date], datetime], list[date]]:
	"""When each day opened in this range closed, if past midnight; and those forgotten open.

	Of the reader's branches only (`D-492`): a report names the days left open, and
	named another branch's to a manager kept from it.
	"""
	nights, forgotten = {}, set()
	for day in frappe.get_all(
		"Restaurant Shift",
		filters={
			"opened_at": ("between", [_midnight(first), _midnight(add_days(last, 1)) - TICK]),
			**({"branch": ("in", among)} if among is not None else {}),
		},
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


def still_in_yesterday(among: list[str] | None = None) -> set[str]:
	"""The branches whose day opened yesterday and has not closed."""
	yesterday = add_days(getdate(), -1)
	running = frappe.get_all("Restaurant Shift", filters={"status": "open"}, fields=["branch", "opened_at"])
	return {
		day.branch
		for day in running
		if day.opened_at.date() == yesterday and (among is None or day.branch in among)
	}


def business_today(among: list[str] | None = None) -> date:
	"""The date tonight's sales are under: yesterday's, while its day is still open."""
	return add_days(getdate(), -1) if still_in_yesterday(among) else getdate()


def _midnight(on: date) -> datetime:
	return datetime.combine(on, time.min)


def window(filters) -> Period:
	"""The reported period, in business days unless the calendar's were asked for."""
	return Period(*dates(filters), by_date=filters.count_day_by == "date", among=branches(filters))


def branches(filters) -> list[str] | None:
	"""The branches this reader's report may cover; ``None`` when nothing narrows it (`D-492`).

	**Every report asks here**, whatever it reads. `frappe.get_all` answers with
	everybody's rows and the branch was a filter the reader could leave empty, so
	a manager kept to one branch read the takings of all of them. A branch of
	somebody else's is refused, not quietly left out: an empty report reads as a
	branch that sold nothing.
	"""
	allowed = allowed_branches()
	if filters.branch:
		if allowed is not None and filters.branch not in allowed:
			frappe.throw(
				_("You do not have access to branch {0}.").format(filters.branch), frappe.PermissionError
			)
		chosen = {filters.branch}
	else:
		chosen = allowed

	companies = _companies(filters)
	if companies is not None:
		its_own = branches_with_tills(companies)
		chosen = its_own if chosen is None else chosen & its_own
	return None if chosen is None else sorted(chosen)


def _companies(filters) -> set[str] | None:
	"""The companies to keep to; ``None`` where there is one, which is nearly everywhere.

	A company is named by the simple screens, never by the desk's own filters.
	"""
	if frappe.db.count("Company") < 2:
		return None
	allowed = allowed_companies()
	if not filters.company:
		return allowed
	if allowed is not None and filters.company not in allowed:
		frappe.throw(
			_("You do not have access to company {0}.").format(filters.company), frappe.PermissionError
		)
	return {filters.company}


def branches_with_tills(companies: set[str] | None = None) -> set[str]:
	from restaurant_pos.utils.order import branch_of_profile

	of = {"company": ("in", list(companies))} if companies is not None else {}
	tills = frappe.get_all("POS Profile", filters=of, pluck="name")
	return {branch for till in tills if (branch := branch_of_profile(till))}


def may_read(report: str) -> bool:
	"""Whether this reader is given a report, as its own roles say."""
	return frappe.get_doc("Report", report).is_permitted()


def assert_may_read(report: str) -> None:
	if not may_read(report):
		frappe.throw(_("You may not read the report {0}.").format(_(report)), frappe.PermissionError)


def assert_every_branch() -> None:
	"""For a figure that is the whole company's and has no branch to narrow it by."""
	if allowed_branches() is not None:
		frappe.throw(
			_("This report covers every branch, and you have access to some of them only."),
			frappe.PermissionError,
		)


def scope(filters) -> dict:
	"""The branch, the till and the order type, as filters on `Restaurant Order`.

	**The till is the device the bill was rung up on** (`D-279`) — three tills
	in one branch are three answers to «who sold this?», and every bill already
	carried its `pos_profile`. Here, so every report that walks settled bills
	offers it at once rather than fourteen of them learning it one by one.
	"""
	chosen = {}
	within = branches(filters)
	if within is not None:
		chosen["branch"] = ("in", within)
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
		back[note.return_against] = back.get(note.return_against, 0.0) + abs(billed(note))
	return back


def billed(invoice) -> float:
	"""What the guest was asked for: after the rounding, where the site rounds (`D-496`).

	Every report's money goes through here. Half of them once read the figure before
	the rounding, and two pages of one month differed by a few halalas.
	"""
	return flt(invoice.rounded_total or invoice.grand_total)
