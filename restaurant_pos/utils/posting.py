# Copyright (c) 2026, RPOS and contributors
# For license information, please see license.txt

"""Posting the till's sales to the accounts and the stock ledger (`D-313`).

A till sale is a `POS Invoice`: the tax document, the recipe as it stood, the
payment — and nothing in the general ledger or the stock ledger (`D-308`). This
takes it there, **one branch and one calendar date at a time**:

    POS Invoices of the date  ->  claimed by a `POS Posting Batch`
        accounts:  one Sales Invoice for the sales, one for the returns
        stock:     one Stock Entry for what the kitchen used, one for what came back

What the measurements on the rehearsal site made into rules (`docs/14`):

* **By date, not by day at the till.** A service that runs past midnight posts
  on two dates, or its revenue and VAT land in the wrong period (§6.4).
* **Claimed first.** The invoices are stamped with the batch under a lock, so a
  sale rung up meanwhile waits for the next one and two workers never share one.
* **Two steps, each whole or not at all.** Revenue does not wait for the stock
  ledger; a step that fails leaves nothing behind and is tried again.
* **Sums, never recomputed.** VAT is the sum of the invoices' VAT, and the few
  halalas by which those sums miss what was paid are rounding, said so (§5.2).
* **The recipe is read off the bill.** A recipe changed since the sale changes
  nothing that was sold (§4.2).
* **A failure is said, and tried again** (`D-317`). The person who closed the
  day has gone home: what failed rings ERPNext's bell for the people who can
  fix it, and every hour the unfinished batches are run again.

Refs: `docs/14_POS_Posting_Design.md`
"""

import frappe
from frappe import _
from frappe.query_builder.functions import Sum
from frappe.utils import cint, flt, getdate, now_datetime, nowdate, nowtime

from restaurant_pos.utils import bell
from restaurant_pos.utils.bulk import get_all_in
from restaurant_pos.utils.permissions import server_rights
from restaurant_pos.utils.sale_doc import LINE_COST, POSTED_ENTRY, RETURNED_LINE, SALE, SALE_ITEM, WASTED
from restaurant_pos.utils.sold_items import still_accepted

BATCH = "POS Posting Batch"

#: A step in either of these states is finished and is not run again.
DONE = ("Posted", "Nothing To Post")

SAVEPOINT = "rpos_posting_step"


def post_branch(branch: str, shift: str | None = None, before=None) -> list[str]:
	"""Post every sale of ``branch`` that is not posted yet. Returns the batches it ran.

	``before`` leaves the sales of that date and after it unclaimed.

	Batches left unfinished by an earlier run are finished first, oldest date
	first: a day's stock is not taken before the day before it (`docs/14` §7.1).
	"""
	# **One posting of a branch at a time.** Two of them — the day close's and a
	# retry, say — each claiming and each locking the same invoices deadlocked,
	# caught by the suite running beside a live worker. The branch's own row is
	# the queue, as it is for the Z number (`D-253`): the second waits, then finds
	# everything claimed and posted.
	frappe.db.get_value("Branch", branch, "name", for_update=True)

	for date in _unclaimed_dates(branch, before):
		_claim(branch, date, shift)
	return _finish(branch)


def retry_unfinished() -> None:
	"""Every hour: run again what an earlier posting left unfinished (`D-317`).

	**And what was never begun** (`D-508`). A day's posting is one background job,
	and a server restarted under it left no batch: nothing failed, nothing rang,
	and the sales stayed out. The sales of a day still open wait for its close.
	"""
	unfinished = set(
		frappe.get_all(BATCH, filters={"status": ("!=", "Posted")}, pluck="branch", distinct=True)
	)
	for branch in frappe.get_all("Branch", pluck="name"):
		opened = frappe.db.get_value(
			"Restaurant Shift", {"branch": branch, "status": "open"}, "opened_at", order_by="opened_at asc"
		)
		before = getdate(opened) if opened else None
		if branch in unfinished or _unclaimed_dates(branch, before):
			post_branch(branch, before=before)


def post_now(branch: str) -> None:
	"""Somebody in the office asked: post this branch in the background, once."""
	frappe.enqueue(
		"restaurant_pos.utils.posting.post_branch",
		queue="long",
		# Two taps are one posting; the branch's lock would queue them anyway.
		job_id=f"rpos_post_branch::{branch}",
		deduplicate=True,
		branch=branch,
	)


def _finish(branch: str) -> list[str]:
	"""Run the branch's unfinished batches, oldest date first. Under the branch's lock."""
	batches = frappe.get_all(
		BATCH,
		filters={"branch": branch, "status": ("!=", "Posted")},
		pluck="name",
		order_by="posting_date asc, creation asc",
	)
	for name in batches:
		run(name)
	return batches


