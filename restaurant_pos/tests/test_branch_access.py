# Copyright (c) 2026, RPOS and contributors
# For license information, please see license.txt

"""Branch scoping.

Refs: 08_Security.md §1 layer 2, 02_backend_rules.md
"""

import frappe

from restaurant_pos.tests.integration import RPOSTestCase
from restaurant_pos.utils.permissions import validate_branch_access

BRANCH = "Riyadh"
CASHIER = "rpos_branch_cashier@example.com"


def _cashier() -> str:
	if not frappe.db.exists("User", CASHIER):
		frappe.get_doc(
			{
				"doctype": "User",
				"email": CASHIER,
				"first_name": "RPOS Branch Cashier",
				"send_welcome_email": 0,
				"roles": [{"role": "POS Cashier"}],
			}
		).insert(ignore_permissions=True)
	return CASHIER


class TestBranchAccess(RPOSTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.cashier = _cashier()
		frappe.db.commit()

	def tearDown(self):
		frappe.set_user("Administrator")
		for name in frappe.get_all(
			"User Permission", filters={"user": CASHIER, "allow": "Branch"}, pluck="name"
		):
			frappe.delete_doc("User Permission", name, force=True, ignore_permissions=True)
		frappe.db.commit()

	def test_an_unrestricted_cashier_may_work_in_any_branch(self):
		"""A single-branch restaurant configures nothing and everything works.

		The previous implementation asked whether the cashier could read the
		Branch DocType, which no POS role can — so every call failed.
		"""
		frappe.set_user(self.cashier)
		validate_branch_access(BRANCH)

	def test_a_restricted_cashier_is_held_to_their_branch(self):
		frappe.get_doc(
			{
				"doctype": "User Permission",
				"user": CASHIER,
				"allow": "Branch",
				"for_value": BRANCH,
			}
		).insert(ignore_permissions=True)
		frappe.db.commit()

		frappe.set_user(self.cashier)
		validate_branch_access(BRANCH)

		with self.assertRaises(frappe.PermissionError):
			validate_branch_access("_RPOS Somewhere Else")

	def test_the_administrator_is_never_restricted(self):
		validate_branch_access("_RPOS Somewhere Else")


class TheCashierReadsTheirTerminal(RPOSTestCase):
	"""`docs/17` break 5 — ERPNext 16 asks `has_permission("POS Profile",
	"read")` itself while a sale is invoiced, and a cashier had no such right.
	Read is granted to the till roles; a branch User Permission still keeps
	another branch's terminal out of reach."""

	OTHER = "_RPOS Other Branch"

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		from restaurant_pos.setup.install import grant_erpnext_permissions

		cls.cashier = _cashier()
		grant_erpnext_permissions()
		if not frappe.db.exists("Branch", cls.OTHER):
			like = frappe.db.get_value(
				"Branch", BRANCH, ["company", "default_warehouse", "default_cost_center"], as_dict=True
			)
			frappe.get_doc({"doctype": "Branch", "branch": cls.OTHER, **like}).insert(ignore_permissions=True)
		frappe.db.commit()

	def tearDown(self):
		frappe.set_user("Administrator")
		for name in frappe.get_all(
			"User Permission", filters={"user": CASHIER, "allow": "Branch"}, pluck="name"
		):
			frappe.delete_doc("User Permission", name, force=True, ignore_permissions=True)
		frappe.db.commit()
		super().tearDown()

	def _terminal(self) -> str:
		from restaurant_pos.setup.test_fixtures import PROFILE

		self.assertEqual(frappe.db.get_value("POS Profile", PROFILE, "rpos_branch"), BRANCH)
		return PROFILE

	def test_a_cashier_may_read_the_terminal_they_sit_at(self):
		profile = self._terminal()
		self.assertTrue(frappe.has_permission("POS Profile", "read", doc=profile, user=self.cashier))
		self.assertFalse(frappe.has_permission("POS Profile", "write", doc=profile, user=self.cashier))

	def test_a_cashier_held_to_another_branch_cannot_read_this_terminal(self):
		profile = self._terminal()
		frappe.get_doc(
			{"doctype": "User Permission", "user": CASHIER, "allow": "Branch", "for_value": self.OTHER}
		).insert(ignore_permissions=True)
		frappe.clear_cache(user=CASHIER)

		self.assertFalse(frappe.has_permission("POS Profile", "read", doc=profile, user=self.cashier))


class TheOwnerEditsTheBranch(RPOSTestCase):
	"""`D-470` — the branch form holds our settings, and ERPNext opened it to HR alone."""

	def test_the_owner_reads_and_writes_it_and_nobody_below_does(self):
		rights = {
			line.role: (line.read, line.write, line.create, line.delete)
			for line in frappe.get_meta("Branch").permissions
			if line.permlevel == 0
		}

		self.assertEqual(rights["Restaurant Admin"], (1, 1, 0, 0))
		self.assertEqual(rights["Restaurant Manager"], (0, 0, 0, 0))
