# Copyright (c) 2026, RPOS and contributors
# For license information, please see license.txt

"""The invoices ZATCA does not have, and the discount it refused them for (`D-442`).

`ksa_compliance` is not installed on the test site, so its records are stood in
for here. Against the real one, on ZATCA's Sandbox: `scripts/zatca/sales.py`.
"""

import json
from contextlib import nullcontext
from types import SimpleNamespace
from unittest import SkipTest
from unittest.mock import MagicMock, patch

import frappe
from frappe.utils import flt

from restaurant_pos.api import zatca as api
from restaurant_pos.tests.integration import RPOSTestCase
from restaurant_pos.tests.test_order import _make_cashier
from restaurant_pos.utils import bell, zatca_watch

REFUSAL = json.dumps(
	{"validationResults": {"errorMessages": [{"code": "BR-CO-11", "message": "Sum of allowances"}]}}
)


class TheReason(RPOSTestCase):
	def test_it_is_the_codes_and_words_zatca_sent(self):
		self.assertEqual(zatca_watch.read_reason(REFUSAL), "BR-CO-11: Sum of allowances")

	def test_an_answer_in_another_shape_is_shown_as_it_came(self):
		for message in ("Unauthorized", "[]", '{"validationResults": null}'):
			self.assertEqual(zatca_watch.read_reason(message), message)
		self.assertEqual(zatca_watch.read_reason(None), "")


class ARefusalRings(RPOSTestCase):
	def _answer(self, status: str, refused_already: bool = False):
		record = SimpleNamespace(name="A-1", sales_invoice="INV-1", integration_status=status)
		with (
			patch.object(frappe.db, "exists", return_value=refused_already) as asked,
			patch.object(zatca_watch, "reason", return_value="BR-CO-11"),
			patch.object(bell, "ring_office") as rung,
		):
			zatca_watch.on_answer(record)
		self.asked = asked
		return rung

	def test_a_refusal_rings_with_its_reason_and_opens_the_list(self):
		rung = self._answer("Rejected")

		rung.assert_called_once()
		self.assertEqual(rung.call_args.args[3], "BR-CO-11")
		self.assertIn("Invoices%20ZATCA%20Refused", rung.call_args.kwargs["link"])

	def test_an_accepted_invoice_does_not(self):
		self._answer("Accepted").assert_not_called()

	def test_the_second_refusal_of_the_day_does_not(self):
		self._answer("Rejected", refused_already=True).assert_not_called()
		# One sent again and accepted is no longer the latest, and silences nothing.
		self.assertEqual(self.asked.call_args.args[1]["is_latest"], 1)


class SendingAgain(RPOSTestCase):
	def tearDown(self):
		frappe.set_user("Administrator")
		super().tearDown()

	def _send(self, status: str, answer: str = "Accepted"):
		record, fresh = MagicMock(integration_status=status), MagicMock(integration_status=answer)
		record.create_for_invoice.return_value = fresh
		for doc in (record, fresh):
			doc.submit_to_zatca.return_value.is_err.return_value = False
		with (
			patch.object(frappe.db, "get_value", return_value="A-1"),
			patch.object(frappe.db, "commit"),
			patch.object(frappe, "get_doc", return_value=record),
			patch.object(zatca_watch, "server_rights", nullcontext),
			patch.object(zatca_watch, "reason", return_value="BR-CO-11"),
		):
			return record, fresh, zatca_watch.send_again("INV-1")

	def test_a_refused_invoice_is_signed_afresh(self):
		record, fresh, result = self._send("Rejected")

		fresh.insert.assert_called_once()
		fresh.submit_to_zatca.assert_called_once()
		record.submit_to_zatca.assert_not_called()
		self.assertTrue(result["accepted"])

	def test_a_waiting_one_is_sent_as_it_was_signed(self):
		record, fresh, _result = self._send("Resend")

		record.submit_to_zatca.assert_called_once()
		fresh.insert.assert_not_called()

	def test_an_accepted_one_is_not_sent_twice(self):
		record, fresh, result = self._send("Accepted")

		record.submit_to_zatca.assert_not_called()
		fresh.submit_to_zatca.assert_not_called()
		self.assertTrue(result["accepted"])

	def test_refused_again_says_why(self):
		_record, _fresh, result = self._send("Rejected", answer="Rejected")

		self.assertEqual((result["accepted"], result["reason"]), (False, "BR-CO-11"))

	def test_a_cashier_neither_sends_nor_counts(self):
		frappe.set_user(_make_cashier())

		self.assertRaises(frappe.PermissionError, api.send_again, "INV-1")
		self.assertRaises(frappe.PermissionError, api.refused)


class TheFiguresZatcaChecks(RPOSTestCase):
	"""Against `ksa_compliance`'s own class: an upgrade that moves it fails here."""

	def _module(self):
		try:
			from restaurant_pos.overrides import zatca_fields
		except ModuleNotFoundError as error:
			raise SkipTest("ksa_compliance is not on this bench") from error
		return zatca_fields

	def _total(self, record):
		zatca_fields = self._module()
		bill = object.__new__(zatca_fields.Einvoice)
		bill.additional_fields_doc = record(zatca_fields)
		# The bill ZATCA refused: 96.00 less 7%, whose lines gave 2.92 and 2.93.
		bill.sales_invoice_doc = frappe._dict(
			doctype="POS Invoice",
			discount_amount=6.72,
			apply_discount_on="Grand Total",
			additional_discount_percentage=7,
			taxes=[frappe._dict(tax_amount=11.65)],
		)
		bill.result = {
			"invoice": {"line_extension_amount": 83.48, "allowance_charge": [frappe._dict(amount=5.8500001)]}
		}
		bill.compute_invoice_discount_amount()
		return bill.result["invoice"]["allowance_total_amount"]

	def test_it_is_the_sum_of_the_allowances(self):
		self.assertEqual(self._total(lambda ours: ours.RPOSZatcaFields()), 5.85)

	def test_a_site_without_this_app_keeps_theirs(self):
		self.assertAlmostEqual(self._total(lambda ours: SimpleNamespace()), 5.8436, 4)

	def _line(self, record, discount=0):
		zatca_fields = self._module()
		bill = object.__new__(zatca_fields.Einvoice)
		bill.additional_fields_doc = record(zatca_fields)
		# 80.00 on a bill of 130.00: ERPNext leaves it 69.56, where 80 / 1.15 is 69.57.
		item = frappe._dict(
			idx=1, qty=4, rate=20, amount=80, net_amount=69.56, tax_rate=15, tax_amount=10.43, uom="Nos"
		)
		bill.sales_invoice_doc = SimpleNamespace(
			doctype="POS Invoice", discount_amount=discount, items=[item], taxes=[]
		)
		lines = []
		bill.append_to_item_lines(lines, 1, bill.sales_invoice_doc)
		return lines[0]

	def test_a_line_without_a_discount_is_written_as_invoiced(self):
		line = self._line(lambda ours: ours.RPOSZatcaFields())

		self.assertEqual((line.amount, flt(line.rounding_amount, 2)), (69.56, 79.99))

	def test_a_discounted_bill_s_line_keeps_its_price_before_the_discount(self):
		self.assertEqual(self._line(lambda ours: ours.RPOSZatcaFields(), discount=5).amount, 69.57)

	def test_another_site_s_line_is_untouched(self):
		self.assertEqual(self._line(lambda ours: SimpleNamespace()).amount, 69.57)
