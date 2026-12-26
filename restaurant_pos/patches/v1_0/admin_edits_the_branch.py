# Copyright (c) 2026, RPOS and contributors
# For license information, please see license.txt

"""Restaurant Admin edits the branch (`D-470`).

A new site is given it by `grant_erpnext_permissions`, which leaves a role that
already has a line on the DocType alone. An existing one has the line `D-466`
wrote: pick a branch's name, nothing more. That line is widened, and one an
administrator changed since is theirs.
"""

import frappe
from frappe.permissions import update_permission_property

ROLE = "Restaurant Admin"


def execute():
	line = frappe.db.get_value(
		"Custom DocPerm",
		{"parent": "Branch", "role": ROLE, "permlevel": 0},
		["select", "read", "write"],
		as_dict=True,
	)
	if line and line["select"] and not line.read and not line.write:
		for right in ("read", "write"):
			update_permission_property("Branch", ROLE, 0, right, 1)