def run(batch_name: str):
	"""Post one batch — or what is left of it. Safe to call again and again."""
	batch = frappe.get_doc(BATCH, batch_name, for_update=True)
	if batch.status == "Posted":
		return batch

	# The reason is kept on the batch and rung in the office bell (`D-325`): an
	# Arabic site read "These items have no cost yet".
	with bell.site_language():
		return _run(batch)


def _run(batch):
	batch.attempts = cint(batch.attempts) + 1
	# What it said last time: the hourly retry of a batch waiting on a setting
	# fails the same way each hour, and that is one error, said once.
	known = batch.error or ""
	errors = []

	for field, step in (("accounting_status", _post_accounts), ("stock_status", _post_stock)):
		if batch.get(field) in DONE:
			continue

		frappe.db.savepoint(SAVEPOINT)
		try:
			with server_rights(), still_accepted(_items_of(batch)):
				made = step(batch)
		except Exception as error:
			frappe.db.rollback(save_point=SAVEPOINT)
			frappe.clear_messages()
			batch.set(field, "Failed")
			errors.append(_reason(error))
			if errors[-1] not in known:
				# Title only, so the traceback is the message (`D-271`).
				frappe.log_error(title=f"RPOS posting failed: {batch.name} {field}")
			continue

		batch.update(made)

	finished = batch.accounting_status in DONE and batch.stock_status in DONE
	batch.status = "Posted" if finished else "Failed"
	batch.error = "\n".join(errors) or None
	if finished:
		batch.posted_at = now_datetime()

	batch.flags.ignore_permissions = True
	batch.save()
	if batch.error and batch.error != known:
		_ring(batch)
	return batch


def _ring(batch) -> None:
	"""Say a failed posting in the office bell, to the people who can fix it (`D-317`).

	**Not at the till.** Nothing a cashier does posts a day, and the reasons — a
	missing account, an ingredient with no cost, a closed period — are settled
	in the office.
	"""
	bell.ring_office(
		BATCH,
		batch.name,
		_("The sales of {0} on {1} were not posted in full").format(
			batch.branch, frappe.format(batch.posting_date, "Date")
		),
		batch.error,
	)


def stock_voucher_of(invoice: str) -> str | None:
	"""The stock document that carries what ``invoice`` moved, once it is posted.

	A sale's ingredients are on its batch's issue; what a credit note brought
	back is on its batch's receipt. None while the invoice is not posted, or
	when nothing on it is kept in stock.
	"""
	batch, is_return = frappe.db.get_value(SALE, invoice, ["rpos_posting_batch", "is_return"]) or (None, 0)
	if not batch:
		return None
	return frappe.db.get_value(BATCH, batch, "stock_receipt" if cint(is_return) else "stock_issue")


# --------------------------------------------------------------------------- #
# Claiming
# --------------------------------------------------------------------------- #


def _unposted(branch: str):
	invoice = frappe.qb.DocType(SALE)
	return invoice, (
		(invoice.rpos_branch == branch)
		& (invoice.docstatus == 1)
		& (invoice.rpos_posting_batch.isnull() | (invoice.rpos_posting_batch == ""))
		# Merged by ERPNext already — a merge log made by hand at the desk: in the
		# books once, and never a second time from here (`docs/17` break 11).
		& (invoice.consolidated_invoice.isnull() | (invoice.consolidated_invoice == ""))
	)


def _unclaimed_dates(branch: str, before=None) -> list:
	invoice, unposted = _unposted(branch)
	if before:
		unposted &= invoice.posting_date < before
	rows = frappe.qb.from_(invoice).select(invoice.posting_date).distinct().where(unposted).run()
	return sorted(row[0] for row in rows)


def _claim(branch: str, date, shift: str | None) -> str | None:
	"""Stamp the unposted invoices of one date with a new batch. None when there are none."""
	invoice, unposted = _unposted(branch)
	names = (
		frappe.qb.from_(invoice)
		.select(invoice.name)
		.where(unposted & (invoice.posting_date == date))
		.for_update()
		.run(pluck=True)
	)
	if not names:
		return None

	batch = frappe.get_doc(
		{
			"doctype": BATCH,
			"branch": branch,
			"posting_date": date,
			"company": frappe.db.get_value("Branch", branch, "company"),
			"restaurant_shift": shift,
			"status": "Claimed",
			"invoices": len(names),
		}
	)
	batch.flags.ignore_permissions = True
	batch.insert()

	frappe.qb.update(invoice).set(invoice.rpos_posting_batch, batch.name).where(
		invoice.name.isin(names)
	).run()
	return batch.name


