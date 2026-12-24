# Copyright (c) 2026, RPOS and contributors
# For license information, please see license.txt

"""Let the managers' sets approve cash in and out of the drawer (`D-449`).

The right shipped with the feature (`D-245`) and was never added to the sets in
`setup/defaults.py`, so on every site no manager's PIN could approve a movement
until somebody ticked the box by hand.

**It only grants.** The column is not new, so a cashier's box somebody ticked
stays ticked. Only the shipped sets; idempotent.
"""

import frappe

from restaurant_pos.setup.defaults import PERMISSION_SETS

FIELD = "can_move_drawer_cash"


def execute():
	for role, values in PERMISSION_SETS.items():
		if values[FIELD] and frappe.db.exists("POS Permission Set", role):
			frappe.db.set_value("POS Permission Set", role, FIELD, 1, update_modified=False)
