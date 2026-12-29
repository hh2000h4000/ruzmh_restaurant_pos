# Copyright (c) 2026, RPOS and contributors
# For license information, please see license.txt

"""Our reports as Ruzmh's simple screens show them (`docs/19`, `D-494`).

Ruzmh reads one hook, `simple_screens_reports`, and nothing here imports it: a
site without it simply never asks. **No figure is worked out twice** — the
reports run as they are, and the "Today" page walks the same bills with the same
functions they use.

**Everything here answers for the reader**, never trusting the screen that asks:
the branches through `reporting.branches`, the right through the report itself.

Refs: FR-11.2, D-492, D-494
"""

from datetime import timedelta

import erpnext
import frappe
from frappe import _
from frappe.query_builder.functions import Sum
from frappe.utils import add_days, cint, flt, get_datetime, getdate, now_datetime

from restaurant_pos.restaurant_pos.report.daily_sales.daily_sales import money_of
from restaurant_pos.restaurant_pos.report.item_sales.item_sales import dishes
from restaurant_pos.utils import reporting
from restaurant_pos.utils.order import branch_of_profile
from restaurant_pos.utils.sale_doc import SALE

HERE = "restaurant_pos.utils.report_catalog"
TOP = 5
CHOICES = 20


def _link(doctype: str, label: str) -> dict:
	return {"definition": {"kind": "link", "doctype": doctype, "label": label}}


def _check(label: str, default: int = 0) -> dict:
	return {"definition": {"kind": "check", "label": label, "default": default}}


BRANCH = {"branch": _link("Branch", "Branch")}
DEVICE = {"pos_profile": _link("POS Profile", "Cashier Device")}
ORDER_TYPE = {
	"order_type": {
		"definition": {"kind": "link", "label": "Order Type", "options_from": f"{HERE}.order_types"}
	}
}
DAY = {
	"count_day_by": {
		"definition": {
			"kind": "select",
			"label": "Count the Day",
			"options": [
				{"value": "business_day", "label": "By Business Day"},
				{"value": "date", "label": "By Date"},
			],
			"default": "business_day",
		}
	}
}
SALES = {**BRANCH, **DEVICE, **ORDER_TYPE}


def _report(name: str, options: dict, **more) -> dict:
	"""One report; the last line of each is its own total, because ratios do not add up."""
	return {
		"report": name,
		"label": name,
		"filters": "period",
		"period": "this_month",
		"options": options,
		"total_in_rows": True,
		**more,
	}


def catalog() -> dict:
	"""What Ruzmh's menu is built from, on every page: no database here."""
	return {
		"version": 1,
		"today": f"{HERE}.today",
		"overview": f"{HERE}.overview",
		"not_posted": f"{HERE}.not_posted",
		"reports": {
			# `not_added`: where the report writes the word "Total" for the desk;
			# Ruzmh writes its own in the first column.
			"pos-daily-sales": _report("Daily Sales", {**SALES, **DAY}, not_added=("weekday",)),
			"pos-item-sales": _report(
				"Item Sales",
				{
					**SALES,
					"item_group": _link("Item Group", "Item Group"),
					"group_by_item_group": _check("One row per group, not per dish"),
					"show_cost": _check("Show cost and profit"),
					"combos_as_meals": _check("Combos as meals"),
					**DAY,
				},
			),
			"pos-payment-types": _report("Payment Types", {**SALES, **DAY}),
			"pos-staff-sales": _report("Staff Sales", {**SALES, **DAY}, not_added=("staff_name",)),
			"pos-drawer-variances": _report(
				"Drawer Variances",
				{
					**BRANCH,
					**DEVICE,
					"cashier": {
						"definition": {
							"kind": "link",
							"label": _("Cashier", context="RPOS report"),
							"options_from": f"{HERE}.cashiers",
						}
					},
					"only_differences": _check("Differences only", 1),
					"by_cashier": _check("By cashier"),
					**DAY,
				},
			),
			"pos-business-days": _report("Business Days", BRANCH, not_added=("status",)),
		},
	}


def today(branch: str | None = None) -> str:
	"""The date tonight's sales are under, in this branch or in the reader's."""
	return str(reporting.business_today(reporting.branches(frappe._dict(branch=branch))))


def overview(company: str | None = None, branch: str | None = None) -> dict:
	"""The business day so far, and the same day last week up to this hour.

	Worked out when the page is opened. Each branch is read for its own day: one
	still open after midnight is in yesterday's while its neighbour is in today's.
	"""
	reporting.assert_may_read("Daily Sales")
	filters = frappe._dict(company=company, branch=branch)
	within = reporting.branches(filters)
	bills, returns = _so_far(filters, within)
	before, before_returns = _so_far(filters, within, days_ago=7)

	sales, returned = _sum(bills), _sum(returns)
	return {
		"date": str(reporting.business_today(within)),
		"currency": erpnext.get_company_currency(company) if company else erpnext.get_default_currency(),
		"branches": [
			{"value": name, "label": name}
			for name in _branches(reporting.branches(frappe._dict(company=company)))
		],
		"net_sales": flt(sales - returned, 2),
		"bills": len(bills),
		"average_bill": flt(sales / len(bills), 2) if bills else 0.0,
		"returns": {"count": len(returns), "amount": returned},
		"same_day_last_week": {"net_sales": flt(_sum(before) - _sum(before_returns), 2)},
		"open_drawers": _open_drawers(within),
		"top_items": [
			{"item": row["item_name"], "qty": row["net_qty"], "amount": row["amount"]}
			for row in dishes([row.name for row in bills], [row.name for row in returns])
			if row["net_qty"] > 0
		][:TOP],
		"by_hour": _by_hour(bills, returns),
	}


