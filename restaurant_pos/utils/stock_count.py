# Copyright (c) 2026, RPOS and contributors
# For license information, please see license.txt

"""A count is not taken over sales the stock ledger has not heard of (`D-452`).

The till's sales leave the shelf when their day is posted (`D-313`). Whoever
counts at eleven at night counts what is really there, the evening's burgers
already gone from it; the books take the count, and an hour later the posting
takes the same burgers a second time. The next count then finds more than the
books hold, and the usage report calls it a gain.

So a count is refused while any sale made before it is posted after it, with
both ways out: close the day, or post now and count from this moment.
"""

import frappe
from frappe import _
from frappe.utils import get_datetime

from restaurant_pos.utils import posting
from restaurant_pos.utils.bulk import get_all_in
from restaurant_pos.utils.sale_doc import SALE


def refuse_over_unposted_sales(doc, method=None) -> None:
	"""``before_submit`` of Stock Reconciliation."""
	counted = {(row.item_code, row.warehouse) for row in doc.items}
	moment = get_datetime(f"{doc.posting_date} {doc.posting_time}")

	bills = _taken_after(moment)
	touched = {
		row.item_code
		for row in posting._stock_rows(bills)
		if not row.wasted and (row.item_code, row.warehouse) in counted
	}
	if touched:
		frappe.throw(
			_(
				"{0} bills sold before this count reach the stock ledger after it, so what they used "
				"would be taken twice: {1}. Close the day, or choose «Post a branch now» in the POS Posting "
				"Batch list, then set the count's time to now and submit."
			).format(len(bills), ", ".join(sorted(touched))),
			title=_("Sales not posted yet"),
		)


def _taken_after(moment) -> list[str]:
	"""Bills made before ``moment`` whose stock leaves the shelf after it, or has not left yet."""
	late = {
		row.rpos_posting_batch
		for row in frappe.get_all(
			"Stock Entry",
			filters={
				"rpos_posting_batch": ("is", "set"),
				"docstatus": 1,
				"posting_date": (">=", moment.date()),
			},
			fields=["rpos_posting_batch", "posting_date", "posting_time"],
		)
		if get_datetime(f"{row.posting_date} {row.posting_time}") > moment
	}
	late.update(
		frappe.get_all(posting.BATCH, filters={"stock_status": ("not in", posting.DONE)}, pluck="name")
	)

	fields = ["name", "posting_date", "posting_time"]
	made = {"docstatus": 1, "posting_date": ("<=", moment.date())}
	bills = frappe.get_all(SALE, filters={**made, "rpos_posting_batch": ("is", "not set")}, fields=fields)
	if late:
		bills += get_all_in(SALE, filters={**made, "rpos_posting_batch": ("in", list(late))}, fields=fields)
	return [row.name for row in bills if get_datetime(f"{row.posting_date} {row.posting_time}") <= moment]