def _invoices(batch) -> list[frappe._dict]:
	return frappe.get_all(
		SALE,
		filters={"rpos_posting_batch": batch.name, "docstatus": 1},
		fields=["name", "is_return", "pos_profile", "customer", "rounded_total", "grand_total"],
		order_by="posting_time asc, creation asc",
	)


# --------------------------------------------------------------------------- #
# Accounts
# --------------------------------------------------------------------------- #


def _post_accounts(batch) -> dict:
	rows = _invoices(batch)
	if not rows:
		return {"accounting_status": "Nothing To Post"}

	owed_by = _owed_by([row.name for row in rows])
	made = {"accounting_status": "Posted"}
	# **Sales and returns are two documents, always** (`docs/14` §8): a day with
	# only a refund is then an ordinary credit note, not a negative invoice.
	for is_return, field in ((0, "sales_invoice"), (1, "credit_note")):
		groups: dict[tuple | None, list] = {}
		for row in rows:
			if cint(row.is_return) == is_return:
				method = owed_by.get(row.name)
				groups.setdefault((method, row.customer) if method else None, []).append(row)

		# **And what a platform owes is billed to it** (`docs/17` break 9b): one
		# invoice per credit method and customer — the platform's own, which its
		# order type sets on every bill (`BR-002`) — with nothing paid, so the
		# receivable names who owes it and the transfer is a Payment Entry.
		for owed, group in sorted(groups.items(), key=lambda pair: pair[0] or ("", "")):
			entry = _aggregate(batch, group, is_return, owed=owed)
			if owed is None:
				made[field] = entry
			frappe.db.set_value(
				SALE,
				{"name": ("in", [row.name for row in group])},
				{"consolidated_invoice": entry, "status": "Consolidated"},
				update_modified=False,
			)

	_settle_gift_cards(batch)
	return made


def _owed_by(names: list[str]) -> dict[str, str]:
	"""Which bills were settled on account, and with which method."""
	from restaurant_pos.utils.payment import is_credit_method

	owed: dict[str, str] = {}
	for row in get_all_in(
		"Sales Invoice Payment",
		filters={"parent": ("in", names), "parenttype": SALE},
		fields=["parent", "mode_of_payment"],
	):
		if not is_credit_method(row.mode_of_payment):
			continue
		if owed.setdefault(row.parent, row.mode_of_payment) != row.mode_of_payment:
			frappe.throw(
				_("{0} is owed by two accounts, {1} and {2}; it cannot be billed to one.").format(
					row.parent, owed[row.parent], row.mode_of_payment
				)
			)
	return owed


def _settle_gift_cards(batch) -> str | None:
	"""Take what cards paid off the liability, through the clearing account (`docs/17` 9a).

	The day's invoice debited the gift card method's account — a clearing
	account, because ERPNext 16 allows a payment method nothing else. This
	entry, in the same transaction, debits the liability and credits the
	clearing account back, so the end state is `D-256`'s: liability down,
	revenue and VAT up, and the clearing account at zero. A day's card refunds
	net against its card spending: one entry, either way round.
	"""
	from restaurant_pos.utils import gift_card

	method = gift_card.gift_card_method()
	if not method:
		return None

	payment = frappe.qb.DocType("Sales Invoice Payment")
	spent = flt(
		(
			frappe.qb.from_(payment)
			.select(Sum(payment.amount))
			.where(
				payment.parent.isin(_invoices_in(batch))
				& (payment.parenttype == SALE)
				& (payment.mode_of_payment == method)
			)
		).run()[0][0],
		2,
	)
	if not spent:
		return None

	liability = gift_card._liability(batch.company)
	clearing = gift_card.clearing_account(batch.company)
	if not liability or not clearing:
		frappe.throw(
			_(
				"Name the gift card liability and clearing account of {0} on the payment method {1}: "
				"{2} was paid with gift cards."
			).format(batch.company, method, frappe.format_value(spent, {"fieldtype": "Currency"}))
		)

	amount = abs(spent)
	debit, credit = (liability, clearing) if spent > 0 else (clearing, liability)
	entry = frappe.get_doc(
		{
			"doctype": "Journal Entry",
			"voucher_type": "Journal Entry",
			"company": batch.company,
			"posting_date": getdate(batch.posting_date),
			"rpos_posting_batch": batch.name,
			"user_remark": _("Gift cards spent") + " — " + _remark(batch),
			"accounts": [
				{"account": debit, "debit_in_account_currency": amount},
				{"account": credit, "credit_in_account_currency": amount},
			],
		}
	)
	entry.flags.ignore_permissions = True
	entry.insert()
	entry.submit()
	return entry.name


