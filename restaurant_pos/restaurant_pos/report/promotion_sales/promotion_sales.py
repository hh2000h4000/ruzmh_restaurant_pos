# Copyright (c) 2026, RPOS and contributors
# For license information, please see license.txt

"""What each offer gave away, on how many bills (`D-274`).

`Coupon Sales` measures the offers a code unlocks, and `Sales Exceptions` leaves
offers out on purpose — an offer is the menu, not an exception (`D-247`). So an
automatic «20% on drinks, three to six» ran for a month with nobody able to say
what it cost or what it brought.

**Read from the bill's own record**, each offer with what it took off itself
(`D-450`): a bill two offers touched is a bill of both, and each carries its own
money. The engine is never re-run over months of bills whose offers may since
have changed. Bills settled before the split was kept name one offer, and the
whole discount sits with it.

**The last line counts each bill once**, so on such a bill it is less than the
lines above added up — which is right, and what a sum would have got wrong.

What came back of those bills in the period is beside what they sold: an offer
that fills a day with returns did not bring that money.

Refs: FR-11.2, BR-034, D-182, D-274, D-450
"""

import frappe
from frappe import _
from frappe.utils import flt

from restaurant_pos.utils import reporting


def execute(filters=None):
	filters = frappe._dict(filters or {})
	from_date, to_date = reporting.window(filters)

	back = reporting.paid_back(filters, from_date, to_date)
	offers: dict[str, dict] = {}
	total = _row(None)
	for order in reporting.settled_orders(
		filters, from_date, to_date, [*reporting.OFFER_FIELDS, "total_amount", "sales_invoice"]
	):
		taken = reporting.offers_on(order)
		for name, amount in taken.items():
			_add(offers.setdefault(name, _row(name)), order, amount, back)
		if taken:
			_add(total, order, sum(taken.values()), back)

	titles = (
		{
			row.name: row.title_ar or row.title
			for row in frappe.get_all(
				"Restaurant Promotion",
				filters={"name": ("in", list(offers))},
				fields=["name", "title", "title_ar"],
			)
		}
		if offers
		else {}
	)

	rows = sorted(offers.values(), key=lambda row: -row["given"])
	for row in rows:
		row["title"] = titles.get(row["promotion"], row["promotion"])
	if rows:
		rows.append(total | {"title": _("Period Total")})

	for row in rows:
		for figure in ("given", "sales", "returns"):
			row[figure] = flt(row[figure], 2)
		row["net"] = flt(row["sales"] - row["returns"], 2)
		row["average_given"] = flt(row["given"] / row["bills"], 2)
		before = row["sales"] + row["given"]
		row["share"] = flt(row["given"] / before * 100, 2) if before else 0.0
	return _columns(), rows


def _row(promotion: str | None) -> dict:
	return {"promotion": promotion, "bills": 0, "given": 0.0, "sales": 0.0, "returns": 0.0}


def _add(row: dict, order, given: float, back: dict[str, float]) -> None:
	row["bills"] += 1
	row["given"] += given
	row["sales"] += flt(order.total_amount)
	row["returns"] += back.get(order.sales_invoice, 0.0)


def _columns() -> list[dict]:
	return [
		{
			"fieldname": "promotion",
			"label": _("Offer"),
			"fieldtype": "Link",
			"options": "Restaurant Promotion",
			"width": 120,
		},
		{"fieldname": "title", "label": _("Title", context="RPOS report"), "fieldtype": "Data", "width": 200},
		{"fieldname": "bills", "label": _("Bills"), "fieldtype": "Int", "width": 80},
		{"fieldname": "given", "label": _("Given Away"), "fieldtype": "Currency", "width": 120},
		{"fieldname": "sales", "label": _("Sales of Those Bills"), "fieldtype": "Currency", "width": 150},
		{"fieldname": "returns", "label": _("Refunded"), "fieldtype": "Currency", "width": 110},
		{"fieldname": "net", "label": _("Net"), "fieldtype": "Currency", "width": 130},
		{"fieldname": "average_given", "label": _("Given a Bill"), "fieldtype": "Currency", "width": 110},
		{"fieldname": "share", "label": _("Discount %"), "fieldtype": "Percent", "width": 100},
	]
