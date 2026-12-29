# Copyright (c) 2026, RPOS and contributors
# For license information, please see license.txt

"""The financial report by email (`D-471`)."""

from unittest.mock import patch

import frappe

from restaurant_pos.setup.print_templates import SHIFT_REPORT
from restaurant_pos.tests.test_order import BRANCH
from restaurant_pos.tests.test_shift import ShiftTestBase
from restaurant_pos.utils import printing, report_email
from restaurant_pos.utils import shift as service

FIELDS = ("rpos_report_emails", report_email.DRAWER, report_email.DAY)


class TestTheReportByEmail(ShiftTestBase):
	def setUp(self):
		super().setUp()
		self.kept = frappe.db.get_value("Branch", BRANCH, FIELDS, as_dict=True)

	def tearDown(self):
		frappe.db.set_value("Branch", BRANCH, self.kept)
		super().tearDown()

	def _asks(self, drawer, day, emails="owner@example.com"):
		frappe.db.set_value("Branch", BRANCH, dict(zip(FIELDS, (emails, drawer, day), strict=True)))

	def _queued(self, action) -> list[tuple]:
		with patch.object(report_email.frappe, "enqueue") as enqueue:
			action()
		return [
			(call.kwargs["opening_entry"], call.kwargs["shift"])
			for call in enqueue.call_args_list
			if call.args and call.args[0].endswith("report_email.send")
		]

	def _close(self, *, whole_day: bool):
		opened = service.open_till(pos_profile=self.profile)
		entry, day = opened["entry"], opened["shift"]
		closing = (
			(lambda: service.close_day(shift_name=day))
			if whole_day
			else (lambda: service.close_till(opening_entry=entry))
		)
		return entry, day, self._queued(closing)

	def test_a_drawer_closed_is_told_only_where_asked(self):
		for drawer, emails, told in (
			(1, "owner@example.com", True),
			(0, "owner@example.com", False),
			(1, "", False),
		):
			with self.subTest(drawer=drawer, emails=emails):
				self._asks(drawer, 1, emails)
				entry, _day, queued = self._close(whole_day=False)
				self.assertEqual(queued, [(entry, None)] if told else [])
				self._clear()

	def test_a_day_that_shuts_a_drawer_is_one_mail(self):
		self._asks(1, 1)
		_entry, day, queued = self._close(whole_day=True)
		self.assertEqual(queued, [(None, day)])

	def test_a_drawer_the_day_shut_is_still_told_where_the_day_is_not(self):
		self._asks(1, 0)
		entry, _day, queued = self._close(whole_day=True)
		self.assertEqual(queued, [(entry, None)])

	def test_the_mail_says_the_figures_the_paper_does(self):
		self._asks(1, 1, "owner@example.com\npartner@example.com")
		entry = self._opened("multi")
		order = self._sold_by(frappe.session.user)
		self._refund_one(order)
		service.close_till(opening_entry=entry)

		paper = printing.shift_report_context(pos_profile=self.profile, opening_entry=entry)
		with patch.object(report_email.frappe, "sendmail") as sendmail:
			report_email.send(branch=BRANCH, opening_entry=entry)

		sent = sendmail.call_args.kwargs
		self.assertEqual(sent["recipients"], ["owner@example.com", "partner@example.com"])
		self.assertEqual(sent["args"]["report"], paper["report"])
		self.assertEqual(sent["args"]["company"].name, paper["company"].name)

		html = frappe.get_template("templates/emails/rpos_shift_report.html").render(sent["args"])
		self.assertIn(f"{paper['report']['sales']:,.2f}", html)
		self.assertIn(f"{paper['report']['returns']:,.2f}", html)
		self.assertIn(
			"ما انعدّ", html, "this branch does not count, and a drawer nobody counted did not match"
		)

	def test_a_counted_drawer_says_whether_it_matched(self):
		for over, said in ((0, "مطابق"), (5, "زايد"), (-5, "ناقص")):
			with self.subTest(over=over):
				frappe.db.set_value("Branch", BRANCH, "settlement_required", 1)
				entry = service.open_till(pos_profile=self.profile, opening_floats={"Cash": 100})["entry"]
				service.close_till(
					opening_entry=entry, counted={"Cash": 100 + over}, variance_reason="RPOS test"
				)

				context = printing.shift_report_context(opening_entry=entry)
				html = frappe.get_template("templates/emails/rpos_shift_report.html").render(
					{**context, "title": "x"}
				)
				self.assertIn(said, html)
				self.assertIn("RPOS test", html)
				paper = frappe.render_template(SHIFT_REPORT.format(css=""), context)
				self.assertIn("المعدود", paper)
				self.assertEqual(said in paper, bool(over))
				self.assertNotIn("ما انعدّ", html)
				self._clear()

	def test_a_day_s_mail_is_drawn_with_no_terminal_to_ask(self):
		opened = service.open_till(pos_profile=self.profile)
		service.close_day(shift_name=opened["shift"])

		context = printing.shift_report_context(shift=opened["shift"])
		html = frappe.get_template("templates/emails/rpos_shift_report.html").render(
			{**context, "title": "x"}
		)
		self.assertIn(f"Z{context['report']['z_number']}", html)

	def test_a_mail_that_fails_costs_nothing(self):
		self._asks(1, 1)
		entry = service.open_till(pos_profile=self.profile)["entry"]
		with (
			patch.object(report_email.frappe, "enqueue", side_effect=ConnectionError),
			patch.object(report_email.frappe, "log_error"),
		):
			service.close_till(opening_entry=entry)
		self.assertEqual(frappe.db.get_value("POS Opening Entry", entry, "status"), "Closed")

		with (
			patch.object(report_email.frappe, "sendmail", side_effect=frappe.OutgoingEmailError),
			patch.object(report_email.frappe, "log_error") as logged,
		):
			report_email.send(branch=BRANCH, opening_entry=entry)
		logged.assert_called_once()

	def test_the_branch_form_refuses_a_bad_address_or_none(self):
		branch = frappe.get_doc("Branch", BRANCH)
		branch.rpos_report_emails, branch.rpos_email_drawer_report = "not an address", 1
		with self.assertRaises(frappe.InvalidEmailAddressError):
			report_email.check_branch(branch)

		branch.rpos_report_emails = ""
		with self.assertRaises(frappe.ValidationError):
			report_email.check_branch(branch)

		branch.rpos_report_emails = "a@example.com, b@example.com"
		report_email.check_branch(branch)
		self.assertEqual(branch.rpos_report_emails, "a@example.com\nb@example.com")