def _aggregate(batch, rows: list, is_return: int, owed: tuple | None = None) -> str:
	"""One Sales Invoice for ``rows``: every amount on it is the sum of theirs.

	``owed`` — the credit method the rows were settled with, and their customer.
	The invoice is then billed to that customer, on the method's receivable,
	with nothing paid (`docs/17` break 9b).
	"""
	names = [row.name for row in rows]
	profile = frappe.get_cached_doc("POS Profile", rows[0].pos_profile)

	revenue = {}
	for line in get_all_in(
		SALE_ITEM,
		filters={"parent": ("in", names), "parenttype": SALE},
		fields=[
			"item_code",
			"net_rate",
			"qty",
			"net_amount",
			"income_account",
			"cost_center",
			"item_tax_template",
			"item_tax_rate",
		],
	):
		# A line keeps its VAT category: two rates are never one line, or the
		# return's boxes are wrong (`docs/14` §6.4).
		key = (
			line.item_code,
			flt(line.net_rate, 6),
			line.item_tax_template,
			line.income_account,
			line.cost_center,
		)
		row = revenue.setdefault(key, frappe._dict(qty=0.0, amount=0.0, line=line))
		row.qty += flt(line.qty)
		row.amount += flt(line.net_amount)

	taxes = {}
	for tax in get_all_in(
		"Sales Taxes and Charges",
		filters={"parent": ("in", names), "parenttype": SALE},
		fields=["account_head", "cost_center", "description", "tax_amount_after_discount_amount"],
	):
		row = taxes.setdefault((tax.account_head, tax.cost_center), frappe._dict(tax, amount=0.0))
		row.amount += flt(tax.tax_amount_after_discount_amount)

	paid = {}
	for payment in get_all_in(
		"Sales Invoice Payment",
		filters={"parent": ("in", names), "parenttype": SALE},
		fields=["mode_of_payment", "amount"],
	):
		paid[payment.mode_of_payment] = paid.get(payment.mode_of_payment, 0.0) + flt(payment.amount)

	# What the customers paid against, and what the lines and taxes add up to.
	# Each invoice rounds its own net and tax, so the sums drift by a few
	# halalas: that drift is rounding, and it is said so — left unsaid, ERPNext
	# writes it off as money never collected (`docs/14` §5.2).
	rounded = flt(sum(flt(row.rounded_total) or flt(row.grand_total) for row in rows), 2)
	rounding = flt(
		rounded - sum(row.amount for row in revenue.values()) - sum(row.amount for row in taxes.values()), 2
	)

	date = getdate(batch.posting_date)
	settled = {
		"customer": profile.customer,
		"pos_profile": profile.name,
		"is_pos": 1,
		"payments": [{"mode_of_payment": method, "amount": amount} for method, amount in paid.items()],
	}
	if owed:
		settled = {"is_pos": 0, "payments": [], **_owed_terms(*owed, batch.company)}
	entry = frappe.get_doc(
		{
			"doctype": POSTED_ENTRY,
			"company": batch.company,
			**settled,
			"currency": profile.currency,
			"selling_price_list": profile.selling_price_list,
			"is_return": is_return,
			# ERPNext takes a consolidated invoice at its word — no line is
			# recomputed — and its ZATCA integration does not report it: the
			# POS Invoices are the tax documents.
			"is_consolidated": 1,
			"update_stock": 0,
			"ignore_pricing_rule": 1,
			"set_posting_time": 1,
			"posting_date": date,
			"posting_time": _time_on(date),
			"due_date": date,
			"rpos_posting_batch": batch.name,
			"remarks": _remark(batch),
			**(
				{
					"rounding_adjustment": rounding,
					"base_rounding_adjustment": rounding,
					"rounded_total": rounded,
					"base_rounded_total": rounded,
				}
				if rounding
				else {}
			),
			"items": [
				{
					"item_code": item_code,
					"qty": row.qty,
					"rate": rate,
					"net_rate": rate,
					"base_rate": rate,
					"base_net_rate": rate,
					"amount": row.amount,
					"net_amount": row.amount,
					"base_amount": row.amount,
					"base_net_amount": row.amount,
					"conversion_factor": 1,
					"income_account": income_account,
					"cost_center": cost_center,
					"item_tax_template": template,
					"item_tax_rate": row.line.item_tax_rate,
				}
				for (item_code, rate, template, income_account, cost_center), row in revenue.items()
				if row.qty
			],
			"taxes": [
				{
					"charge_type": "Actual",
					"account_head": row.account_head,
					"cost_center": row.cost_center,
					"description": row.description,
					"tax_amount": row.amount,
				}
				for row in taxes.values()
			],
		}
	)
	entry.flags.ignore_permissions = True
	# **ERPNext 16 keeps `is_consolidated` only with the flag beside it** (`docs/17`
	# break 20): without it the invoice is reset to an ordinary one, every line
	# and tax recomputed, the way `POS Invoice Merge Log` sets both.
	entry.flags.is_consolidated = True
	entry.insert()
	entry.submit()
	return entry.name


