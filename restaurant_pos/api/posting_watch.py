# Copyright (c) 2026, RPOS and contributors
# For license information, please see license.txt

"""The accountant's four cards on the desk page (`D-432`), behind one gate.

Whoever may read the posting batches sees what stands between the till and the
books: the batches that failed, the days nobody closed, the stock sold below
zero, and whether the scheduler that posts them is running.
"""

import frappe

from restaurant_pos.utils import posting_watch


def _gate() -> None:
	frappe.has_permission("POS Posting Batch", "read", throw=True)


@frappe.whitelist()
def failed_batches(filters=None) -> dict:
	_gate()
	return posting_watch.failed_batches()


@frappe.whitelist()
def days_left_open(filters=None) -> dict:
	_gate()
	return posting_watch.days_left_open()


@frappe.whitelist()
def negative_stock(filters=None) -> dict:
	_gate()
	return posting_watch.negative_stock()


@frappe.whitelist()
def scheduler_state(filters=None) -> str:
	_gate()
	return posting_watch.scheduler_state()
