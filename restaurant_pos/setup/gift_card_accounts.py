# Copyright (c) 2026, RPOS and contributors
# For license information, please see license.txt

"""Where a gift card's money sits until somebody eats it (`D-256`).

**A card sold is not a sale.** The restaurant has taken cash and given nothing
but a promise, so the money is a **liability** until the guest comes back — the
treatment every accounting standard and every till in this trade uses.

**And in Saudi Arabia no VAT is due when the card is sold.** Article 19 of the
VAT Implementing Regulations treats a face-value voucher sold at its face value
as no supply at all; the tax falls when the card is redeemed, on the food. So a
card sale never becomes a `Sales Invoice` here — it is a journal entry, cash in
against the liability. (Europe's single-purpose voucher rule taxes at issue,
which is why copying an English-language guide would have been wrong.)

**Spending one goes through a clearing account** (`docs/17` break 9a). The
mode pointed straight at the liability until ERPNext 16 allowed a payment mode
only a bank, cash or receivable account. So the mode points at «تسوية بطاقات
الهدايا», an asset that is zero at the end of every posting: the day's
invoice debits it, and the posting, in the same transaction, debits the
liability and credits it back. The end state is the one `D-256` designed —
liability down, revenue and VAT up — and the liability's balance still
reconciles against the sum of the cards. The liability is named on the mode's
company row, in `rpos_liability_account`.

**Never overwritten**, like the drawer's accounts (`D-246`): an account that
exists is left alone, and a mode already pointing somewhere keeps its account.

Refs: FR-11.5, D-246, D-256
"""

import frappe
from frappe import _

from restaurant_pos.setup import accounts
from restaurant_pos.setup.defaults import ZATCA_MEANS_UNDEFINED, fill_zatca_means
from restaurant_pos.utils.company import site_company

#: The liability. Under Current Liabilities, where ERPNext's standard chart puts
#: money owed within the year — which is what an unspent card is.
ACCOUNT = {
	"account_name": "بطاقات هدايا غير مستخدمة",
	"under": accounts.CURRENT_LIABILITIES,
	"branch_of": "Payable",
	"root_type": "Liability",
}

#: Where a spent card's money passes through on the day it is posted: debited by
#: the invoice, credited by the posting's entry, zero after every batch. `Bank`
#: because ERPNext 16 accepts nothing else that is not cash or a receivable.
CLEARING = {
	"account_name": "تسوية بطاقات الهدايا",
	"under": ("Current Assets",),
	"beside": "Bank",
	"branch_of": "Cash",
	"root_type": "Asset",
	"account_type": "Bank",
}

#: What the cashier taps to spend a card. Not a till method: the money came in
#: when the card was sold, so counting it again at the close would show a drawer
#: holding cash that nobody ever put there (`D-029`).
MODE_OF_PAYMENT = "بطاقة هدايا"


def setup(company: str | None = None) -> dict[str, str | None]:
	"""Create the account and the payment mode if they are missing."""
	company = site_company(company)
	if not company:
		return {}

	account, clearing = both(company)
	try:
		mode = _ensure_mode(company, account, clearing)
	except frappe.MandatoryError as error:
		# **Another app's required field, whose value is not ours to invent.**
		# `ksa_compliance` makes a ZATCA payment-means code mandatory on every
		# payment mode, and which code a gift card carries is a tax answer. This
		# ran inside `after_migrate`, so the refusal stopped every step after it
		# on the user's site, migrate after migrate, with nobody told (`D-262`).
		# Said in the Error Log instead; the manager creates the mode by hand
		# with its code and ticks «Gift Card», and the next migrate links the
		# account to it. No
		# rollback: the insert is refused in validation, before it writes, and
		# a rollback here would undo everything `after_migrate` did before it.
		frappe.log_error(
			title=f"Payment mode «{MODE_OF_PAYMENT}» was not created",
			message=f"{error}\n\nCreate a Mode of Payment with that field filled and tick "
			"«Gift Card» on it — any name will do; the next migrate links the gift card "
			"account to it.",
		)
		mode = None
	return {"account": account, "mode_of_payment": mode}


def both(company: str) -> tuple[str | None, str | None]:
	"""(what is owed to the holders, the clearing account), made if missing.

	One made by hand under the same name is used only if it is the right kind: a
	liability under Assets would be refused on the method, not repaired.
	"""
	owed = accounts.ensure(company, **ACCOUNT)
	clearing = accounts.ensure(company, **CLEARING)
	if _root_type(owed) != "Liability":
		owed = None
	if clearing and frappe.db.get_value("Account", clearing, "account_type") != "Bank":
		clearing = None
	return owed, clearing