def _owed_terms(method: str, customer: str, company: str) -> dict:
	"""The receivable a credit method's sales are billed on."""
	account = frappe.db.get_value(
		"Mode of Payment Account", {"parent": method, "company": company}, "default_account"
	)
	if not account or frappe.db.get_value("Account", account, "account_type") != "Receivable":
		frappe.throw(
			_(
				"Give the payment method {0} a receivable account on {1}: what is settled with it is "
				"billed to the customer who owes it when the day is posted."
			).format(method, company)
		)
	return {"customer": customer, "debit_to": account}


# --------------------------------------------------------------------------- #
# Stock
# --------------------------------------------------------------------------- #


def _post_stock(batch) -> dict:
	earlier = frappe.get_all(
		BATCH,
		filters={
			"branch": batch.branch,
			"posting_date": ("<", batch.posting_date),
			"stock_status": ("not in", DONE),
		},
		pluck="name",
		limit=1,
	)
	if earlier:
		frappe.throw(
			_(
				"The stock of {0} is not posted yet, and a day's stock is taken after the day before it."
			).format(earlier[0])
		)

	rows = _invoices(batch)
	_stamp_standard_costs(batch)
	sold = _stock_rows([row.name for row in rows if not cint(row.is_return)])
	returned = _stock_rows([row.name for row in rows if cint(row.is_return)])
	if not sold and not returned:
		return {"stock_status": "Nothing To Post"}

	_assert_priced(_by_shelf(sold), batch)
	_assert_on_the_shelf(_by_shelf(sold))

	# **What came back goes on the shelf, or it is waste** (`D-315`): a bottle of
	# water is sold again, a burger is not. Waste stays out of the warehouse —
	# it was used — and its cost leaves cost of sales for the waste account.
	back = [row for row in returned if not row.wasted]
	wasted = [row for row in returned if row.wasted]

	made = {"stock_status": "Posted"}
	if sold:
		made["stock_issue"] = _stock_entry(batch, "Material Issue", _by_shelf(sold))
		_stamp_costs(batch, made["stock_issue"], is_return=0)
	if back:
		made["stock_receipt"] = _stock_entry(batch, "Material Receipt", _by_shelf(back))
		_stamp_costs(batch, made["stock_receipt"], is_return=1)
	if wasted:
		made["waste_entry"] = _waste_entry(batch, wasted)
	return made


def _items_of(batch) -> set[str]:
	"""Everything the batch's bills name: their lines, and the recipes under them."""
	found = set()
	for doctype in (SALE_ITEM, "Packed Item"):
		row = frappe.qb.DocType(doctype)
		found.update(
			frappe.qb.from_(row)
			.select(row.item_code)
			.distinct()
			.where((row.parenttype == SALE) & row.parent.isin(_invoices_in(batch)))
			.run(pluck=True)
		)
	return found


def _invoices_in(batch, is_return: int | None = None):
	"""The batch's invoices, as a subquery — a day's bills are too many to list by name."""
	invoice = frappe.qb.DocType(SALE)
	of_batch = invoice.rpos_posting_batch == batch.name
	return (
		frappe.qb.from_(invoice)
		.select(invoice.name)
		.where(of_batch if is_return is None else of_batch & (invoice.is_return == is_return))
	)


