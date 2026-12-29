# Copyright (c) 2026, RPOS and contributors
# For license information, please see license.txt

"""ERPNext's Delete Transactions clears the till too (`D-210`).

Every test submits the real `Transaction Deletion Record`, the way the Company
button does first, so what is proven is the hook — not a function called by
hand. Submitting only *queues* ERPNext's own half; `start_deletion_tasks` runs
it, and nothing here calls that, so the test site's invoices are left alone.

Refs: D-061, D-210, D-495
"""

from unittest.mock import patch

import frappe
from frappe.model.naming import NamingSeries

from restaurant_pos.tests.test_order import BRANCH, OrderTestBase, _ensure_shift
from restaurant_pos.tests.test_permissions import _make_user
from restaurant_pos.utils import idempotency, invoice_number, transaction_deletion
from restaurant_pos.utils.audit import log_audit

#: Setup a restaurant made before its first order. Never touched.
SETUP = (
	"Restaurant Order Type",
	"Restaurant Section",
	"Restaurant Table",
	"POS Permission Set",
	"POS Printer",
)

RESTAURANT_ADMIN = "rpos_deletion_restaurant_admin@example.com"


class TestDeleteTransactionsClearsTheTill(OrderTestBase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.company = frappe.db.get_value("Branch", BRANCH, "company")
		cls.section = frappe.db.get_value("Restaurant Section", {"branch": BRANCH}, "name")
		cls.restaurant_admin = _make_user(RESTAURANT_ADMIN, "Restaurant Admin")
		frappe.db.commit()

	def setUp(self):
		super().setUp()
		# The class rolls back once, at the end — so an earlier test's deletion is
		# still in effect here, and the terminal needs its day back to sell.
		frappe.db.set_value("Branch", BRANCH, "company", self.company)
		_ensure_shift(self.profile)

	def tearDown(self):
		frappe.set_user("Administrator")
		super().tearDown()

	def _delete_transactions(self) -> None:
		"""What Company → Delete Transactions does first (`company.py`)."""
		record = frappe.get_doc({"doctype": "Transaction Deletion Record", "company": self.company})
		record.submit()
		# ERPNext refuses a second record while one is queued for the company, and
		# nothing here runs ERPNext's half to finish it — so it does not stay.
		frappe.db.delete("Transaction Deletion Record", {"name": record.name})

	def _order_series(self) -> NamingSeries:
		"""The terminal's own order series — `RO-1002-01-` and a count (`D-310`)."""
		return NamingSeries(invoice_number.order_series_for(self.profile))

	def test_the_long_number_starts_again_when_no_order_is_left(self):
		"""The user's report on the first real try: `RO-2026-09-00067` after a
		deletion that had left no orders — ERPNext restarts only the counters of
		doctypes named by their own `autoname`, and ours name from a field."""
		self._order()
		series = self._order_series()
		self.assertGreater(series.get_current_value(), 0)

		self._delete_transactions()

		# Stated rather than assumed: the claim is about a site with nothing left.
		self.assertEqual(
			frappe.db.count("Restaurant Order", {"name": ("like", f"{series.get_prefix()}%")}), 0
		)
		self.assertEqual(series.get_current_value(), 0)
		# The deletion took the day with it; a new bill needs one.
		_ensure_shift(self.profile)
		self.assertTrue(self._order().name.endswith("-000001"))

	def test_a_number_still_standing_is_never_handed_out_again(self):
		"""An order the deletion did not reach — moved to another company's branch —
		keeps its number, and the terminal's next bill goes after it."""
		kept = self._order()
		frappe.db.set_value("Restaurant Order", kept.name, "branch", "_RPOS Another Branch")
		# The class rolls back once, at the end: left standing, this order breaks
		# the "nothing left" claim of every test after it.
		self.addCleanup(frappe.db.delete, "Restaurant Order", {"name": kept.name})

		self._delete_transactions()

		self.assertEqual(self._order_series().get_current_value(), int(kept.name.rsplit("-", 1)[1]))
		_ensure_shift(self.profile)
		self.assertNotEqual(self._order().name, kept.name)

	def test_the_till_goes_with_the_books_and_the_setup_stays(self):
		order = self._order()
		log_audit(
			"cancel_order",
			branch=BRANCH,
			pos_profile=self.profile,
			restaurant_order=order.name,
			reason="probe",
		)
		setup = {doctype: frappe.db.count(doctype) for doctype in SETUP}

		self._delete_transactions()

		for doctype in (
			"Restaurant Order",
			"Restaurant Shift",
			"POS Audit Log",
			"POS Order Activity",
			"POS Order Counter",
		):
			self.assertEqual(frappe.db.count(doctype, {"branch": BRANCH}), 0, doctype)
		self.assertEqual(frappe.db.count("Restaurant Order Item", {"parent": order.name}), 0)
		self.assertEqual({doctype: frappe.db.count(doctype) for doctype in SETUP}, setup)
		self.assertIsNone(frappe.db.get_value("POS Profile", self.profile, "restaurant_shift"))

	def test_a_gift_card_from_the_office_goes_with_the_books(self):
		"""`D-268` — no branch and no terminal: found through its journal entry.

		Left behind, it kept 200 of balance after ERPNext deleted the entry that
		owed it — the user was about to press the button with such a card on the
		site.
		"""
		from restaurant_pos.api import gift_card as api
		from restaurant_pos.tests.test_gift_card import _a_customer

		made = api.issue_from_the_office(count=1, amount=200, customer=_a_customer(), prefix="RPOSDEL")
		card = made["cards"][0]

		self._delete_transactions()

		self.assertFalse(frappe.db.exists("POS Gift Card", card))
		self.assertFalse(frappe.db.exists("POS Gift Card Entry", {"gift_card": card}))

	def test_a_coupon_stays_and_its_uses_in_the_trial_are_given_back(self):
		"""`D-268` — the code is setup, printed and in guests' pockets; its count is service."""
		promotion = frappe.get_doc(
			{
				"doctype": "Restaurant Promotion",
				"title": "RPOS deletion coupon offer",
				"title_ar": "عرض كوبون الحذف",
				"is_active": 1,
				"requires_coupon": 1,
				"promotion_type": "percentage",
				"discount_value": 10,
				"apply_to": "all",
				"item_scope": "all",
			}
		).insert(ignore_permissions=True)
		coupon = frappe.get_doc(
			{
				"doctype": "POS Coupon",
				"coupon_code": "RPOSDELCOUPON",
				"promotion": promotion.name,
				"max_uses": 1,
			}
		).insert(ignore_permissions=True)
		order = self._order()
		frappe.db.set_value("Restaurant Order", order.name, {"coupon": coupon.name, "coupon_spent": 1})
		# One use from this trial, and one counted somewhere this deletion does not reach.
		frappe.db.set_value("POS Coupon", coupon.name, "used", 2)

		self._delete_transactions()

		self.assertTrue(frappe.db.exists("POS Coupon", coupon.name))
		self.assertEqual(frappe.db.get_value("POS Coupon", coupon.name, "used"), 1)

	def test_the_floor_is_handed_back_but_a_table_out_of_service_stays_out(self):
		# Any two in the branch: one section of the test site holds a single table,
		# and a test that skips on the site it runs on proves nothing.
		sections = frappe.get_all("Restaurant Section", filters={"branch": BRANCH}, pluck="name")
		tables = frappe.get_all(
			"Restaurant Table", filters={"section": ("in", sections)}, pluck="name", limit=2
		)
		self.assertEqual(len(tables), 2, "the test branch needs two tables")
		held, out_of_service = tables
		order = self._order()
		frappe.db.set_value("Restaurant Table", held, {"status": "occupied", "current_order": order.name})
		frappe.db.set_value("Restaurant Table", out_of_service, {"status": "inactive", "current_order": None})

		self._delete_transactions()

		self.assertEqual(
			frappe.db.get_value("Restaurant Table", held, ["status", "current_order"]), ("available", None)
		)
		self.assertEqual(frappe.db.get_value("Restaurant Table", out_of_service, "status"), "inactive")

	def test_a_replay_record_goes_with_its_order_and_a_customer_s_stays(self):
		"""A customer is not on ERPNext's list, so the replay that made one stays
		with it — or a retried "create customer" would make a second."""
		order = self._order()
		mine, customer = frappe.generate_hash(length=20), frappe.generate_hash(length=20)
		idempotency.remember(
			mine, "order.add_item", {}, reference_doctype="Restaurant Order", reference_name=order.name
		)
		idempotency.remember(
			customer, "create_customer", {}, reference_doctype="Customer", reference_name="x"
		)

		self._delete_transactions()

		self.assertFalse(frappe.db.exists("POS Sync Entry", {"queue_id": mine}))
		self.assertTrue(frappe.db.exists("POS Sync Entry", {"queue_id": customer}))

	def test_another_company_s_till_is_left_alone(self):
		"""One site, two companies: deleting one must not empty the other's till."""
		order = self._order()
		frappe.db.set_value("Branch", BRANCH, "company", "_RPOS Another Company")

		self._delete_transactions()

		self.assertTrue(frappe.db.exists("Restaurant Order", order.name))

	def _listed(self):
		"""The record as the Company button makes it, up to its list of what to delete."""
		record = frappe.get_doc({"doctype": "Transaction Deletion Record", "company": self.company})
		record.insert()
		self.addCleanup(frappe.db.delete, "Transaction Deletion Record", {"name": record.name})
		record.generate_to_delete_list()
		return record.reload()

	def test_the_branches_and_the_zatca_link_are_not_deleted_with_the_bills(self):
		"""`D-495` — both carry a company, and ERPNext listed them beside the invoices."""
		record = self._listed()
		listed = {row.doctype_name for row in record.doctypes_to_delete}

		self.assertIn("POS Invoice", listed, "nothing is listed, so this proves nothing")
		self.assertFalse(listed & set(transaction_deletion.SETUP))
		# And nothing ERPNext keeps by itself was lost to our three.
		self.assertIn("Warehouse", {row.doctype_name for row in record.doctypes_to_be_ignored})

	def test_a_branch_put_back_on_the_list_is_refused(self):
		"""By hand, or by a draft made before `D-495`."""
		record = self._listed()
		record.doctypes_to_be_ignored = [
			row for row in record.doctypes_to_be_ignored if row.doctype_name != "Branch"
		]
		record.append("doctypes_to_delete", {"doctype_name": "Branch", "company_field": "company"})
		with self.assertRaises(frappe.ValidationError):
			record.save()

	def test_a_site_without_the_zatca_app_can_still_delete(self):
		with patch.object(transaction_deletion, "SETUP", ("Branch", "_RPOS No Such DocType")):
			self.assertTrue(self._listed().name)

	def test_only_a_system_manager_can_press_it(self):
		"""ERPNext's own rule, and the only thing between a Restaurant Admin and
		the till's whole history — so it is held here too."""
		order = self._order()
		frappe.set_user(self.restaurant_admin)

		with self.assertRaises(frappe.PermissionError):
			self._delete_transactions()

		frappe.set_user("Administrator")
		self.assertTrue(frappe.db.exists("Restaurant Order", order.name))
