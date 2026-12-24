# Copyright (c) 2026, RPOS and contributors
# For license information, please see license.txt

"""The entries the till wrote are corrected beside, never cancelled (`D-449`).

A day's stock, what its gift cards paid, a card's sale, cash moved in a drawer:
each has a record on our side — a posting batch, a card's balance, a movement,
a closing — that says the entry stands. Cancelled from the desk, the books lost
it and the record did not: the liability and the cards disagreed, and nothing
said so. The till's own invoice has been refused the same way since `D-063`.

A drawer difference's entry is the accountant's own and still cancels (`D-357`).
"""

import frappe
from frappe import _


def refuse_cancel(doc, method=None) -> None:
	"""``before_cancel`` of Stock Entry, Journal Entry and POS Closing Entry."""
	if doc.doctype == "POS Closing Entry":
		if frappe.db.get_value("POS Opening Entry", doc.pos_opening_entry, "rpos_restaurant_shift"):
			_refuse(
				_(
					"Drawer {0} has been counted and closed, and a count is not cancelled. "
					"Book its difference from the Drawer Variances report."
				).format(doc.name)
			)
		return

	if doc.get("rpos_posting_batch"):
		_refuse(
			_(
				"{0} is part of a posted day ({1}), so it is not cancelled. "
				"Correct it with a new entry on the same date."
			).format(doc.name, doc.rpos_posting_batch)
		)

	if doc.doctype != "Journal Entry":
		return

	card = frappe.db.get_value("POS Gift Card Entry", {"journal_entry": doc.name}, "gift_card")
	if card:
		_refuse(
			_("{0} is a gift card's entry. Cancel the card itself, from gift card {1}.").format(
				doc.name, card
			)
		)

	movement = frappe.db.get_value("POS Cash Movement", {"journal_entry": doc.name}, "name")
	if movement:
		_refuse(
			_(
				"{0} is cash moved in a drawer ({1}), so it is not cancelled. "
				"Correct it with a new entry on the same date."
			).format(doc.name, movement)
		)


def _refuse(message: str) -> None:
	frappe.throw(message, title=_("Written by the till"))