def _stamp_standard_costs(batch) -> None:
	"""A dish kept without stock and without a recipe costs what its item card says (`D-314`).

	That is the whole cost model of a restaurant that keeps no stock: a
	Valuation Rate typed on the dish. ERPNext read it onto every Sales Invoice
	line; a POS Invoice line has nowhere to carry it until this writes it.
	"""
	line = frappe.qb.DocType(SALE_ITEM)
	in_batch = _invoices_in(batch)
	sold = (
		frappe.qb.from_(line)
		.select(line.item_code)
		.distinct()
		.where(line.parent.isin(in_batch) & (line.parenttype == SALE))
		.run(pluck=True)
	)
	if not sold:
		return

	recipes = set(
		frappe.get_all("Product Bundle", filters={"new_item_code": ("in", sold)}, pluck="new_item_code")
	)
	for item in frappe.get_all(
		"Item",
		filters={"name": ("in", sold), "is_stock_item": 0, "valuation_rate": (">", 0)},
		fields=["name", "valuation_rate"],
	):
		if item.name in recipes:
			# Its ingredients carry the cost, each on its own recipe row.
			continue
		(
			frappe.qb.update(line)
			.set(line[LINE_COST], flt(item.valuation_rate))
			.where(line.parent.isin(in_batch) & (line.parenttype == SALE) & (line.item_code == item.name))
			.run()
		)


def _stamp_costs(batch, stock_entry: str, *, is_return: int) -> None:
	"""Write what each item cost onto the bills that sold it (`D-314`).

	The stock ledger knows the cost of the day's cheese; it does not know which
	bill sold which slice, and a POS Invoice has no ledger of its own. So the
	rate the ledger used is written back onto the lines and recipe rows of the
	batch's invoices — once, when the stock is taken — and a report reads a
	sale's cost off the sale, as it did when every sale posted itself.

	**A fact about the day it was posted, not a live figure.** A purchase keyed
	later with an older date makes ERPNext re-value the issue in the ledger; the
	rate stamped here stays what it was.
	"""
	ledger = frappe.qb.DocType("Stock Ledger Entry")
	line = frappe.qb.DocType(SALE_ITEM)
	in_batch = _invoices_in(batch, is_return)
	# What was thrown away did not come back at any rate: its rows stay empty.
	thrown = frappe.qb.from_(line).select(line.name).where(line.parent.isin(in_batch) & (line[WASTED] == 1))
	kept = {
		SALE_ITEM: lambda row: row[WASTED] == 0,
		"Packed Item": lambda row: row.parent_detail_docname.notin(thrown),
	}

	for item, warehouse, qty, value in (
		frappe.qb.from_(ledger)
		.select(
			ledger.item_code, ledger.warehouse, Sum(ledger.actual_qty), Sum(ledger.stock_value_difference)
		)
		.where((ledger.voucher_no == stock_entry) & (ledger.is_cancelled == 0))
		.groupby(ledger.item_code, ledger.warehouse)
		.run()
	):
		rate = abs(flt(value) / flt(qty)) if flt(qty) else 0.0
		for doctype, field in ((SALE_ITEM, LINE_COST), ("Packed Item", "incoming_rate")):
			row = frappe.qb.DocType(doctype)
			(
				frappe.qb.update(row)
				.set(row[field], rate)
				.where(
					row.parent.isin(in_batch)
					& (row.parenttype == SALE)
					& (row.item_code == item)
					& (row.warehouse == warehouse)
					& kept[doctype](row)
				)
				.run()
			)


def _stock_rows(invoices: list[str]) -> list[frappe._dict]:
	"""What the bills moved, read off the bills: their stock lines and their recipe rows.

	Each row knows the line it belongs to — itself, or the dish whose recipe it
	is — and, on a credit note, the sold line that one takes back and whether it
	was thrown away.
	"""
	if not invoices:
		return []

	lines = get_all_in(
		SALE_ITEM,
		filters={"parent": ("in", invoices), "parenttype": SALE},
		fields=[
			"name as line",
			"item_code",
			"warehouse",
			"stock_qty as qty",
			f"{RETURNED_LINE} as sold_line",
			WASTED,
		],
	)
	of_line = {line.line: line for line in lines}
	recipe = get_all_in(
		"Packed Item",
		filters={"parent": ("in", invoices), "parenttype": SALE},
		fields=["parent_detail_docname as line", "item_code", "warehouse", "qty"],
	)
	for row in recipe:
		dish = of_line.get(row.line) or frappe._dict()
		row.update(sold_line=dish.get("sold_line"), is_recipe_row=True)
		row[WASTED] = dish.get(WASTED)

	rows = lines + recipe
	stocked = set(
		frappe.get_all(
			"Item",
			filters={"name": ("in", list({row.item_code for row in rows})), "is_stock_item": 1},
			pluck="name",
		)
	)
	# An item kept without stock moves nothing: a restaurant that keeps no stock
	# at all posts its accounts and no stock entry (`docs/14` §5.2).
	kept = [row for row in rows if row.item_code in stocked and flt(row.qty)]
	for row in kept:
		row.qty = abs(flt(row.qty))
		row.wasted = cint(row.get(WASTED))
	return kept


