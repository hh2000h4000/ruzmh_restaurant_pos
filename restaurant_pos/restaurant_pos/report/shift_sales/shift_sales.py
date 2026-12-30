# Copyright (c) 2026, RPOS and contributors
# For license information, please see license.txt

"""Each drawer on a line of its own: what it sold and how it counted out (`D-502`).

`Drawer Variances` answers who came up short; this one answers what the shift
sold. **The bills are the ones its Z counts** (`shift.settled_by`) and the count
is ERPNext's own closing, so a line and its paper cannot disagree.

A closed drawer is on the day it closed, as in `Drawer Variances`; one still
open is on the day running now, and has no count.

Refs: FR-8.3, FR-11.2, D-219, D-502
"""

import frappe
from frappe import _
from frappe.utils import flt, now_datetime

from restaurant_pos.restaurant_pos.report.daily_sales.daily_sales import (
	add_sale,
	finish,
	money_columns,
	money_of,
)
from restaurant_pos.restaurant_pos.report.drawer_variances.drawer_variances import closings
from restaurant_pos.utils import reporting
from restaurant_pos.utils import shift as shifts
from restaurant_pos.utils.order import branch_of_profile

COUNT = ("expected", "counted", "difference")


def execute(filters=None):
	filters = frappe._dict(filters or {})
	drawers = _drawers(filters, reporting.window(filters))

	settled = [shifts.settled_by(frappe.get_doc("POS Opening Entry", row["opening"])) for row in drawers]
	money = money_of(
		[
			name
			for orders, refunds in settled
			for name in [*(row.sales_invoice for row in orders), *refunds]
			if name
		]
	)
	for row, (orders, refunds) in zip(drawers, settled, strict=True):
		row |= {"bills": 0, "sales": 0.0, "tax": 0.0, "total": 0.0, "returns_count": 0, "returns": 0.0}
		for order in orders:
			if order.status == "closed" and order.sales_invoice in money:
				add_sale(row, money[order.sales_invoice])
		for name in refunds:
			row["returns_count"] += 1
			row["returns"] += abs(reporting.billed(money[name]))
		finish(row)

	return _columns(), ([*drawers, _total(drawers)] if drawers else drawers)


def _drawers(filters, period: reporting.Period) -> list[dict]:
	"""The drawers closed in the period, then those still open now."""
	closed = closings(filters, period)
	openings = (
		dict(
			frappe.get_all(
				"POS Closing Entry",
				filters={"name": ("in", [row["closing"] for row in closed])},
				fields=["name", "pos_opening_entry"],
				as_list=True,
			)
		)
		if closed
		else {}
	)
	rows = [
		{
			"opening": openings[row["closing"]],
			"status": _("Closed", context="RPOS report"),
			**{key: row[key] for key in ("closed_at", "branch", "pos_profile", "cashier_name", *COUNT)},
		}
		for row in closed
	]

	within = reporting.branches(filters)
	still = {"status": "Open", "docstatus": 1}
	if filters.cashier:
		still["user"] = filters.cashier
	if filters.pos_profile:
		still["pos_profile"] = filters.pos_profile
	for entry in frappe.get_all(
		"POS Opening Entry",
		filters=still,
		fields=["name", "user", "pos_profile"],
		order_by="period_start_date asc",
	):
		branch = branch_of_profile(entry.pos_profile)
		if (within is not None and branch not in within) or not period.holds(branch, now_datetime()):
			continue
		rows.append(
			{
				"opening": entry.name,
				"status": _("Open", context="RPOS report"),
				"branch": branch,
				"pos_profile": entry.pos_profile,
				"cashier_name": frappe.db.get_value("User", entry.user, "full_name") or entry.user,
			}
		)

	if rows:
		opened = dict(
			frappe.get_all(
				"POS Opening Entry",
				filters={"name": ("in", [row["opening"] for row in rows])},
				fields=["name", "period_start_date"],
				as_list=True,
			)
		)
		for row in rows:
			row["opened_at"] = opened[row["opening"]]
	return rows


def _total(rows: list[dict]) -> dict:
	total = {"cashier_name": _("Total", context="RPOS report")}
	for field in ("bills", "sales", "tax", "total", "returns_count", "returns", *COUNT):
		total[field] = flt(sum(flt(row.get(field)) for row in rows), 2)
	finish(total)
	return total


def _columns() -> list[dict]:
	def money(fieldname: str, label: str) -> dict:
		return {"fieldname": fieldname, "label": label, "fieldtype": "Currency", "width": 120}

	def link(fieldname: str, label: str, doctype: str) -> dict:
		return {"fieldname": fieldname, "label": label, "fieldtype": "Link", "options": doctype, "width": 140}

	return [
		{"fieldname": "opened_at", "label": _("Opened At"), "fieldtype": "Datetime", "width": 150},
		{"fieldname": "closed_at", "label": _("Closed At"), "fieldtype": "Datetime", "width": 150},
		{
			"fieldname": "cashier_name",
			"label": _("Cashier", context="RPOS report"),
			"fieldtype": "Data",
			"width": 150,
		},
		{"fieldname": "bills", "label": _("Bills"), "fieldtype": "Int", "width": 90},
		*money_columns(),
		{"fieldname": "returns_count", "label": _("Number of Returns"), "fieldtype": "Int", "width": 110},
		money("returns", _("Refunded")),
		money("net", _("Net")),
		money("average", _("Average Bill")),
		# Every method together: read as the notes alone, they look wrong.
		money("expected", _("Expected (all payment methods)")),
		money("counted", _("Counted (all payment methods)")),
		money("difference", _("Difference", context="RPOS report")),
		{
			"fieldname": "status",
			"label": _("Status", context="RPOS report"),
			"fieldtype": "Data",
			"width": 90,
		},
		link("branch", _("Branch", context="RPOS report"), "Branch"),
		link("pos_profile", _("Terminal", context="RPOS report"), "POS Profile"),
		link("opening", _("Drawer", context="RPOS report"), "POS Opening Entry"),
	]