def _so_far(filters, within: list[str] | None, days_ago: int = 0) -> tuple[list, list]:
	"""The bills and the refunds of each branch's running day, that many days back.

	Each with its invoice (`name`), its `amount` and its `hour` from the midnight
	the day is dated by: one in the morning is the twenty-fifth.
	"""
	late, calendar = reporting.still_in_yesterday(within), getdate()
	until = now_datetime() - timedelta(days=days_ago)
	period = reporting.Period(add_days(calendar, -1 - days_ago), add_days(calendar, -days_ago), among=within)

	def running(found: list[tuple]) -> list[frappe._dict]:
		money = money_of([name for name, _branch, _at in found])
		rows = []
		for name, branch, at in found:
			at = get_datetime(at)
			day = add_days(calendar, -days_ago - (branch in late))
			if name in money and at <= until and period.day_of(branch, at) == day:
				hour = (at.date() - day).days * 24 + at.hour
				rows.append(frappe._dict(name=name, amount=abs(reporting.billed(money[name])), hour=hour))
		return rows

	orders = reporting.settled_orders(filters, period, ["sales_invoice"])
	return (
		running([(row.sales_invoice, row.branch, row.closed_at) for row in orders]),
		running([(row.name, row.branch, row.at) for row in reporting.refunds(filters, period)]),
	)


def _sum(rows: list) -> float:
	return flt(sum(row.amount for row in rows), 2)


def _by_hour(bills: list, returns: list) -> list[dict]:
	"""Net takings by the hour, in the order the day ran: 22, 23, 0, 1."""
	hours: dict[int, float] = {}
	for rows, sign in ((bills, 1), (returns, -1)):
		for row in rows:
			hours[row.hour] = hours.get(row.hour, 0.0) + sign * row.amount
	if not hours:
		return []
	return [
		{"hour": hour % 24, "amount": flt(hours.get(hour, 0.0), 2)}
		for hour in range(min(hours), max(hours) + 1)
	]


def _open_drawers(within: list[str] | None) -> int:
	tills = frappe.get_all(
		"POS Opening Entry", filters={"status": "Open", "docstatus": 1}, pluck="pos_profile"
	)
	return sum(within is None or branch_of_profile(till) in within for till in tills)


def _branches(within: list[str] | None) -> list[str]:
	"""The branches to choose from: those with a till, for whoever reads them all."""
	return within if within is not None else sorted(reporting.branches_with_tills())


def order_types(query: str = "") -> list[dict]:
	"""The order types by the name the reader's language gives them, not by their code."""
	reporting.assert_may_read("Daily Sales")
	named = [
		{"value": row.name, "label": (row.title_ar if frappe.local.lang == "ar" else None) or row.title}
		for row in frappe.get_all(
			"Restaurant Order Type", fields=["name", "title", "title_ar"], order_by="name asc"
		)
	]
	return [row for row in named if query.lower() in row["label"].lower()][:CHOICES]


def cashiers(query: str = "") -> list[dict]:
	"""Whoever has closed a drawer in the reader's branches, not every user of the site."""
	reporting.assert_may_read("Drawer Variances")
	within = reporting.branches(frappe._dict())
	closed = frappe.get_all(
		"POS Closing Entry", filters={"docstatus": 1}, fields=["user", "pos_profile"], distinct=True
	)
	theirs = {row.user for row in closed if within is None or branch_of_profile(row.pos_profile) in within}
	if not theirs:
		return []
	return [
		{"value": user.name, "label": user.full_name or user.name}
		for user in frappe.get_all(
			"User",
			filters={"name": ("in", list(theirs))},
			or_filters={"name": ("like", f"%{query}%"), "full_name": ("like", f"%{query}%")},
			fields=["name", "full_name"],
			order_by="full_name asc",
			limit=CHOICES,
		)
	]


def not_posted(company: str, from_date, to_date) -> dict:
	"""How many dates of till sales the company's own registers do not have yet, and their VAT.

	The whole company's, as the VAT summary it is said beside is. Read off what
	reached the books and not off the batch: a batch that failed is still missing.
	"""
	invoice = frappe.qb.DocType(SALE)
	days = (
		frappe.qb.from_(invoice)
		.select(invoice.posting_date, Sum(invoice.base_total_taxes_and_charges))
		.where(invoice.company == company)
		.where(invoice.docstatus == 1)
		.where(invoice.posting_date[getdate(from_date) : getdate(to_date)])
		.where(invoice.consolidated_invoice.isnull() | (invoice.consolidated_invoice == ""))
		.groupby(invoice.posting_date)
		.run()
	)
	return {"days": cint(len(days)), "vat": flt(sum(flt(vat) for _on, vat in days), 2)}
