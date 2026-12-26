# Copyright (c) 2026, RPOS and contributors
# For license information, please see license.txt

"""What the accountant checks each morning, as four cards on the desk page (`D-432`).

The bell says a posting failed (`D-317`). It does not say what never ran: a day
nobody closed makes no batch at all, so nothing fails and nothing rings while its
sales stay out of the books and the stock; and a scheduler that stopped stops
the hourly retry, the stock revaluation and the bell itself, silently. The demo
ran for days with its scheduler down.

So, as Toast's red day and Odoo's session states do: one look, and a click to
what is behind each number. Frappe's own number cards, which compute here —
the accountant reads posting batches but not the till's days, so the counting
is the server's and the gate is the batches' own read permission.
"""

import frappe
from frappe import _
from frappe.utils import add_to_date, now_datetime, pretty_date

#: A scheduler that has run nothing for this long is stopped: `sweep_jobs` runs every minute.
SCHEDULER_SILENT_MINUTES = 15


def _card(value: int, doctype: str, filters: dict) -> dict:
	"""A number, and the list of what it counts when the card is clicked."""
	return {"value": value, "fieldtype": "Int", "route": ["List", doctype], "route_options": filters}


def failed_batches() -> dict:
	filters = {"status": "Failed"}
	return _card(frappe.db.count("POS Posting Batch", filters), "POS Posting Batch", filters)


def days_left_open() -> dict:
	"""Days open for over a day: their sales are not posted until they close.

	By the hours, not the date: an evening still serving at one in the morning is
	a day at work, not one somebody forgot (`D-468`).
	"""
	since = str(add_to_date(now_datetime(), days=-1, as_datetime=True))
	filters = {"status": "open", "opened_at": ["<", since]}
	count = frappe.db.count("Restaurant Shift", {"status": "open", "opened_at": ("<", since)})
	return _card(count, "Restaurant Shift", filters)


def negative_stock() -> dict:
	"""Items below zero in the branches' warehouses — sold before their purchases were entered."""
	warehouses = [name for name in frappe.get_all("Branch", pluck="default_warehouse") if name]
	if not warehouses:
		return _card(0, "Bin", {})
	filters = {"warehouse": ("in", warehouses), "actual_qty": ("<", 0)}
	return _card(
		frappe.db.count("Bin", filters),
		"Bin",
		{"warehouse": ["in", warehouses], "actual_qty": ["<", 0]},
	)


def scheduler_state() -> str:
	"""Running, off, or stopped since when — read off the last job it ran."""
	from frappe.utils.scheduler import is_scheduler_disabled

	if is_scheduler_disabled():
		return _("Scheduler off")
	last = frappe.get_all(
		"Scheduled Job Type",
		filters={"stopped": 0, "last_execution": ("is", "set")},
		fields=["last_execution"],
		order_by="last_execution desc",
		limit=1,
	)
	ran = last[0].last_execution if last else None
	if not ran or ran < add_to_date(now_datetime(), minutes=-SCHEDULER_SILENT_MINUTES):
		return _("Scheduler stopped since {0}").format(pretty_date(ran)) if ran else _("Scheduler never ran")
	return _("Scheduler running")