def _by_shelf(rows: list) -> dict[tuple[str, str], float]:
	"""(item, warehouse) -> quantity."""
	shelf: dict[tuple[str, str], float] = {}
	for row in rows:
		key = (row.item_code, row.warehouse)
		shelf[key] = shelf.get(key, 0.0) + row.qty
	return shelf


def _waste_entry(batch, wasted: list) -> str | None:
	"""Move what was thrown away from cost of sales to the waste account (`D-315`).

	**At what it cost when it was sold** — read off the sale's own rows, where
	the posting that took it wrote it (`D-314`) — so the entry undoes exactly
	what the sale charged. No stock moves: the food was used either way.

	None when what was thrown away had no cost to move: a dish with no recipe
	and no price on its card.
	"""
	sold_lines = list({row.sold_line for row in wasted if row.sold_line})
	line_cost = {
		row.name: row[LINE_COST]
		for row in get_all_in(SALE_ITEM, filters={"name": ("in", sold_lines)}, fields=["name", LINE_COST])
	}
	recipe_cost = {
		(row.parent_detail_docname, row.item_code): flt(row.incoming_rate)
		for row in get_all_in(
			"Packed Item",
			filters={"parent_detail_docname": ("in", sold_lines), "parenttype": SALE},
			fields=["parent_detail_docname", "item_code", "incoming_rate"],
		)
	}

	by_cost_account: dict[str, float] = {}
	for row in wasted:
		rate = (
			recipe_cost.get((row.sold_line, row.item_code))
			if row.get("is_recipe_row")
			else flt(line_cost.get(row.sold_line))
		)
		if rate:
			credit = _cost_account(row.item_code, batch.company)
			by_cost_account[credit] = by_cost_account.get(credit, 0.0) + row.qty * rate

	total = flt(sum(by_cost_account.values()), 2)
	if not total:
		return None

	# **Required, not optional** (the owner's call). Waste left in cost of sales
	# hides inside the food cost of what did sell; a day with waste in it is not
	# posted until somebody says where waste goes.
	account = frappe.db.get_single_value("Restaurant POS Settings", "waste_account")
	if not account or frappe.db.get_value("Account", account, "company") != batch.company:
		frappe.throw(
			_(
				"Choose the Waste Account of {0} in Restaurant POS Settings: {1} of returned food was "
				"thrown away, and it is charged there."
			).format(batch.company, frappe.format_value(total, {"fieldtype": "Currency"}))
		)

	date = getdate(batch.posting_date)
	center = frappe.get_cached_value("Company", batch.company, "cost_center")
	entry = frappe.get_doc(
		{
			"doctype": "Journal Entry",
			"voucher_type": "Journal Entry",
			"company": batch.company,
			"posting_date": date,
			"rpos_posting_batch": batch.name,
			"user_remark": _("Returned and thrown away") + " — " + _remark(batch),
			"accounts": [
				{"account": account, "debit_in_account_currency": total, "cost_center": center},
				*(
					{"account": credit, "credit_in_account_currency": flt(amount, 2), "cost_center": center}
					for credit, amount in sorted(by_cost_account.items())
				),
			],
		}
	)
	# The parts are rounded one by one and the whole once: the halala between
	# them goes on the last credit, or the entry does not balance.
	drift = flt(total - sum(row.credit_in_account_currency for row in entry.accounts[1:]), 2)
	entry.accounts[-1].credit_in_account_currency = flt(
		entry.accounts[-1].credit_in_account_currency + drift, 2
	)
	entry.flags.ignore_permissions = True
	entry.insert()
	entry.submit()
	return entry.name


def _assert_priced(sold: dict, batch) -> None:
	"""Refuse to start while an ingredient has no cost — rather than fail half way.

	**The warehouse is said, and where else the item is.** A cost is kept per
	warehouse: told only to «enter a purchase», the owner had entered one, into
	another warehouse, and read the same words again (`D-499`).
	"""
	from erpnext.stock.stock_ledger import get_valuation_rate

	unpriced = sorted(
		(item, warehouse)
		for item, warehouse in sold
		if not flt(
			# The voucher is "any but this one"; a name no document has, because a
			# null there matches nothing at all and every item reads as unpriced.
			get_valuation_rate(
				item,
				warehouse,
				"Stock Entry",
				batch.name,
				company=batch.company,
				raise_error_if_no_rate=False,
			)
		)
	)
	if unpriced:
		elsewhere = {}
		for row in frappe.get_all(
			"Bin",
			filters={
				"item_code": ("in", [item for item, _warehouse in unpriced]),
				"warehouse": ("in", frappe.get_all("Warehouse", {"company": batch.company}, pluck="name")),
				"actual_qty": (">", 0),
			},
			fields=["item_code", "warehouse", "actual_qty"],
			order_by="actual_qty desc",
		):
			elsewhere.setdefault(row.item_code, _("{0} in {1}").format(f"{row.actual_qty:g}", row.warehouse))
		frappe.throw(
			_(
				"These items have no cost yet in the warehouse the till sells from, so what was sold of "
				"them cannot be valued: {0}. Transfer or purchase them into that warehouse, or enter a "
				"Valuation Rate on the item card, then post again."
			).format(
				", ".join(
					_("{0} in {1} (there are {2})").format(item, warehouse, elsewhere[item])
					if item in elsewhere
					else _("{0} in {1}").format(item, warehouse)
					for item, warehouse in unpriced
				)
			)
		)


