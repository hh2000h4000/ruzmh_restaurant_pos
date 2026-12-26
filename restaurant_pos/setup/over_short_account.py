# Copyright (c) 2026, RPOS and contributors
# For license information, please see license.txt

"""Where a drawer's shortage or overage is written off, when the accountant says so (`D-357`).

A drawer that counts out short has money missing from the cash account the
books say is there. **The till does not decide what that is**: Toast, Square
and Foodics report it and leave it to the accountant, and so does Vitec where
the owner learned the trade — a shortage may be charged to the cashier, written
off, or found to be a float nobody counted. This is the account for the second
of those, shipped the way the waste account is (`D-315`): created once, and
never overwritten — an account a restaurant chose in the settings stays chosen.
"""

import frappe

from restaurant_pos.setup import accounts
from restaurant_pos.utils.company import site_company

ACCOUNT_NAME = "عجز وزيادة الصندوق"

SETTINGS = "Restaurant POS Settings"


def setup(company: str | None = None) -> str | None:
	"""Make the account if it is missing, and name it in the settings if they name none."""
	chosen = frappe.db.get_single_value(SETTINGS, "over_short_account")
	if chosen:
		return chosen

	company = site_company(company)
	if not company:
		return None

	# With the running costs, not beside cost of sales: a till shortage is not
	# the cost of anything sold.
	account = accounts.ensure(
		company,
		ACCOUNT_NAME,
		root_type="Expense",
		under=accounts.INDIRECT_EXPENSES,
		beside="Cost of Goods Sold",
	)
	if account:
		frappe.db.set_single_value(SETTINGS, "over_short_account", account)
	return account
