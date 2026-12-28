# Copyright (c) 2026, RPOS and contributors
# For license information, please see license.txt

"""The bell's one list: what did not print, and what the office said (`D-303`).

Three sources — tickets, receipts (`D-487`), announcements — one feed, newest first, a page at a time (`D-298`, `D-301`). Each
source is asked only for as many as could reach the page asked for, so a branch
with thousands of either sends one page, read through their indexes.

And `ring_office`, for what the till cannot settle: ERPNext's own bell, to the
people who own the books and the settings.
"""

from contextlib import contextmanager

import frappe

from restaurant_pos.utils import announcements, kitchen, printing

#: Who hears that a posting failed, or that ZATCA refused an invoice.
WATCHERS = ("Restaurant Admin", "Accounts Manager")


def feed(branch: str, user: str, start: int = 0, *, pos_profile: str) -> dict:
	page = kitchen.alerts_per_page()
	start = max(0, int(start or 0))
	# Anything that lands on this page is among the first `want` of its own source.
	want = start + page + 1

	merged = sorted(
		kitchen.print_alerts(branch, want)
		+ printing.receipt_alerts(pos_profile, want)
		+ announcements.mine(user, want),
		key=lambda item: (str(item["at"]), item["key"]),
		reverse=True,
	)
	return {
		"items": merged[start : start + page],
		"more": len(merged) > start + page,
		"page": page,
		# Read on the server, per person — unlike a print alert, which this till
		# reads for itself (`D-299`).
		"unread_announcements": announcements.unread(user),
	}


@contextmanager
def site_language():
	"""Speak the site's language, not the worker's (`D-325`).

	What a background job writes is read later, in the office bell or a mailbox,
	and a job speaks English unless told.
	"""
	spoken = frappe.local.lang
	frappe.local.lang = frappe.db.get_single_value("System Settings", "language") or spoken
	try:
		yield
	finally:
		frappe.local.lang = spoken


def ring_office(doctype: str, name: str, subject: str, detail: str | None, link: str | None = None) -> None:
	"""An Alert in ERPNext's bell — no email — to every enabled watcher (`D-317`)."""
	people = frappe.get_all(
		"User",
		filters={
			"enabled": 1,
			"user_type": "System User",
			"name": (
				"in",
				frappe.get_all(
					"Has Role",
					filters={"role": ("in", WATCHERS), "parenttype": "User"},
					pluck="parent",
					distinct=True,
				),
			),
		},
		# Frappe looks people up by email, and Administrator's is not its name (`D-480`).
		pluck="email",
	)
	if not people:
		return

	from frappe.desk.doctype.notification_log.notification_log import enqueue_create_notification

	enqueue_create_notification(
		people,
		{
			"type": "Alert",
			"document_type": doctype,
			"document_name": name,
			"subject": subject,
			"email_content": frappe.utils.escape_html(detail or ""),
			"link": link,
		},
	)