def _assert_on_the_shelf(sold: dict) -> None:
	"""Where stock may not go below zero, name everything that is short — all of it, at once.

	ERPNext stops at the first item it cannot take, in its own words and one
	at a time: the owner's first trial took three postings to learn of four
	ingredients (`D-325`). A dish is never refused for its ingredients at the
	till (`D-321`), so a kitchen that has not entered its deliveries meets this
	every evening — and is told both ways out.
	"""
	if cint(frappe.db.get_single_value("Stock Settings", "allow_negative_stock")):
		return

	items = list({item for item, _warehouse in sold})
	lenient = set(
		frappe.get_all("Item", filters={"name": ("in", items), "allow_negative_stock": 1}, pluck="name")
	)
	shelf = {
		(row.item_code, row.warehouse): flt(row.actual_qty)
		for row in frappe.get_all(
			"Bin",
			filters={"item_code": ("in", items), "warehouse": ("in", list({wh for _item, wh in sold}))},
			fields=["item_code", "warehouse", "actual_qty"],
		)
	}
	short = sorted(
		(item, flt(qty - shelf.get((item, warehouse), 0.0), 3))
		for (item, warehouse), qty in sold.items()
		if item not in lenient and qty - shelf.get((item, warehouse), 0.0) > 1e-6
	)
	if short:
		frappe.throw(
			_(
				"Not enough stock to take what was sold: {0}. Enter what was received, or tick "
				"Allow Negative Stock in Stock Settings, then post again."
			).format(", ".join(_("{0} short by {1}").format(item, f"{missing:g}") for item, missing in short))
		)


def _stock_entry(batch, purpose: str, moved: dict) -> str:
	date = getdate(batch.posting_date)
	issue = purpose == "Material Issue"
	rows = []
	for (item, warehouse), qty in sorted(moved.items()):
		row = {"item_code": item, "qty": qty, "expense_account": _cost_account(item, batch.company)}
		row["s_warehouse" if issue else "t_warehouse"] = warehouse
		if not issue:
			# What comes back comes back at what the shelf is worth today, as
			# ERPNext values a return of a moving-average item (`docs/14` §8.1).
			row["basic_rate"] = flt(
				frappe.db.get_value("Bin", {"item_code": item, "warehouse": warehouse}, "valuation_rate")
			)
		rows.append(row)

	entry = frappe.get_doc(
		{
			"doctype": "Stock Entry",
			"stock_entry_type": purpose,
			"company": batch.company,
			"set_posting_time": 1,
			"posting_date": date,
			"posting_time": _time_on(date),
			"rpos_posting_batch": batch.name,
			"remarks": _remark(batch),
			"items": rows,
		}
	)
	entry.flags.ignore_permissions = True
	entry.insert()
	entry.submit()
	return entry.name


def _cost_account(item: str, company: str) -> str:
	"""Where an item's cost of sales goes: its own default, else the company's."""
	return frappe.db.get_value(
		"Item Default", {"parent": item, "company": company}, "expense_account"
	) or frappe.get_cached_value("Company", company, "default_expense_account")


# --------------------------------------------------------------------------- #


def _time_on(date) -> str:
	"""The end of a day that is over; now, for a day still running — never a moment yet to come."""
	return nowtime() if getdate(date) >= getdate(nowdate()) else "23:59:59"


def _remark(batch) -> str:
	day = f" | {_('POS Day')}: {batch.restaurant_shift}" if batch.restaurant_shift else ""
	return _("Till sales of {0} on {1} — {2}").format(batch.branch, batch.posting_date, batch.name) + day


def _reason(error: Exception) -> str:
	return frappe.utils.strip_html(str(error) or type(error).__name__)[:500]
