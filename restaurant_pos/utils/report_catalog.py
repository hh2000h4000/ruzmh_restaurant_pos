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
from frappe.query_builder import Order
from frappe.query_builder.functions import Count, Sum
from frappe.utils import (
	add_days,
	flt,
	format_date,
	format_time,
	get_datetime,
	getdate,
	now_datetime,
)

from restaurant_pos.restaurant_pos.report.daily_sales.daily_sales import money_of
from restaurant_pos.restaurant_pos.report.gift_card_activity.gift_card_activity import KINDS
from restaurant_pos.restaurant_pos.report.item_sales.item_sales import dishes
from restaurant_pos.restaurant_pos.report.sales_analysis import sales_analysis
from restaurant_pos.restaurant_pos.report.sales_exceptions.sales_exceptions import AMOUNT_KEYS
from restaurant_pos.utils import low_stock, reporting
from restaurant_pos.utils.order import branch_of_profile
from restaurant_pos.utils.sale_doc import SALE

HERE = "restaurant_pos.utils.report_catalog"
TOP = 5
CHOICES = 20


def _link(doctype: str, label: str) -> dict:
	return {"definition": {"kind": "link", "doctype": doctype, "label": label}}


def _from(function: str, label: str) -> dict:
	"""Chosen from a list a function here gives, `(query="") -> [{"value", "label"}]`."""
	return {"definition": {"kind": "link", "label": label, "options_from": f"{HERE}.{function}"}}


def _check(label: str, default: int = 0) -> dict:
	return {"definition": {"kind": "check", "label": label, "default": default}}


def _select(label: str, choices: dict[str, str]) -> dict:
	"""The first choice is the one it opens with."""
	return {
		"definition": {
			"kind": "select",
			"label": label,
			"options": [{"value": value, "label": text} for value, text in choices.items()],
			"default": next(iter(choices)),
		}
	}


BRANCH = {"branch": _link("Branch", "Branch")}
DEVICE = {"pos_profile": _link("POS Profile", "Cashier Device")}
ORDER_TYPE = {"order_type": _from("order_types", "Order Type")}
DAY = {"count_day_by": _select("Count the Day", {"business_day": "By Business Day", "date": "By Date"})}
SALES = {**BRANCH, **DEVICE, **ORDER_TYPE}


def _report(name: str, options: dict, **more) -> dict:
	"""One report; the last line of most is its own total, because ratios do not add up."""
	return {
		"report": name,
		"label": name,
		"filters": "period",
		"period": "this_month",
		"options": options,
		"total_in_rows": True,
		**more,
	}


def _layout() -> dict:
	"""What the reader may arrange in `Sales Analysis`, and arrangements ready to press (`D-503`)."""

	def choice(label: str, names, default) -> dict:
		return {
			"label": label,
			"choices": [{"value": name, "label": sales_analysis.label_of(name)} for name in names],
			"default": default,
		}

	def ready(label: str, group_by: tuple, figures: tuple, across: str = "") -> dict:
		return {"label": label, "group_by": group_by, "figures": figures, "across": across}

	given = sales_analysis.DEFAULT
	money = ("sales", "tax", "total")
	across = choice(_("Spread the Amount Over"), sales_analysis.ACROSS, given["across"])
	across["choices"].insert(0, {"value": "", "label": _("None", context="RPOS report")})
	return {
		"group_by": choice(_("Group By"), sales_analysis.DIMENSIONS, given["group_by"]),
		"figures": choice(_("Figures"), sales_analysis.FIGURES, given["figures"]),
		"across": across,
		"presets": [
			ready(_("Bills and Their Items"), **given),
			ready(_("Items by Payment Method"), ("item_group", "item"), ("qty", *money), "payment"),
			ready(
				_("Everything in Detail"),
				("day", "shift", "invoice", "item_group", "item", "payment"),
				("qty", "price", "discount", *money, "cost", "profit"),
			),
			ready(_("Bills of Each Shift"), ("shift", "invoice"), ("discount", *money)),
			ready(_("Shift Totals"), ("shift", "cashier"), ("bills", *money), "payment"),
			ready(_("Daily Totals"), ("day",), ("bills", *money), "payment"),
			ready(_("Item Profit"), ("item_group", "item"), ("qty", "sales", "cost", "profit", "margin")),
		],
	}


#: The headings of the list, and the reports under each, in the order they are shown.
GROUPS = {
	"Sales": (
		"pos-sales-analysis",
		"pos-daily-sales",
		"pos-hourly-sales",
		"pos-item-sales",
		"pos-modifier-sales",
		"pos-channel-sales",
		"pos-invoice-sales",
		"pos-invoices-zatca-refused",
	),
	"Drawer and Day": (
		"pos-shift-sales",
		"pos-payment-types",
		"pos-drawer-variances",
		"pos-business-days",
	),
	"Offers and Discounts": (
		"pos-sales-exceptions",
		"pos-voids-and-comps-cost",
		"pos-promotion-sales",
		"pos-coupon-sales",
	),
	"Customers and Staff": (
		"pos-customer-sales",
		"pos-guests-and-tables",
		"pos-staff-sales",
		"pos-hours-worked",
	),
	"Cards and Points": (
		"pos-gift-card-activity",
		"pos-gift-card-balances",
		"pos-loyalty-points-balance",
	),
	"Stock": ("pos-items-to-buy", "pos-actual-vs-theoretical-usage"),
}


