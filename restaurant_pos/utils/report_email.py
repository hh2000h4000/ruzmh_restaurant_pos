# Copyright (c) 2026, RPOS and contributors
# For license information, please see license.txt

"""The financial report, by email, when a drawer or a day is closed (`D-471`).

The owner is not in the shop at one in the morning. The branch names who is
told and of what; the figures are `printing.shift_report_context`, the same
the paper is drawn from, so the two cannot disagree.

**A mail never costs a close.** It is queued after the close has committed, and
whatever goes wrong with it is an Error Log, not a refused count.

Refs: FR-8.3, D-219, D-471
"""

import frappe
from frappe import _
from frappe.utils import validate_email_address

from restaurant_pos.utils import low_stock, printing

DRAWER, DAY = "rpos_email_drawer_report", "rpos_email_day_report"
LOW_STOCK = "rpos_email_low_stock"


def queue(
	branch: str, *, opening_entry: str | None = None, shift: str | None = None, swept: bool = False
) -> None:
	"""Send the report of a drawer or a day just closed, if its branch asked for it.

	``swept`` is a drawer the day's close shut: the day's own mail lists it, so it
	has one of its own only where the branch does not get the day's.
	"""
	wants = frappe.db.get_value("Branch", branch, ["rpos_report_emails", DRAWER, DAY], as_dict=True)
	if not wants or not wants.rpos_report_emails or not wants[DAY if shift else DRAWER]:
		return
	if swept and wants[DAY]:
		return

	try:
		frappe.enqueue(
			"restaurant_pos.utils.report_email.send",
			queue="short",
			enqueue_after_commit=True,
			branch=branch,
			opening_entry=opening_entry,
			shift=shift,
		)
	except Exception:
		frappe.log_error(title=f"RPOS report email for {opening_entry or shift}")


def send(*, branch: str, opening_entry: str | None = None, shift: str | None = None) -> None:
	"""Put the mail in ERPNext's own queue, which retries it."""
	try:
		context = printing.shift_report_context(opening_entry=opening_entry, shift=shift)
		frappe.sendmail(
			recipients=addresses(frappe.db.get_value("Branch", branch, "rpos_report_emails")),
			subject=subject(context, shift),
			template="rpos_shift_report",
			args={
				**context,
				"title": "إقفال اليوم" if shift else "إقفال الدرج",
				"to_buy": _to_buy(branch) if shift else [],
			},
			reference_doctype="Restaurant Shift" if shift else "POS Opening Entry",
			reference_name=shift or opening_entry,
			add_unsubscribe_link=0,
		)
	except Exception:
		frappe.log_error(title=f"RPOS report email for {opening_entry or shift}")


def send_low_stock(found: dict[str, list]) -> None:
	"""What just reached its level, to whoever each branch reports to (`D-479`).

	**One mail to an address, however many of its branches it is about** (`D-481`):
	branches selling from one store room ran out of the same bag, not of three.
	"""
	about: dict[str, list[str]] = {}
	written = {}
	for branch, rows in found.items():
		wants = frappe.db.get_value("Branch", branch, ["rpos_report_emails", LOW_STOCK], as_dict=True)
		if not rows or not wants or not wants[LOW_STOCK]:
			continue
		for email in addresses(wants.rpos_report_emails):
			written.setdefault(email.lower(), email)
			branches = about.setdefault(email.lower(), [])
			if branch not in branches:
				branches.append(branch)

	# Those who hear of the same branches share a mail.
	together: dict[tuple, list[str]] = {}
	for email, branches in about.items():
		together.setdefault(tuple(branches), []).append(written[email])

	for branches, emails in together.items():
		rows = list({(row.item, row.warehouse): row for branch in branches for row in found[branch]}.values())
		names = "، ".join(branches)
		try:
			frappe.sendmail(
				recipients=emails,
				subject=f"نقص المخزون ({len(rows)}) · {names}",
				template="rpos_low_stock",
				args={"branch": names, "to_buy": rows},
				add_unsubscribe_link=0,
			)
		except Exception:
			frappe.log_error(title=f"RPOS low stock email for {names}"[:140])


def missing(branch) -> str | None:
	"""Why the low stock mail this branch asked for reaches nobody (`D-480`).

	That box is ticked from the start, so unlike the others it can be on with no
	address written: a promise nobody made, unless it is said.
	"""
	if not branch.get(LOW_STOCK):
		return None
	if not branch.get("rpos_report_emails"):
		return _("No email address is written on the branch.")
	if not _can_send():
		return _("No outgoing email account is set up on this system.")
	return None


def say_what_is_missing(doc, method=None) -> None:
	"""`Branch.onload` — beside the box, where it can be fixed."""
	why = missing(doc)
	if why:
		doc.set_onload("rpos_email_missing", _("This email reaches nobody yet. {0}").format(why))


def _can_send() -> bool:
	return bool(frappe.db.exists("Email Account", {"enable_outgoing": 1, "default_outgoing": 1}))


def _to_buy(branch: str) -> list[dict]:
	"""The shopping list under the day's figures — which are sent whatever becomes of it."""
	try:
		return low_stock.low([branch])
	except Exception:
		frappe.log_error(title=f"RPOS low stock list for {branch}")
		return []


def subject(context: dict, shift: str | None) -> str:
	"""Arabic, as the paper is. No amounts: a subject is read on a locked phone."""
	what = f"إقفال اليوم Z{context['report']['z_number']}" if shift else f"إقفال الدرج · {context['who']}"
	return f"{what} · {context['branch']} · {context['closed']}"


def addresses(text: str | None) -> list[str]:
	"""One to a line, or between commas."""
	return [
		part.strip() for part in (text or "").replace("\n", ",").replace(";", ",").split(",") if part.strip()
	]


def check_branch(doc, method=None) -> None:
	"""On the branch form, where whoever can fix it is standing."""
	emails = addresses(doc.rpos_report_emails)
	for email in emails:
		validate_email_address(email, throw=True)
	doc.rpos_report_emails = "\n".join(emails)

	if not emails:
		if doc.get(DRAWER) or doc.get(DAY):
			frappe.throw(_("Write the email address the financial report goes to."))
		return
	if not (doc.get(DRAWER) or doc.get(DAY) or doc.get(LOW_STOCK)):
		return
	if not _can_send():
		frappe.msgprint(
			_(
				"No outgoing email is set up on this system, so the report will not be sent. Add an Email Account and make it the default for outgoing."
			),
			indicator="orange",
		)
