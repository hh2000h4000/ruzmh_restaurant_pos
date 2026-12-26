# Copyright (c) 2026, RPOS and contributors
# For license information, please see license.txt

"""The one place this app makes an account in a restaurant's books (`D-478`).

Five modules each made their own, and three looked for ERPNext's English groups
by name. A Saudi chart is numbered and in Arabic, so nothing was found, nothing
was made and nothing was said: an accountant was left to build the gift cards'
two accounts by hand, which nobody can guess. So the place is read off the
company's own accounts instead — beside its bank, its cash, its payables — which
every chart has, whatever it calls them.

**Found by its name in the chart, not by its document's**: a numbered account is
called «1201020003 - تسوية بطاقات الهدايا - CO», and one made by hand is the one
used, never made again.
"""

import frappe

#: What a group of current liabilities or indirect expenses is called.
CURRENT_LIABILITIES = (
	"Current Liabilities",
	"الالتزامات المتداولة",
	"التزامات متداولة",
	"الخصوم المتداولة",
	"خصوم متداولة",
	"المطلوبات المتداولة",
)
INDIRECT_EXPENSES = ("Indirect Expenses", "مصروفات غير مباشرة", "المصروفات غير المباشرة")


def ensure(
	company: str,
	account_name: str,
	*,
	root_type: str,
	account_type: str | None = None,
	under: tuple[str, ...] = (),
	beside: str | None = None,
	branch_of: str | None = None,
) -> str | None:
	"""The account, or the one made in its place; None when the chart has no place for it.

	``under`` names the group to look for first. ``beside`` is an account type whose
	own group will do, and ``branch_of`` one whose whole main branch will: gift cards
	are owed like suppliers are, but are not a supplier.
	"""
	there = frappe.db.get_value("Account", {"company": company, "account_name": account_name, "is_group": 0})
	if there:
		return there

	parent = _named(company, root_type, under) or _parent_of(company, beside)
	if not parent and branch_of:
		parent = _main_branch(_parent_of(company, branch_of))
	if not parent or frappe.db.get_value("Account", parent, "root_type") != root_type:
		return None

	account = frappe.get_doc(
		{
			"doctype": "Account",
			"account_name": account_name,
			"account_number": _next_number(company, parent),
			"parent_account": parent,
			"company": company,
			"root_type": root_type,
			"account_type": account_type,
			"is_group": 0,
		}
	)
	frappe.db.savepoint("rpos_account")
	try:
		return account.insert(ignore_permissions=True).name
	except frappe.ValidationError:
		# Runs inside a migrate: a chart that refuses must not stop the rest (`D-262`).
		frappe.db.rollback(save_point="rpos_account")
		frappe.log_error(title=f"Account «{account_name}» was not created")
		return None


def _named(company: str, root_type: str, names: tuple[str, ...]) -> str | None:
	if not names:
		return None
	return frappe.db.get_value(
		"Account",
		{"company": company, "is_group": 1, "root_type": root_type, "account_name": ("in", names)},
	)


#: Where the company itself names its account of a type.
COMPANY_FIELDS = {
	"Bank": "default_bank_account",
	"Cash": "default_cash_account",
	"Payable": "default_payable_account",
	"Receivable": "default_receivable_account",
	"Cost of Goods Sold": "default_expense_account",
}


def _parent_of(company: str, account_type: str | None) -> str | None:
	"""The group holding the company's account of this type: the one it names, else its first."""
	if not account_type:
		return None
	account = frappe.db.get_value("Company", company, COMPANY_FIELDS[account_type]) or frappe.db.get_value(
		"Account",
		{"company": company, "is_group": 0, "account_type": account_type, "disabled": 0},
		order_by="lft asc",
	)
	return frappe.db.get_value("Account", account, "parent_account") if account else None


def _main_branch(group: str | None) -> str | None:
	"""The branch just under the root that ``group`` is in."""
	while group:
		above = frappe.db.get_value("Account", group, "parent_account")
		if not above:
			return None
		if not frappe.db.get_value("Account", above, "parent_account"):
			return group
		group = above
	return None


def _next_number(company: str, parent: str) -> str | None:
	"""The number after the last one beside it; None where the chart is not numbered."""
	beside = [
		number
		for number in frappe.get_all("Account", filters={"parent_account": parent}, pluck="account_number")
		if (number or "").isdigit()
	]
	if not beside:
		return None

	last = max(beside, key=int)
	number = str(int(last) + 1).zfill(len(last))
	taken = frappe.db.exists("Account", {"company": company, "account_number": number})
	return None if taken or len(number) > len(last) else number