def catalog() -> dict:
	"""What Ruzmh's menu is built from, on every page: no database here."""
	cashier = {"cashier": _from("cashiers", _("Cashier", context="RPOS report"))}
	reports = {
		# `not_added`: where the report writes the word "Total" for the desk;
		# Ruzmh writes its own in the first column.
		"pos-daily-sales": _report("Daily Sales", {**SALES, **DAY}, not_added=("weekday",)),
		"pos-sales-analysis": _report(
			"Sales Analysis",
			{
				**SALES,
				"item_group": _link("Item Group", "Item Group"),
				# Chosen through `layout`, whose names these are.
				**{
					name: {"definition": {"kind": "text", "label": label}}
					for name, label in (
						("group_by", "Group By"),
						("figures", "Figures"),
						("across", "Spread the Amount Over"),
					)
				},
				**DAY,
			},
			layout=_layout(),
			# Every level with its total: a count of bills does not add up on a screen.
			extra={"levels": 1},
			# Bill by bill, a busy month is past what one report may hold.
			period="today",
		),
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
		"pos-shift-sales": _report(
			"Shift Sales",
			{**BRANCH, **DEVICE, **cashier, **DAY},
			not_added=("cashier_name",),
			hint="A shift is counted whole on the day it was closed, even if it was opened the day before.",
			# One button on each line; Ruzmh's server calls it as the reader.
			row_action={
				"label": "View Report",
				"method": "restaurant_pos.api.shift.view_till_report",
				"args": {"opening_entry": "opening"},
			},
		),
		"pos-drawer-variances": _report(
			"Drawer Variances",
			{
				**BRANCH,
				**DEVICE,
				**cashier,
				"only_differences": _check("Differences only", 1),
				"by_cashier": _check("By cashier"),
				**DAY,
			},
		),
		"pos-business-days": _report("Business Days", BRANCH, not_added=("status",)),
		"pos-hourly-sales": _report(
			"Hourly Sales",
			{
				**SALES,
				"slot_minutes": _select(
					"Slot", {"60": "Every hour", "30": "Every half hour", "15": "Every quarter hour"}
				),
				**DAY,
			},
		),
		"pos-channel-sales": _report("Channel Sales", {**BRANCH, **DEVICE, **DAY}),
		"pos-invoice-sales": _report(
			"Invoice Sales",
			{
				**SALES,
				"view": _select("Show", {"invoice": "One line per invoice", "item": "One line per item"}),
				"discounted_only": _check("Discounted bills only"),
				**DAY,
			},
			period="today",
		),
		"pos-sales-exceptions": _report(
			"Sales Exceptions",
			{
				**BRANCH,
				**DEVICE,
				"action_type": _select(
					_("Action Type", context="RPOS report"),
					{"": "Everything", **{act: act for act in AMOUNT_KEYS}},
				),
				**cashier,
				"group_by_staff": _check("One row per person, not per act"),
				**DAY,
			},
			total_in_rows=False,
		),
		"pos-voids-and-comps-cost": _report("Voids and Comps Cost", {**SALES, **DAY}, total_in_rows=False),
		"pos-modifier-sales": _report("Modifier Sales", {**SALES, **DAY}),
		"pos-promotion-sales": _report("Promotion Sales", {**SALES, **DAY}),
		"pos-coupon-sales": _report(
			"Coupon Sales",
			{
				**BRANCH,
				**DEVICE,
				"campaign": {"definition": {"kind": "text", "label": "Campaign"}},
				"coupon": _link("POS Coupon", "Coupon"),
				"group_by_coupon": _check("One row per code, not per campaign"),
				**DAY,
			},
		),
		"pos-customer-sales": _report("Customer Sales", {**BRANCH, **DEVICE, **DAY}, total_in_rows=False),
		"pos-guests-and-tables": _report("Guests and Tables", {**BRANCH, **DEVICE, **DAY}),
		"pos-hours-worked": _report("Hours Worked", {**BRANCH, **DAY}),
		"pos-gift-card-activity": _report(
			"Gift Card Activity",
			{
				**BRANCH,
				**DEVICE,
				"entry_type": _select(
					"Movement",
					{
						"": "Everything",
						**{kind: _(kind, context="POS Gift Card Entry") for kind in KINDS},
					},
				),
			},
			total_in_rows=False,
		),
		"pos-gift-card-balances": _report(
			"Gift Card Balances",
			{
				"branch": _link("Branch", "Issued Branch"),
				"hide_empty": _check("Hide cards with nothing left", 1),
			},
			filters="as_of",
			total_in_rows=False,
		),
		"pos-loyalty-points-balance": _report(
			"Loyalty Points Balance",
			{
				"loyalty_program": _link("Loyalty Program", "Loyalty Program"),
				"customer": _link("Customer", _("Customer", context="RPOS report")),
			},
			filters="as_of",
			total_in_rows=False,
		),
		# `more`: read with no date at all, which a Ruzmh that does not know
		# "none" would refuse, and the whole section with it.
		"pos-items-to-buy": _report(
			"Items to Buy",
			{
				**BRANCH,
				"show": _select(
					"Show",
					{
						"low": "What Is Running Out",
						"all": "Everything With a Level",
						"gaps": "What Cannot Be Watched Yet",
					},
				),
			},
			filters="none",
			total_in_rows=False,
			more=True,
		),
		"pos-invoices-zatca-refused": _report(
			"Invoices ZATCA Refused",
			BRANCH,
			filters="none",
			total_in_rows=False,
			hide_columns=("send",),  # a button of the desk's
			more=True,
		),
		"pos-actual-vs-theoretical-usage": _report(
			"Actual vs Theoretical Usage",
			{
				"warehouse": _from("stores", _("Warehouse", context="RPOS report")),
				"opening_count": _from("counts", "Opening Count"),
				"closing_count": _from("counts", "Closing Count"),
				"item_group": _link("Item Group", "Item Group"),
			},
			filters="none",
			required=("warehouse", "opening_count"),
			more=True,
		),
	}
	return {
		"version": 1,
		"today": f"{HERE}.today",
		"overview": f"{HERE}.overview",
		"not_posted": f"{HERE}.not_posted",
		"warnings": "restaurant_pos.utils.posting_watch.warnings",
		"reports": {key: {**reports[key], "group": group} for group, keys in GROUPS.items() for key in keys},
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
			for row in dishes([row.name for row in bills], [row.name for row in returns], costed=False)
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


def _stores() -> list[str]:
	return sorted(low_stock.places(reporting.branches(frappe._dict())))


def stores(query: str = "") -> list[dict]:
	"""The stores the reader's tills sell from: a count is of one of them, never of a group."""
	reporting.assert_may_read("Actual vs Theoretical Usage")
	return [{"value": name, "label": name} for name in _stores() if query.lower() in name.lower()][:CHOICES]


def counts(query: str = "") -> list[dict]:
	"""The submitted stock counts of the stores the reader's tills sell from, newest first.

	By date and store: the number of the document says neither.
	"""
	reporting.assert_may_read("Actual vs Theoretical Usage")
	within = _stores()
	if not within:
		return []
	count, line = frappe.qb.DocType("Stock Reconciliation"), frappe.qb.DocType("Stock Reconciliation Item")
	found = (
		frappe.qb.from_(count)
		.join(line)
		.on(line.parent == count.name)
		.select(count.name, count.posting_date, count.posting_time, line.warehouse)
		.distinct()
		.where((count.docstatus == 1) & line.warehouse.isin(within))
		.orderby(count.posting_date, count.posting_time, order=Order.desc)
	)
	if query:
		like = f"%{query}%"
		found = found.where(count.name.like(like) | line.warehouse.like(like) | count.posting_date.like(like))
	labels: dict[str, str] = {}
	for row in found.limit(CHOICES).run(as_dict=True):
		at = f"{format_date(row.posting_date)} {format_time(row.posting_time, 'HH:mm')}"
		labels[row.name] = (
			f"{labels[row.name]}, {row.warehouse}" if row.name in labels else f"{at} - {row.warehouse}"
		)
	return [{"value": name, "label": label} for name, label in labels.items()]


def not_posted(company: str, from_date, to_date) -> dict:
	"""The till sales the company's own registers do not have yet: dates, bills, net and VAT.

	The whole company's, as the VAT summary they are added to is; refunds come off.
	Read off what reached the books and not off the batch: a batch that failed is
	still missing.
	"""
	invoice = frappe.qb.DocType(SALE)
	days = (
		frappe.qb.from_(invoice)
		.select(
			Count(invoice.name).as_("count"),
			Sum(invoice.base_net_total).as_("net"),
			Sum(invoice.base_total_taxes_and_charges).as_("vat"),
		)
		.where(invoice.company == company)
		.where(invoice.docstatus == 1)
		.where(invoice.posting_date[getdate(from_date) : getdate(to_date)])
		.where(invoice.consolidated_invoice.isnull() | (invoice.consolidated_invoice == ""))
		.groupby(invoice.posting_date)
		.run(as_dict=True)
	)
	return {
		"days": len(days),
		"count": sum(day["count"] for day in days),
		"net": flt(sum(flt(day.net) for day in days), 2),
		"vat": flt(sum(flt(day.vat) for day in days), 2),
	}
