# Copyright (c) 2026, RPOS and contributors
# For license information, please see license.txt

"""Delivery-app order types.

Refs: 02_Business_Requirements.md §3, BR-002, BR-004, FR-1.1
"""

import frappe
from frappe.utils import flt

from restaurant_pos.setup import platform_accounts
from restaurant_pos.setup.defaults import DELIVERY_APPS, create_default_data
from restaurant_pos.tests.test_payment import CASH, PaymentTestBase
from restaurant_pos.utils import order as orders
from restaurant_pos.utils import payment as payment_service
from restaurant_pos.utils import permissions as perms
from restaurant_pos.utils import posting, returns
from restaurant_pos.utils.sale_doc import SALE


class TestAppOrderTypes(PaymentTestBase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		create_default_data()
		cls.hunger = frappe.db.get_value("Restaurant Order Type", {"title": "HungerStation"}, "name")
		cls.customer = frappe.db.get_value("POS Profile", cls.profile, "customer")
		cls.company = frappe.db.get_value("POS Profile", cls.profile, "company")

		# What a migrate does on a real site: each platform's method gets the
		# account that holds what the platform owes (`D-319`).
		platform_accounts.setup(cls.company)

		frappe.db.commit()

	def tearDown(self):
		"""Leave the shipped state as found.

		Several tests here activate HungerStation, and one asserts that it ships
		inactive. Without this the suite would pass or fail on alphabetical
		ordering.
		"""
		super().tearDown()
		# Throw the test's own work away first (`D-398`): the commit below is for
		# the restore, and without this it also saved every bill the test made.
		frappe.db.rollback()
		for app in DELIVERY_APPS:
			name = frappe.db.get_value("Restaurant Order Type", {"title": app["title"]}, "name")
			if name:
				frappe.db.set_value("Restaurant Order Type", name, {"is_active": 0, "pre_set_customer": None})
		frappe.clear_cache(doctype="Restaurant Order Type")
		frappe.db.commit()

	def test_every_app_from_the_spec_is_shipped(self):
		"""02 §3 lists HungerStation, Jahez and Talabat."""
		for app in DELIVERY_APPS:
			self.assertTrue(
				frappe.db.exists("Restaurant Order Type", {"title": app["title"]}),
				f"{app['title']} is missing",
			)
			self.assertTrue(
				frappe.db.exists("Mode of Payment", app["title"]),
				f"{app['title']} has no payment method",
			)

	def test_they_ship_inactive_pending_the_aggregator_customer(self):
		"""D-028 — the restaurant links its own receivable before going live."""
		for app in DELIVERY_APPS:
			config = frappe.get_doc("Restaurant Order Type", {"title": app["title"]})
			self.assertEqual(config.is_active, 0)
			self.assertEqual(config.customer_mode, "pre_set")
			self.assertIsNone(config.pre_set_customer)

	def test_activating_without_a_customer_is_refused(self):
		config = frappe.get_doc("Restaurant Order Type", self.hunger)
		config.is_active = 1

		with self.assertRaises(frappe.ValidationError):
			config.save(ignore_permissions=True)

	def test_the_payment_method_is_forced(self):
		"""BR-002 — a cashier cannot take cash for an app order."""
		config = frappe.get_doc("Restaurant Order Type", self.hunger)
		self.assertEqual(len(config.allowed_payment_methods), 1)
		self.assertEqual(config.allowed_payment_methods[0].payment_method, "HungerStation")
		self.assertEqual(config.allowed_payment_methods[0].is_forced, 1)

	def test_the_app_order_number_is_required(self):
		"""BR-004 / FR-1.2."""
		config = frappe.get_doc("Restaurant Order Type", self.hunger)
		self.assertEqual(len(config.additional_fields), 1)
		self.assertEqual(config.additional_fields[0].is_required, 1)
		self.assertEqual(config.additional_fields[0].field_label_ar, "رقم الطلب في التطبيق")

	# ------------------------------------------------------------ behaviour

	def _activate(self):
		config = frappe.get_doc("Restaurant Order Type", self.hunger)
		config.pre_set_customer = self.customer
		config.is_active = 1
		config.save(ignore_permissions=True)
		frappe.clear_cache(doctype="Restaurant Order Type")

	def _activated_app_order(self):
		"""Activate HungerStation the way a restaurant would, then open an order."""
		customer = self.customer
		config = frappe.get_doc("Restaurant Order Type", self.hunger)
		config.pre_set_customer = customer
		config.is_active = 1
		config.save(ignore_permissions=True)
		frappe.clear_cache(doctype="Restaurant Order Type")

		order = orders.create_order(
			order_type=self.hunger,
			pos_profile=self.profile,
			order_type_data={"App Order No": "HS-29541"},
		)
		orders.add_item(order, item="RPOS-TEST-BURGER", qty=1)
		order.reload()
		return order, customer

	def test_the_app_dictates_the_customer(self):
		"""BR-002 — whatever the client sends for customer is ignored."""
		order, customer = self._activated_app_order()
		self.assertEqual(order.customer, customer)

	def test_the_app_order_number_must_be_supplied(self):
		self._activate()

		with self.assertRaises(frappe.ValidationError):
			orders.create_order(order_type=self.hunger, pos_profile=self.profile)

	def test_cash_is_refused_for_an_app_order(self):
		"""BR-002 — money the platform also pays out must not enter the till."""
		order, _customer = self._activated_app_order()

		with self.assertRaises(frappe.ValidationError):
			payment_service.process_payment(
				order, payments=[{"method": CASH, "amount": flt(order.total_amount)}]
			)

	def test_the_platform_owes_the_money_it_already_took(self):
		"""D-029 — an app order is credit: nothing enters the till.

		The customer paid HungerStation, not the restaurant. The bill is paid —
		with the platform's method — and what the platform owes sits on that
		method's account until its transfer lands (`D-319`).
		"""
		order, customer = self._activated_app_order()
		total = flt(order.total_amount)

		result = payment_service.process_payment(
			order, payments=[{"method": "HungerStation", "amount": total}]
		)

		self.assertEqual(result["settlement"], "credit")
		self.assertEqual(order.status, "closed")

		invoice = frappe.get_doc(SALE, result["sales_invoice"])
		self.assertEqual(invoice.docstatus, 1)
		self.assertEqual(invoice.customer, customer)
		(paid,) = invoice.payments
		self.assertEqual(paid.mode_of_payment, "HungerStation")
		self.assertAlmostEqual(flt(paid.amount), total, places=2)
		self.assertAlmostEqual(flt(invoice.outstanding_amount), 0, places=2)

	def test_and_the_day_s_posting_puts_it_on_the_platform_s_account(self):
		"""The accountant reads what HungerStation owes off one account, and clears it there."""
		# This class commits after every test, so platform sales of earlier runs
		# may still wait to be posted; posted first, so the batch below is this one's.
		posting.post_branch(frappe.db.get_value("POS Profile", self.profile, "rpos_branch"))
		order, customer = self._activated_app_order()
		total = flt(order.total_amount)
		payment_service.process_payment(order, payments=[{"method": "HungerStation", "amount": total}])
		account = frappe.db.get_value(
			"Mode of Payment Account", {"parent": "HungerStation", "company": self.company}, "default_account"
		)
		# A receivable since ERPNext 16 (`docs/17` break 9b), billed to the platform.
		root, kind = frappe.db.get_value("Account", account, ["root_type", "account_type"])
		self.assertEqual((root, kind), ("Asset", "Receivable"))

		batch = frappe.get_doc(posting.BATCH, posting.post_branch(order.branch)[-1])

		self.assertEqual(batch.status, "Posted", batch.error)
		# Its own invoice, to the platform, with nothing paid: the receivable names
		# who owes it, and the transfer is a Payment Entry against it.
		(billed,) = frappe.get_all(
			"Sales Invoice",
			filters={"rpos_posting_batch": batch.name, "customer": customer, "docstatus": 1},
			fields=["name", "is_pos", "debit_to", "outstanding_amount"],
		)
		self.assertNotEqual(billed.name, batch.sales_invoice)
		self.assertEqual((billed.is_pos, billed.debit_to), (0, account))
		self.assertAlmostEqual(flt(billed.outstanding_amount), total, places=2)
		owed = frappe.get_all(
			"GL Entry",
			filters={"voucher_no": billed.name, "account": account, "is_cancelled": 0},
			fields=["party", "debit", "credit"],
		)
		self.assertEqual({row.party for row in owed}, {customer})
		self.assertAlmostEqual(sum(flt(row.debit) - flt(row.credit) for row in owed), total, places=2)

	def test_the_platform_s_transfer_clears_what_it_owed_and_the_guest_s_bill_stands(self):
		"""`docs/17` §3.4 (2) — sold, posted, then paid by bank transfer less the
		platform's commission: nothing is owed after, the entries the posting made are
		never printed and are not new tax invoices, and the guest's bill is as it was."""
		from erpnext.accounts.doctype.payment_entry.payment_entry import get_payment_entry
		from frappe.utils import nowdate

		posting.post_branch(frappe.db.get_value("POS Profile", self.profile, "rpos_branch"))
		order, customer = self._activated_app_order()
		total = flt(order.total_amount)
		payment_service.process_payment(order, payments=[{"method": "HungerStation", "amount": total}])
		order.reload()
		fields = ("customer", "customer_name", "tax_id", "grand_total", "total_taxes_and_charges")
		guest = frappe.db.get_value(SALE, order.sales_invoice, fields, as_dict=True)
		account = frappe.db.get_value(
			"Mode of Payment Account", {"parent": "HungerStation", "company": self.company}, "default_account"
		)

		batch = frappe.get_doc(posting.BATCH, posting.post_branch(order.branch)[-1])
		self.assertEqual(batch.status, "Posted", batch.error)
		(billed,) = frappe.get_all(
			"Sales Invoice",
			filters={"rpos_posting_batch": batch.name, "customer": customer, "docstatus": 1},
			pluck="name",
		)

		commission = flt(total * 0.2, 2)
		transfer = get_payment_entry("Sales Invoice", billed)
		transfer.paid_to = _a_bank_account(self.company)
		transfer.reference_no, transfer.reference_date = "HS-TRANSFER", nowdate()
		transfer.paid_amount = transfer.received_amount = flt(total - commission, 2)
		transfer.append(
			"deductions",
			{
				"account": _an_expense_account(self.company),
				"cost_center": frappe.db.get_value("Company", self.company, "cost_center"),
				"amount": commission,
			},
		)
		transfer.insert(ignore_permissions=True)
		transfer.submit()

		self.assertAlmostEqual(flt(frappe.db.get_value("Sales Invoice", billed, "outstanding_amount")), 0, 2)
		owed = frappe.get_all(
			"GL Entry",
			filters={"voucher_no": ("in", [billed, transfer.name]), "account": account, "is_cancelled": 0},
			fields=["debit", "credit"],
		)
		self.assertAlmostEqual(sum(flt(row.debit) - flt(row.credit) for row in owed), 0, places=2)

		made = [name for name in (batch.sales_invoice, billed) if name]
		for name in made:
			self.assertEqual(frappe.db.get_value("Sales Invoice", name, "is_consolidated"), 1, name)
		self.assertEqual(frappe.db.count("POS Print Job", {"reference_name": ("in", made)}), 0)
		self.assertEqual(frappe.db.get_value(SALE, order.sales_invoice, fields, as_dict=True), guest)

	def test_a_bill_is_owed_by_one_account_only(self):
		"""Asked of the settlement rule itself: an order type lets one platform in,
		and would refuse the second before this rule was reached."""
		from restaurant_pos.utils.payment import _settlement_of

		other = frappe.db.get_value(
			"Mode of Payment", {"rpos_is_credit": 1, "name": ("!=", "HungerStation")}, "name"
		)
		if not other:
			self.skipTest("one credit method on this site")

		with self.assertRaises(frappe.ValidationError) as refused:
			_settlement_of([{"method": "HungerStation", "amount": 10}, {"method": other, "amount": 10}])
		self.assertIn("one account only", str(refused.exception))
		self.assertEqual(_settlement_of([{"method": "HungerStation", "amount": 20}]), "credit")

	def test_a_platform_the_restaurant_added_says_it_needs_an_account(self):
		order, _customer = self._activated_app_order()
		frappe.db.delete("Mode of Payment Account", {"parent": "HungerStation"})

		try:
			with self.assertRaises(frappe.ValidationError) as refused:
				payment_service.process_payment(
					order, payments=[{"method": "HungerStation", "amount": flt(order.total_amount)}]
				)
		finally:
			# This class's tearDown commits: the account must be back before it does.
			frappe.db.rollback()

		self.assertIn("HungerStation", str(refused.exception))

	def _paid_app_order(self):
		order, _customer = self._activated_app_order()
		payment_service.process_payment(
			order, payments=[{"method": "HungerStation", "amount": flt(order.total_amount)}]
		)
		order.reload()
		return order

	def test_refunding_it_out_of_the_drawer_takes_a_manager(self):
		"""`D-325`, `D-326` — the owner's first trial refunded a HungerStation bill in cash.

		The drawer paid out what it had never taken. It may — a guest at the
		counter with a wrong order — but not on the cashier's word alone.
		"""
		order = self._paid_app_order()
		told = returns.returnable(order)
		line = told["items"][0]
		items = [{"row": line["row"], "qty": line["returnable"]}]

		self.assertIn(CASH, told["manager_methods"])
		self.assertNotIn("HungerStation", told["manager_methods"])
		with self.assertRaises(frappe.PermissionError):
			returns.create_return(order, items=items, reason_code="goods_returned", refund_method=CASH)

		token = perms.issue_override_token("can_create_return", frappe.session.user)
		made = returns.create_return(
			order, items=items, reason_code="goods_returned", refund_method=CASH, override_token=token
		)

		(back,) = frappe.get_doc(SALE, made["credit_note"]).payments
		self.assertEqual(back.mode_of_payment, CASH)

	def test_a_cash_bill_cannot_be_pushed_onto_a_platform(self):
		order = self._payable_order(qty=1)
		self._pay(order)
		order.reload()
		told = returns.returnable(order)
		line = told["items"][0]
		self.assertEqual(told["manager_methods"], [])
		# `D-330` — and it is not offered: the terminal lists the platform for its
		# own orders, which put it on the refund sheet of every cash bill.
		frappe.get_doc("POS Profile", self.profile).append(
			"payments", {"mode_of_payment": "HungerStation"}
		).insert(ignore_permissions=True)
		self.assertNotIn("HungerStation", returns.returnable(order)["methods"])

		with self.assertRaises(frappe.ValidationError):
			returns.create_return(
				order,
				items=[{"row": line["row"], "qty": line["returnable"]}],
				reason_code="goods_returned",
				refund_method="HungerStation",
			)

	def test_it_goes_back_onto_the_platform_even_when_the_terminal_does_not_list_it(self):
		order = self._paid_app_order()
		frappe.db.delete("POS Payment Method", {"parent": self.profile, "mode_of_payment": "HungerStation"})
		told = returns.returnable(order)
		self.assertIn("HungerStation", told["methods"])
		line = told["items"][0]

		made = returns.create_return(
			order, items=[{"row": line["row"], "qty": line["returnable"]}], reason_code="goods_returned"
		)

		(back,) = frappe.get_doc(SALE, made["credit_note"]).payments
		self.assertEqual(back.mode_of_payment, "HungerStation")

	def test_an_account_type_with_no_methods_named_is_paid_by_the_platforms_not_the_drawer(self):
		"""`D-333` — the owner's own type, «تطبيقات»: one for every app, with no methods on it.

		It fell through to the terminal's methods, and a till that lists only
		cash offered cash for an order the platform had already collected.
		"""
		order, _customer = self._activated_app_order()
		frappe.db.delete("OT Payment Method", {"parent": self.hunger})

		offered = [row["payment_method"] for row in payment_service.allowed_methods(order)]

		self.assertIn("HungerStation", offered)
		self.assertIn("Jahez", offered)
		self.assertNotIn(CASH, offered)
		with self.assertRaises(frappe.ValidationError):
			payment_service.process_payment(
				order, payments=[{"method": CASH, "amount": flt(order.total_amount)}]
			)
		frappe.db.rollback()

	def test_a_credit_method_is_not_a_bank_transfer(self):
		"""The original mistake: shipping these as Bank, which put them in the drawer's count.

		They are General and marked credit, so no drawer expects them — and each
		ships with the account that holds what its platform owes (`D-319`).
		"""
		for app in DELIVERY_APPS:
			method = frappe.get_doc("Mode of Payment", app["title"])
			self.assertEqual(method.rpos_is_credit, 1)
			self.assertEqual(method.type, "General")

	def test_till_and_credit_cannot_be_mixed(self):
		order, _customer = self._activated_app_order()
		half = flt(order.total_amount) / 2

		with self.assertRaises(frappe.ValidationError):
			payment_service.process_payment(
				order,
				payments=[
					{"method": "HungerStation", "amount": half},
					{"method": CASH, "amount": half},
				],
			)

	def test_no_corporate_type_ships(self):
		"""`D-320` — a sale billed to a company is a Sales Invoice in ERPNext, not a till sale."""
		from restaurant_pos.setup.defaults import APP_ORDER_TYPES, ORDER_TYPES

		self.assertNotIn("Corporate", [values["title"] for values in ORDER_TYPES + APP_ORDER_TYPES])


def _a_bank_account(company: str) -> str:
	"""Where the transfer lands. The test site has no bank of its own beside the
	gift cards' clearing account, so the company's cash stands in for it."""
	return frappe.db.get_value("Company", company, "default_bank_account") or frappe.db.get_value(
		"Company", company, "default_cash_account"
	)


def _an_expense_account(company: str) -> str:
	return (
		frappe.db.get_value("Company", company, "default_expense_account")
		or frappe.get_all(
			"Account", filters={"company": company, "root_type": "Expense", "is_group": 0}, pluck="name"
		)[0]
	)
