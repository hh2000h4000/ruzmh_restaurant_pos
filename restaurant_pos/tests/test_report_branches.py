# Copyright (c) 2026, RPOS and contributors
# For license information, please see license.txt

"""A manager kept to one branch reads that branch's reports and no other's (`D-492`).

**Every report the app ships, found and not listed**, so one added later without
the rule fails here rather than at a customer's.

Refs: FR-11.2, FR-12.4, D-492
"""

import frappe
from frappe.utils import add_days, today

from restaurant_pos.restaurant_pos.report.daily_sales import daily_sales
from restaurant_pos.tests.test_payment import PaymentTestBase
from restaurant_pos.utils import low_stock, reporting

MANAGER = "rpos_report_branch@example.com"
HERS = "_RPOS Quiet Branch"

ASKED = {
	"from_date": today(),
	"to_date": today(),
	"on": today(),
	"slot_minutes": 60,
	"view": "invoice",
	"show": "all",
}


def _rows(name: str, **filters) -> list:
	script = frappe.scrub(name)
	report = frappe.get_module(f"restaurant_pos.restaurant_pos.report.{script}.{script}")
	return report.execute({**ASKED, **filters})[1]


class TestAManagerOfOneBranch(PaymentTestBase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		if not frappe.db.exists("Branch", HERS):
			needs = frappe.db.get_value(
				"Branch", "Riyadh", ["default_warehouse", "default_cost_center"], as_dict=True
			)
			frappe.get_doc({"doctype": "Branch", "branch": HERS, **needs}).insert(ignore_permissions=True)
		if not frappe.db.exists("User", MANAGER):
			frappe.get_doc(
				{
					"doctype": "User",
					"email": MANAGER,
					"first_name": "RPOS Branch Manager",
					"send_welcome_email": 0,
					"roles": [{"role": "Restaurant Manager"}],
				}
			).insert(ignore_permissions=True)
		cls.reports = frappe.get_all(
			"Report", filters={"module": "Restaurant POS", "is_standard": "Yes"}, pluck="name"
		)

	def setUp(self):
		super().setUp()
		order = self._payable_order(qty=2)
		self._pay(order)
		self.branch = order.branch

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.delete("User Permission", {"user": MANAGER})
		frappe.clear_cache(user=MANAGER)
		super().tearDown()

	def _kept_to(self, branch: str) -> None:
		frappe.get_doc(
			{"doctype": "User Permission", "user": MANAGER, "allow": "Branch", "for_value": branch}
		).insert(ignore_permissions=True)
		frappe.set_user(MANAGER)

	def test_left_blank_the_branch_is_hers(self):
		"""What an administrator reads by choosing her branch, or a refusal: never the rest."""
		expected = {name: _rows(name, branch=HERS) for name in self.reports}
		self.assertTrue(_rows("Daily Sales"), "nothing was sold, so this proves nothing")

		self._kept_to(HERS)
		refused = []
		for name in self.reports:
			with self.subTest(report=name):
				try:
					self.assertEqual(_rows(name), expected[name])
				except frappe.PermissionError:
					refused.append(name)
		self.assertEqual(sorted(refused), ["Loyalty Points Balance", "VAT Return"])

	def test_another_branch_is_refused_and_not_shown_empty(self):
		warehouse = next(iter(low_stock.places([self.branch])))
		self._kept_to(HERS)
		for name in self.reports:
			with self.subTest(report=name), self.assertRaises(frappe.PermissionError):
				_rows(name, branch=self.branch, warehouse=warehouse, opening_count="any")

	def test_her_own_branch_reads_as_it_did(self):
		expected = _rows("Daily Sales", branch=self.branch)
		self._kept_to(self.branch)
		self.assertEqual(_rows("Daily Sales"), expected)
		self.assertEqual(_rows("Daily Sales", branch=self.branch), expected)

	def test_a_day_another_branch_left_open_is_not_named_to_her(self):
		"""Its rows were kept from her and the note above them was not."""
		left_open = add_days(today(), -5)
		day = frappe.db.get_value("Restaurant Shift", {"branch": self.branch, "status": "open"}, "name")
		frappe.db.set_value("Restaurant Shift", day, "opened_at", f"{left_open} 16:00:00")
		asked = {**ASKED, "from_date": add_days(today(), -10)}
		self.assertTrue(daily_sales.execute(asked)[2], "nothing is named, so this proves nothing")

		self._kept_to(HERS)
		self.assertIsNone(daily_sales.execute(asked)[2])

	def test_nobody_restricted_reads_everything(self):
		frappe.set_user(MANAGER)
		self.assertIsNone(reporting.branches(frappe._dict()))