def fill(doc, method=None) -> None:
	"""`Mode of Payment.before_validate` — tick «Gift Card», save, and the accounts are there (`D-478`).

	An accountant cannot guess that a card needs a clearing account and a liability,
	nor where they go. Only what is empty is filled: a choice made stays.
	"""
	if not doc.get("rpos_is_gift_card"):
		return

	if not doc.accounts and (company := site_company()):
		doc.append("accounts", {"company": company})

	for row in doc.accounts:
		if not row.company or (row.default_account and row.rpos_liability_account):
			continue
		owed, clearing = both(row.company)
		row.default_account = row.default_account or clearing
		row.rpos_liability_account = row.rpos_liability_account or owed
		if not row.default_account or not row.rpos_liability_account:
			frappe.throw(
				_(
					"The gift card accounts of {0} could not be made. Ask the accountant for two: "
					"a liability for unused cards, and a clearing account of type Bank."
				).format(row.company)
			)


def _ensure_mode(company: str, account: str | None, clearing: str | None = None) -> str | None:
	"""The gift card payment mode, pointed at the liability account for this company.

	**Found by its tick, not by its name** (`D-264`). A site whose manager made
	their own — in their words, in their language — keeps theirs once it is
	ticked. Only when nothing is ticked does the name come in: a mode already
	called «بطاقة هدايا» (every site set up before the tick existed) is ticked,
	and a site with neither gets one.
	"""
	name = frappe.db.get_value("Mode of Payment", {"rpos_is_gift_card": 1}, "name")
	if not name and frappe.db.exists("Mode of Payment", MODE_OF_PAYMENT):
		name = MODE_OF_PAYMENT
		frappe.db.set_value("Mode of Payment", name, "rpos_is_gift_card", 1)
	if not name:
		mode = frappe.get_doc(
			{
				"doctype": "Mode of Payment",
				"mode_of_payment": MODE_OF_PAYMENT,
				"enabled": 1,
				"type": "General",
				"rpos_is_gift_card": 1,
			}
		)
		fill_zatca_means(mode, ZATCA_MEANS_UNDEFINED)
		name = mode.insert(ignore_permissions=True).name

	# **Not credit, and this is enforced rather than left to whoever edited it**
	# (`D-257`). `rpos_is_credit` means *the money is still owed* — a delivery
	# platform, a company account — and it makes the invoice `is_pos = 0` with no
	# payment rows at all. Marked credit, a card-paid bill never touched the
	# liability account and left a receivable against a guest who owed nothing.
	# A card **is** settled; it simply settles from a balance instead of from the
	# drawer, and the drawer's own exclusion is `kind` in `utils/shift`.
	if frappe.db.get_value("Mode of Payment", name, "rpos_is_credit"):
		frappe.db.set_value("Mode of Payment", name, "rpos_is_credit", 0)

	if not account or not clearing:
		return name

	mode = frappe.get_doc("Mode of Payment", name)
	row = next((row for row in mode.accounts if row.company == company), None)
	if row:
		# **A site from before ERPNext 16** points the mode at the liability
		# itself. Moved to the clearing account, with the liability kept beside
		# it — written to the row, because saving the mode would re-validate
		# fields of other apps that are not ours to fill.
		if not row.rpos_liability_account and _root_type(row.default_account) == "Liability":
			frappe.db.set_value(
				row.doctype,
				row.name,
				{"rpos_liability_account": row.default_account, "default_account": clearing},
				update_modified=False,
			)
		elif not row.rpos_liability_account:
			frappe.db.set_value(
				row.doctype, row.name, "rpos_liability_account", account, update_modified=False
			)
		return name

	mode.append(
		"accounts", {"company": company, "default_account": clearing, "rpos_liability_account": account}
	)
	# A method made before the ZATCA app was installed has no code, and saving it
	# would be refused for the field that app made mandatory (`D-306`).
	fill_zatca_means(mode, ZATCA_MEANS_UNDEFINED)
	mode.save(ignore_permissions=True)
	return name


def _root_type(account: str | None) -> str | None:
	return frappe.db.get_value("Account", account, "root_type") if account else None
