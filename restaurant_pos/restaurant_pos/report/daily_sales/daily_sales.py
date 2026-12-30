# Copyright (c) 2026, RPOS and contributors
# For license information, please see license.txt

"""A row per day — the report an owner reads to compare one week with the last.

Everything else the app reports is either **one day** (the drawer's X and Z) or
**no days at all** (`Item Sales` sums a period into dishes). Neither answers
"was Thursday better than last Thursday", which is the question a restaurant
runs on, so this is a line per day with the takings and the count.

**The average bill is takings over bills, not a mean of means.** Two days of
1000/10 and 500/20 average 50 a bill across the fortnight, not 37.50 — and the
total row has to say the first, so it is computed there rather than summed.

**The dating is `D-217`'s**, through `utils/reporting`: the same walk the item
report makes, so the two cannot disagree about the same fortnight.

**And the day is the branch's own**, from opening to close (`D-468`): what a café
sells at two in the morning is last evening's, as its Z report says. «By
Date» reads it the way the books do.

Refs: FR-11.2, D-217, D-244, D-468, D-496
"""

import frappe
from frappe import _
from frappe.utils import flt, formatdate

from restaurant_pos.utils import reporting
from restaurant_pos.utils.bulk import get_all_in
from restaurant_pos.utils.sale_doc import SALE

#: Weekdays as Python numbers them, in the order a Saudi week is read.
ARABIC_WEEKDAY = {
	6: "الأحد",
	0: "الإثنين",
	1: "الثلاثاء",
	2: "الأربعاء",
	3: "الخميس",
	4: "الجمعة",
	5: "السبت",
}


def execute(filters=None):
	filters = frappe._dict(filters or {})
	period = reporting.window(filters)

	orders = reporting.settled_orders(filters, period, ["sales_invoice"])
	invoices = money_of([row.sales_invoice for row in orders])
	refunds = reporting.refunds(filters, period)
	credits = money_of([row.name for row in refunds])

	days: dict[str, dict] = {}

	def line(on) -> dict:
		return days.setdefault(str(on), _day(on))

	for order in orders:
		money = invoices.get(order.sales_invoice)
		if money:
			add_sale(line(period.day_of(order.branch, order.closed_at)), money)

	for refund in refunds:
		day = line(period.day_of(refund.branch, refund.at))
		day["returns_count"] += 1
		day["returns"] += abs(reporting.billed(credits[refund.name]))

	rows = sorted(days.values(), key=lambda row: row["day"])
	for row in rows:
		finish(row)

	return _columns(), ([*rows, _total(rows)] if rows else rows), _forgotten(period)


def _forgotten(period: reporting.Period) -> str | None:
	"""Why a line here may differ from its Z, and where to read it whole."""
	days = [on for on in period.forgotten if period.first <= on <= period.last]
	if not days:
		return None
	return _(
		"Left open past the next date: {0}. Here their sales are counted by date after 24 hours; "
		"Business Days shows each one whole."
	).format("، ".join(formatdate(on) for on in days))


def _day(date) -> dict:
	return {
		"day": str(date),
		"weekday": ARABIC_WEEKDAY[date.weekday()],
		"bills": 0,
		"sales": 0.0,
		"tax": 0.0,
		"total": 0.0,
		"returns_count": 0,
		"returns": 0.0,
	}


def add_sale(day: dict, money) -> None:
	day["bills"] += 1
	day["sales"] += flt(money.net_total)
	day["tax"] += flt(money.total_taxes_and_charges)
	day["total"] += reporting.billed(money)


def money_of(invoices: list[str]) -> dict[str, frappe._dict]:
	if not invoices:
		return {}

	rows = get_all_in(
		SALE,
		filters={"name": ("in", invoices), "docstatus": 1},
		fields=["name", "net_total", "total_taxes_and_charges", "grand_total", "rounded_total"],
	)
	return {row.name: row for row in rows}


def finish(row: dict) -> None:
	row["net"] = flt(row["total"] - row["returns"], 2)
	row["average"] = flt(row["total"] / row["bills"], 2) if row["bills"] else 0.0
	for field in ("sales", "tax", "total", "returns"):
		row[field] = flt(row[field], 2)
	# What makes the sales and their VAT come to the total, halala for halala.
	row["rounding"] = flt(row["total"] - row["sales"] - row["tax"], 2)


def _total(rows: list[dict]) -> dict:
	"""The report's own total row, because Frappe's would add up the averages.

	Two days of 1000 over 10 bills and 500 over 20 average 50 a bill across the
	fortnight, not the 87.50 that summing 100 and 25 gives. So `add_total_row` is
	off and the last line is computed the way the question is asked.
	"""
	total = {"day": None, "weekday": _("Period Total")}
	for field in ("bills", "sales", "tax", "total", "returns_count", "returns"):
		total[field] = flt(sum(row[field] for row in rows), 2)

	finish(total)
	return total


def money_columns() -> list[dict]:
	"""What `add_sale` and `finish` work out: before VAT, the VAT, and what was taken."""
	return [
		{"fieldname": "sales", "label": _("Sales (excl. VAT)"), "fieldtype": "Currency", "width": 150},
		{"fieldname": "tax", "label": _("VAT"), "fieldtype": "Currency", "width": 120},
		{"fieldname": "rounding", "label": _("Rounding Difference"), "fieldtype": "Currency", "width": 110},
		{"fieldname": "total", "label": _("Total Taken"), "fieldtype": "Currency", "width": 140},
	]


def _columns() -> list[dict]:
	return [
		{"fieldname": "day", "label": _("Day"), "fieldtype": "Date", "width": 110},
		{"fieldname": "weekday", "label": _("Weekday"), "fieldtype": "Data", "width": 100},
		{"fieldname": "bills", "label": _("Bills"), "fieldtype": "Int", "width": 90},
		*money_columns(),
		{"fieldname": "returns_count", "label": _("Number of Returns"), "fieldtype": "Int", "width": 110},
		{"fieldname": "returns", "label": _("Refunded"), "fieldtype": "Currency", "width": 130},
		{"fieldname": "net", "label": _("Net"), "fieldtype": "Currency", "width": 140},
		{"fieldname": "average", "label": _("Average Bill"), "fieldtype": "Currency", "width": 130},
	]
