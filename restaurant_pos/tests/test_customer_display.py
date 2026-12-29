# Copyright (c) 2026, RPOS and contributors
# For license information, please see license.txt

"""The guest's screen on a device of its own (`D-491`)."""

from unittest.mock import patch

import frappe

from restaurant_pos.api import customer as customer_api
from restaurant_pos.api import customer_display as api
from restaurant_pos.api import session
from restaurant_pos.setup.test_fixtures import DEVICE_TOKEN
from restaurant_pos.tests.test_order import OrderTestBase

BILL = {"mode": "order", "bill": "b1", "total": 25}


class TestCustomerDisplay(OrderTestBase):
	def setUp(self):
		super().setUp()
		# The terminal is cached past a test's rollback, so none inherits a screen.
		self.addCleanup(api.unpair, self.profile, DEVICE_TOKEN)
		api.unpair(self.profile, DEVICE_TOKEN)
		self.pushed = []

		def push(event, message=None, **where):
			if event.startswith("rpos_display"):
				self.pushed.append((event, message, where))

		mocked = patch.object(frappe, "publish_realtime", side_effect=push)
		mocked.start()
		self.addCleanup(mocked.stop)

	def _pair(self) -> str:
		code = api.issue_code(self.profile, DEVICE_TOKEN)["code"]
		frappe.set_user("Guest")
		try:
			return session.pair_device(code, device_name="Counter tablet")["display_token"]
		finally:
			frappe.set_user("Administrator")

	def _as_guest(self, method, *args):
		frappe.set_user("Guest")
		try:
			return method(*args)
		finally:
			frappe.set_user("Administrator")

	def test_the_bill_reaches_a_screen_with_nobody_signed_in(self):
		token = self._pair()

		self.assertTrue(api.show(self.profile, DEVICE_TOKEN, BILL)["paired"])

		answer = self._as_guest(api.current, token)
		self.assertEqual(answer["state"], BILL)
		event, message, where = self.pushed[-1]
		self.assertEqual((event, message), ("rpos_display_bill", {"state": BILL}))
		self.assertTrue(where["room"].endswith(answer["line"]["channel"]))

	def test_the_till_stays_paired_and_knows_it_has_a_screen(self):
		"""A screen's code must not take the terminal from the till that issued it."""
		self.assertFalse(session.load_pos_session(self.profile, DEVICE_TOKEN)["customer_display"]["paired"])
		self._pair()

		self.assertTrue(session.load_pos_session(self.profile, DEVICE_TOKEN)["customer_display"]["paired"])
		self.assertEqual(api.status(self.profile, DEVICE_TOKEN)["name"], "Counter tablet")

	def test_a_code_works_once(self):
		code = api.issue_code(self.profile, DEVICE_TOKEN)["code"]
		session.pair_device(code)
		with self.assertRaises(frappe.AuthenticationError):
			session.pair_device(code)

	def test_a_new_screen_replaces_the_old_and_unpairing_ends_it(self):
		old = self._pair()
		new = self._pair()
		with self.assertRaises(frappe.AuthenticationError):
			api.current(old)

		api.unpair(self.profile, DEVICE_TOKEN)
		self.assertEqual(self.pushed[-1][1], {"state": None})
		with self.assertRaises(frappe.AuthenticationError):
			api.current(new)
		self.assertFalse(api.show(self.profile, DEVICE_TOKEN, BILL)["paired"])

	def test_only_this_tills_machine_puts_a_bill_on_it(self):
		self._pair()
		for call in (api.issue_code, api.status, api.unpair, api.take_phone):
			with self.subTest(call.__name__), self.assertRaises(frappe.AuthenticationError):
				call(self.profile, "another machine")
		with self.assertRaises(frappe.AuthenticationError):
			api.show(self.profile, "another machine", BILL)

	def test_a_number_is_handed_over_once_and_never_pushed(self):
		token = self._pair()

		self._as_guest(api.leave_phone, token, "0551234567", "b1")

		event, message, _where = self.pushed[-1]
		self.assertEqual((event, message), ("rpos_display_phone", {}))
		self.assertEqual(
			api.take_phone(self.profile, DEVICE_TOKEN)["left"], {"phone": "0551234567", "bill": "b1"}
		)
		self.assertIsNone(api.take_phone(self.profile, DEVICE_TOKEN)["left"])

	def test_half_a_number_is_refused(self):
		token = self._pair()
		for phone in ("", "05512345", "0112345678", "abc"):
			with self.subTest(phone), self.assertRaises(frappe.ValidationError):
				self._as_guest(api.leave_phone, token, phone, "b1")


class TestJoining(OrderTestBase):
	def test_a_new_number_is_made_once_and_found_after_however_it_is_typed(self):
		first = customer_api.join("0559876501")["customer"]

		self.assertEqual(frappe.db.get_value("Customer", first, "mobile_no"), "0559876501")
		self.assertEqual(customer_api.join("+966559876501")["customer"], first)

	def test_a_known_customer_keeps_their_name(self):
		known = customer_api.create(phone="0559876502", customer_name="سعد")["name"]

		self.assertEqual(customer_api.join("0559876502")["customer"], known)
