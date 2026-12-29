# Copyright (c) 2026, RPOS and contributors
# For license information, please see license.txt

"""A row per business day — each one's Z, side by side (`D-468`).

`Daily Sales` answers "how was Thursday"; this answers "what did each day, from
its opening to its close, come to, and did its drawers count out". Two days
opened on one date are two rows here, and a day forgotten open is one, whole.

**The figures are the Z's own**: what was saved when the day closed, and
`shift.day_report` for one still open. Nothing is added up again here, so a row
cannot differ from the paper.

Refs: FR-8.3, FR-11.2, D-253, D-468
"""

import frappe
from frappe import _
from frappe.utils import flt

from restaurant_pos.utils import reporting
from restaurant_pos.utils.shift import day_report


def execute(filters=None):
	filters = frappe._dict(filters or {})
	first, last = reporting.dates(filters)

	chosen = {"opened_at": ("between", [f"{first} 00:00:00", f"{last} 23:59:59.999999"])}
	within = reporting.branches(filters)
	if within is not None:
		chosen["branch"] = ("in", within)

	days = frappe.get_all(
		"Restaurant Shift",
		filters=chosen,
		fields=[
			"name",
			"z_number",
			"branch",
			"status",
			"opened_at",
			"closed_at",
			"closed_by",
			"closed_automatically",
			"settlement_data",
		],
		order_by="opened_at desc",
	)
	rows = [_row(day) for day in days]
	return _columns(), ([*rows, _total(rows)] if rows else rows)


def _row(day) -> dict:
	report = _report_of(day)
	sales, returns = flt(report["sales"]), flt(report["returns"])
	return {
		"day": day.name,
		"date": day.opened_at.date(),
		"z_number": day.z_number or None,
		"branch": day.branch,
		"opened_at": _when(day.opened_at),
		"closed_at": _when(day.closed_at),
		"status": _("Still open") if day.status == "open" else _("Closed", context="RPOS report"),
		"closed_by": _closer(day),
		"bills": report["orders"]["closed"],
		"sales": sales,
		# Blank for a day closed before returns were counted, never a zero.
		"returns_count": report.get("returns_count"),
		"returns": returns,
		"net": flt(sales - returns, 2),
		"difference": flt(sum(flt(till["difference"]) for till in report.get("tills") or []), 2),
	}


def _closer(day) -> str | None:
	if day.closed_automatically:
		return _("Automatic")
	return frappe.get_cached_value("User", day.closed_by, "full_name") if day.closed_by else None


def _when(moment) -> str | None:
	"""Day, month and minute: a close at three belongs to the next date, and says so."""
	return moment and moment.strftime("%d-%m %H:%M")


def _total(rows: list[dict]) -> dict:
	"""Its own, because Frappe's would add up the Z numbers."""
	counts = [row["returns_count"] for row in rows]
	summed = ("bills", "sales", "returns", "net", "difference")
	return {
		"status": _("Total", context="RPOS report"),
		**{field: flt(sum(row[field] for row in rows), 2) for field in summed},
		"returns_count": None if None in counts else sum(counts),
	}


def _report_of(day) -> dict:
	"""The report the day was closed on; worked out now for one still running."""
	saved = frappe.parse_json(day.settlement_data or "{}").get("report")
	return saved if day.status == "closed" and saved else day_report(day)


def _columns() -> list[dict]:
	return [
		{"fieldname": "date", "label": _("Day"), "fieldtype": "Date", "width": 110},
		{
			"fieldname": "branch",
			"label": _("Branch", context="RPOS report"),
			"fieldtype": "Link",
			"options": "Branch",
			"width": 130,
		},
		{"fieldname": "z_number", "label": _("Z Number"), "fieldtype": "Data", "width": 90},
		{
			"fieldname": "opened_at",
			"label": _("Opened At"),
			"fieldtype": "Data",
			"width": 120,
		},
		{
			"fieldname": "closed_at",
			"label": _("Closed At"),
			"fieldtype": "Data",
			"width": 120,
		},
		{
			"fieldname": "status",
			"label": _("Status", context="RPOS report"),
			"fieldtype": "Data",
			"width": 90,
		},
		{"fieldname": "bills", "label": _("Bills"), "fieldtype": "Int", "width": 90},
		{"fieldname": "sales", "label": _("Total Taken"), "fieldtype": "Currency", "width": 130},
		{"fieldname": "returns_count", "label": _("Number of Returns"), "fieldtype": "Int", "width": 110},
		{"fieldname": "returns", "label": _("Refunded"), "fieldtype": "Currency", "width": 120},
		{"fieldname": "net", "label": _("Net"), "fieldtype": "Currency", "width": 130},
		{"fieldname": "difference", "label": _("Drawer Difference"), "fieldtype": "Currency", "width": 130},
		{"fieldname": "closed_by", "label": _("Closed By"), "fieldtype": "Data", "width": 150},
		{
			"fieldname": "day",
			"label": _("Restaurant Shift"),
			"fieldtype": "Link",
			"options": "Restaurant Shift",
			"width": 160,
		},
	]
