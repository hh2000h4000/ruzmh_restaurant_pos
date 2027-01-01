# Copyright (c) 2026, RPOS and contributors
# For license information, please see license.txt

"""The books are not closed over sales that never reached them (`D-507`).

A till's sales are posted when their day is closed, on the date they were made
(`D-313`). Close the year first and ERPNext refuses that date for ever after:
the sales stay out of the year's revenue and VAT, and the branch's stock stops
with them, because a day's stock waits for the day before it.

**Sales not posted, never days not closed.** A day left open with nothing on it
costs the books nothing. And the stock closing is not guarded: ERPNext marks it
outdated when something is posted under it, and asks for it again.

Refs: BR-045, D-313, D-507
"""

import frappe
from frappe import _
from frappe.query_builder.functions import Coalesce, NullIf, Sum
from frappe.utils import fmt_money, formatdate, getdate

from restaurant_pos.utils import posting
from restaurant_pos.utils.sale_doc import SALE

#: Enough to start on; a shop that never posted would fill the screen.
SHOWN = 10


def refuse_over_unposted_sales(doc, method=None) -> None:
	"""``validate`` of Period Closing Voucher: said on the draft, before anything else is prepared."""
	waiting = unposted_days(doc.company, doc.period_end_date)
	if not waiting:
		return

	currency = frappe.get_cached_value("Company", doc.company, "default_currency")
	lines = [
		f"{row.branch} - {formatdate(row.date)}: {fmt_money(row.total, currency=currency)}"
		for row in waiting[:SHOWN]
	]
	if len(waiting) > SHOWN:
		lines.append(_("and {0} more days").format(len(waiting) - SHOWN))
	frappe.throw(
		_(
			"The till's sales of these days are not in the accounts yet, and could not be added once the "
			"period is closed: {0} Close the day at the till, or choose «Post a branch now» in the POS "
			"Posting Batch list. A posting that failed says why there."
		).format("<ul>" + "".join(f"<li>{frappe.utils.escape_html(line)}</li>" for line in lines) + "</ul>"),
		title=_("Sales not posted yet"),
	)


def unposted_days(company: str, until) -> list[frappe._dict]:
	"""Each branch and date up to ``until`` whose sales the ledgers do not have in full, oldest first."""
	invoice, batch = frappe.qb.DocType(SALE), frappe.qb.DocType(posting.BATCH)
	unclaimed = (Coalesce(invoice.rpos_posting_batch, "") == "") & (
		Coalesce(invoice.consolidated_invoice, "") == ""
	)
	return (
		frappe.qb.from_(invoice)
		.left_join(batch)
		.on(batch.name == invoice.rpos_posting_batch)
		.select(
			invoice.rpos_branch.as_("branch"),
			invoice.posting_date.as_("date"),
			Sum(Coalesce(NullIf(invoice.rounded_total, 0), invoice.grand_total)).as_("total"),
		)
		.where(
			(invoice.company == company)
			& (invoice.docstatus == 1)
			& (Coalesce(invoice.rpos_branch, "") != "")
			& (invoice.posting_date <= getdate(until))
			& (unclaimed | (batch.status != "Posted"))
		)
		.groupby(invoice.rpos_branch, invoice.posting_date)
		.orderby(invoice.posting_date, invoice.rpos_branch)
		.run(as_dict=True)
	)
