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
from frappe.utils import add_to_date, format_date, now_datetime, pretty_date

from restaurant_pos.utils import posting, reporting

#: A scheduler that has run nothing for this long is stopped: `sweep_jobs` runs every minute.
SCHEDULER_SILENT_MINUTES = 15

#: Warnings of each kind: past this the list is the desk's.
MOST = 10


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
	filters = _left_open()
	return _card(frappe.db.count("Restaurant Shift", filters), "Restaurant Shift", filters)


def _left_open() -> dict:
	return {
		"status": "open",
		"opened_at": ["<", str(add_to_date(now_datetime(), days=-1, as_datetime=True))],
	}


def warnings(company: str | None = None) -> list[dict]:
	"""The same two, in words, for the home page of the simple screens (`D-509`).

	An owner who works there never opens the desk, so neither its bell nor its
	cards reach them, and a day that failed to post was nobody's news. Empty is
	the ordinary answer. Oldest first, for the reader's own branches.
	"""
	if not frappe.has_permission(posting.BATCH, "read"):
		return []
	within = reporting.branches(frappe._dict(company=company))
	mine = {} if within is None else {"branch": ("in", within)}

	found = []
	for batch in frappe.get_all(
		posting.BATCH,
		filters={"status": "Failed", **mine},
		fields=["name", "branch", "posting_date", "accounting_status", "error"],
		order_by="posting_date asc",
		limit=MOST,
	):
		said = (
			_("The stock used by the sales of {0} on {1} was not taken off")
			if batch.accounting_status in posting.DONE
			else _("The sales of {0} on {1} are not in the accounts")
		)
		found.append(
			{
				"key": batch.name,
				"title": said.format(batch.branch, format_date(batch.posting_date)),
				"detail": batch.error or "",
				"action": {
					"label": _("Post now"),
					"method": "restaurant_pos.api.posting.post_now",
					"args": {"branch": batch.branch},
				},
			}
		)
	for day in frappe.get_all(
		"Restaurant Shift",
		filters={**_left_open(), **mine},
		fields=["name", "branch", "opened_at"],
		order_by="opened_at asc",
		limit=MOST,
	):
		found.append(
			{
				"key": day.name,
				"title": _("The day of {0} has been open since {1}").format(
					day.branch, format_date(day.opened_at)
				),
				"detail": _("Its sales reach the accounts only once the day is closed at the till."),
			}
		)
	return found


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
