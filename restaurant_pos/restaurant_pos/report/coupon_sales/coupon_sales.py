# Copyright (c) 2026, RPOS and contributors
# For license information, please see license.txt

"""What each coupon — and each campaign — actually brought in (`D-248`).

The user's reason for wanting coupons was an influencer: *anyone who comes
through this person uses this code*. That only means something if the campaign
can be measured afterwards, so this is the measuring: how many bills carried a
code, what they came to, and what the offer behind them gave away.

**Grouped by campaign by default**, because that is the unit a marketing
decision is made about — one influencer may hold two hundred single-use codes,
and two hundred rows answer nothing. The per-code view is a tick away for the
case where a code is suspected of being shared.

**Only a code that took something off**, and only what its own offer took
(`D-450`): a second offer on the same bill is not the influencer's doing, and a
code typed onto a bill it did not fit brought nobody (`D-339`).

**Dated like all the money here** (`D-217`): a bill counts in the period it was
settled.

Refs: FR-11.2, D-217, D-248, D-450
"""

import frappe
from frappe import _
from frappe.utils import flt

from restaurant_pos.utils import reporting


def execute(filters=None):
	filters = frappe._dict(filters or {})
	from_date, to_date = reporting.window(filters)

	orders = reporting.settled_orders(
		filters, from_date, to_date, ["coupon", "total_amount", "sales_invoice", *reporting.OFFER_FIELDS]
	)
	used = [row for row in orders if row.coupon]
	if filters.campaign or filters.coupon:
		used = _narrowed(used, filters)

	rows = _tally(
		used, reporting.paid_back(filters, from_date, to_date), by_campaign=not filters.group_by_coupon
	)
	takings = sum(row["sales"] for row in rows)
	for row in rows:
		row["share"] = flt(row["sales"] / takings * 100, 2) if takings else 0.0

	return _columns(by_campaign=not filters.group_by_coupon), ([*rows, _total(rows)] if rows else rows)


def _narrowed(orders: list, filters) -> list:
	"""Only the codes the manager asked about."""
	wanted = frappe.get_all(
		"POS Coupon",
		filters={
			key: value for key, value in (("campaign", filters.campaign), ("name", filters.coupon)) if value
		},
		pluck="name",
	)
	return [row for row in orders if row.coupon in wanted]


def _tally(orders: list, back: dict[str, float], *, by_campaign: bool) -> list[dict]:
	if not orders:
		return []

	codes = {
		row.name: row
		for row in frappe.get_all(
			"POS Coupon",
			filters={"name": ("in", list({row.coupon for row in orders}))},
			fields=["name", "coupon_code", "campaign", "promotion"],
		)
	}

	tally: dict[str, dict] = {}
	for order in orders:
		code = codes.get(order.coupon)
		given = reporting.offers_on(order).get(code.promotion) if code else None
		if not given:
			continue

		key = (code.campaign or _("No campaign")) if by_campaign else code.name
		row = tally.setdefault(
			key,
			{
				"campaign": code.campaign,
				"promotion": code.promotion,
				"bills": 0,
				"sales": 0.0,
				"given": 0.0,
				"returns": 0.0,
			}
			| ({} if by_campaign else {"coupon": code.name, "coupon_code": code.coupon_code}),
		)
		row["bills"] += 1
		row["sales"] += flt(order.total_amount)
		row["given"] += given
		row["returns"] += back.get(order.sales_invoice, 0.0)

	for row in tally.values():
		_finish(row)

	return sorted(tally.values(), key=lambda row: row["sales"], reverse=True)


def _finish(row: dict) -> None:
	for figure in ("sales", "given", "returns"):
		row[figure] = flt(row[figure], 2)
	row["net"] = flt(row["sales"] - row["returns"], 2)
	row["average"] = flt(row["sales"] / row["bills"], 2)


def _total(rows: list[dict]) -> dict:
	"""Its own, because Frappe's total row adds the averages up (`D-244`)."""
	total = {
		"campaign": _("Period Total"),
		"share": 100.0,
		**{figure: sum(row[figure] for row in rows) for figure in ("bills", "sales", "given", "returns")},
	}
	_finish(total)
	return total


def _columns(*, by_campaign: bool) -> list[dict]:
	head = (
		[{"fieldname": "campaign", "label": _("Campaign"), "fieldtype": "Data", "width": 220}]
		if by_campaign
		else [
			{
				"fieldname": "coupon",
				"label": _("Coupon"),
				"fieldtype": "Link",
				"options": "POS Coupon",
				"width": 160,
			},
			{"fieldname": "campaign", "label": _("Campaign"), "fieldtype": "Data", "width": 180},
		]
	)

	return [
		*head,
		{
			"fieldname": "promotion",
			"label": _("Promotion", context="RPOS report"),
			"fieldtype": "Link",
			"options": "Restaurant Promotion",
			"width": 160,
		},
		{"fieldname": "bills", "label": _("Bills"), "fieldtype": "Int", "width": 90},
		{"fieldname": "sales", "label": _("Sales"), "fieldtype": "Currency", "width": 150},
		{"fieldname": "returns", "label": _("Refunded"), "fieldtype": "Currency", "width": 120},
		{"fieldname": "net", "label": _("Net"), "fieldtype": "Currency", "width": 140},
		{"fieldname": "given", "label": _("Given Away"), "fieldtype": "Currency", "width": 150},
		{"fieldname": "average", "label": _("Average Bill"), "fieldtype": "Currency", "width": 140},
		{"fieldname": "share", "label": _("Share of Sales %"), "fieldtype": "Float", "width": 140},
	]
