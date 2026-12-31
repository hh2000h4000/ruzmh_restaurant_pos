# Copyright (c) 2026, RPOS and contributors
# For license information, please see license.txt

"""Printing tests.

The pipeline splits at the bytes: the server renders and queues, an agent inside
the restaurant sends and reports (`D-084`). These cover both halves of that seam
and the rules that keep one ticket from becoming two plates of food.

Refs: FR-6.4, FR-7.2, FR-7.3, FR-7.5, BR-070, BR-072, D-084, D-085
"""

import base64
import io
import os
import pathlib
from unittest.mock import patch

import frappe
from frappe.utils import add_to_date, now_datetime

from restaurant_pos.api import order as order_api
from restaurant_pos.api import printing as api
from restaurant_pos.restaurant_pos.doctype.pos_print_agent import pos_print_agent
from restaurant_pos.setup import print_templates
from restaurant_pos.tests.integration import RPOSTestCase
from restaurant_pos.tests.test_order import BRANCH, ITEM, OrderTestBase, _make_cashier
from restaurant_pos.tests.test_payment import PaymentTestBase
from restaurant_pos.tests.test_returns import REASON as RETURN_REASON
from restaurant_pos.tests.test_returns import ReturnTestBase
from restaurant_pos.utils import kitchen
from restaurant_pos.utils import order as orders
from restaurant_pos.utils import printing as service
from restaurant_pos.utils import returns as service_returns
from restaurant_pos.utils.sale_doc import SALE


def _white_png(width: int, height: int) -> bytes:
	"""A blank bitmap of a known size, for the arithmetic tests."""
	from PIL import Image

	out = io.BytesIO()
	Image.new("1", (width, height), 1).save(out, format="PNG")
	return out.getvalue()


def _agent(title: str) -> str:
	existing = frappe.db.get_value("POS Print Agent", {"title": title, "branch": BRANCH})
	if existing:
		return existing

	return (
		frappe.get_doc({"doctype": "POS Print Agent", "title": title, "branch": BRANCH, "is_active": 1})
		.insert(ignore_permissions=True)
		.name
	)


def _printer(title: str, *, agent: str, fallback: str | None = None) -> str:
	existing = frappe.db.get_value("POS Printer", {"title": title, "branch": BRANCH})
	if existing:
		frappe.db.set_value("POS Printer", existing, "fallback_printer", fallback)
		return existing

	return (
		frappe.get_doc(
			{
				"doctype": "POS Printer",
				"title": title,
				"branch": BRANCH,
				"print_agent": agent,
				"connection_type": "network",
				"ip_address": "127.0.0.1",
				"port": 9100,
				"printer_model": "epson",
				"paper_width": "80mm",
				"print_mode": "image",
				"cut_after_print": 1,
				"is_active": 1,
				"fallback_printer": fallback,
			}
		)
		.insert(ignore_permissions=True)
		.name
	)


class PrintingTestBase(OrderTestBase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.agent = _agent("RPOS Test Agent")
		cls.backup_printer = _printer("RPOS Test Backup Printer", agent=cls.agent)
		cls.printer = _printer("RPOS Test Printer", agent=cls.agent, fallback=cls.backup_printer)
		cls.grill = frappe.db.get_value("Production Center", {"title": "RPOS Test Grill"}, "name")
		frappe.db.commit()

	def setUp(self):
		super().setUp()
		# Stated every time rather than once in setUpClass. Several tests here
		# move a printer between agents on purpose, and a test that inherits the
		# previous one's arrangement fails for a reason that is not written in it.
		frappe.db.set_value("Production Center", self.grill, "printer", self.printer)
		frappe.db.set_value("Production Center", self.grill, "auto_print_on_send", 1)
		frappe.db.set_value(
			"POS Printer",
			self.printer,
			{"print_agent": self.agent, "fallback_printer": self.backup_printer, "is_active": 1},
		)
		frappe.db.set_value("POS Printer", self.backup_printer, "print_agent", self.agent)

		# Start from an empty queue. `setUpClass` commits its printers, so jobs
		# from previous runs survive the per-test rollback — and `claim` takes
		# the oldest five, which were somebody else's. The first version of this
		# file failed on a job it never created.
		frappe.db.delete("POS Print Job", {"agent": self.agent})

	def _sent_kot(self):
		order = self._order()
		row = orders.add_item(order, item=ITEM, qty=1)
		row.production_center = self.grill
		order.save(ignore_permissions=True)

		result = kitchen.send_to_kitchen(order)
		return frappe.get_doc("Kitchen Order Ticket", result["kots_created"][0]["kot_name"])


class TestTheBytes(RPOSTestCase):
	"""The half that has no database in it."""

	def test_a_raster_command_states_the_width_in_bytes(self):
		"""`GS v 0` counts bytes across and dots down; mixing them prints noise."""
		rendered = service.png_to_escpos(_white_png(576, 10), cut=False)

		self.assertEqual(rendered.width_dots, 576)
		self.assertEqual(rendered.height_dots, 10)

		# ESC @ then GS v 0 m xL xH yL yH
		self.assertTrue(rendered.payload.startswith(service.INIT))
		header = rendered.payload[len(service.INIT) :][:8]
		self.assertEqual(header[:3], b"\x1dv0")
		self.assertEqual(header[4] | (header[5] << 8), 576 // 8)
		self.assertEqual(header[6] | (header[7] << 8), 10)

	def test_a_white_page_fires_no_dots(self):
		"""1 is white on the way in and a fired dot on the way out.

		Getting this inversion wrong prints a solid black rectangle, empties the
		roll, and looks like a hardware fault.
		"""
		rendered = service.png_to_escpos(_white_png(64, 8), cut=False)
		body = rendered.payload[len(service.INIT) + 8 :]

		self.assertEqual(set(body), {0})

	def test_a_mid_grey_stroke_still_fires_a_dot(self):
		"""D-109 — the threshold, from a real print rather than from taste.

		At the obvious midpoint the anti-aliased body of every stroke is thrown
		away, and on paper that did not read as "slightly light": the colon in
		an address, a full stop, the dots that tell Arabic letters apart and
		both horizontal rules were simply **absent**.
		"""
		import io as _io

		from PIL import Image

		# 150 is inside the band a font's edge pixels live in — dark enough to
		# be part of the letter, light enough that a midpoint discards it.
		out = _io.BytesIO()
		Image.new("L", (8, 8), 150).save(out, format="PNG")

		rendered = service.png_to_escpos(out.getvalue(), cut=False)
		body = rendered.payload[len(service.INIT) + 8 :]

		self.assertNotEqual(set(body), {0}, "a mid-grey stroke printed as blank paper")

	def test_white_paper_is_still_left_alone(self):
		"""Raising it must not start firing dots at the background."""
		rendered = service.png_to_escpos(_white_png(64, 8), cut=False)
		body = rendered.payload[len(service.INIT) + 8 :]

		self.assertEqual(set(body), {0})

	def test_the_page_ends_at_its_last_dot_of_ink(self):
		"""`D-484` — the user's receipt came out with a third of its length blank below it."""
		import io as _io

		from PIL import Image

		page = Image.new("L", (64, 400), 255)
		page.putpixel((5, 99), 0)
		out = _io.BytesIO()
		page.save(out, format="PNG")

		self.assertEqual(service.png_to_escpos(out.getvalue(), cut=False).height_dots, 100)

	def test_cutting_is_the_printer_s_setting(self):
		png = _white_png(64, 8)

		self.assertTrue(service.png_to_escpos(png, cut=True).payload.endswith(service.FEED_AND_CUT))
		self.assertFalse(service.png_to_escpos(png, cut=False).payload.endswith(service.FEED_AND_CUT))


class TestTheConnection(RPOSTestCase):
	"""What a printer may be saved with, by connection type.

	Validated without saving: the rules are the controller's, and a saved
	printer would need a branch and an agent that say nothing about them.
	"""

	def _printer(self, **fields):
		return frappe.get_doc(
			{"doctype": "POS Printer", "title": "RPOS Connection Test", "branch": BRANCH, **fields}
		)

	def test_a_windows_printer_is_saved_by_its_name_alone(self):
		"""`D-212` — found by the user: it was refused for want of a USB vendor id."""
		printer = self._printer(
			connection_type="windows",
			windows_printer_name="  EPSON TM-T70 Receipt ",
			ip_address="192.168.8.192",
			usb_vendor_id="04b8",
		)

		printer.validate_connection()

		self.assertEqual(printer.windows_printer_name, "EPSON TM-T70 Receipt")
		self.assertIsNone(printer.ip_address)
		self.assertIsNone(printer.usb_vendor_id)

	def test_a_windows_printer_needs_its_name(self):
		printer = self._printer(connection_type="windows", windows_printer_name="  ")

		with self.assertRaisesRegex(frappe.ValidationError, "Windows Printer Name"):
			printer.validate_connection()

	def test_a_usb_printer_still_needs_its_ids(self):
		printer = self._printer(connection_type="usb", windows_printer_name="EPSON TM-T70 Receipt")

		with self.assertRaisesRegex(frappe.ValidationError, "USB Vendor ID"):
			printer.validate_connection()

	def test_a_print_width_that_is_a_typo_is_refused(self):
		"""`D-215` — 5120 for 512 would draw every receipt ten times too wide."""
		with self.assertRaisesRegex(frappe.ValidationError, "Print Width"):
			self._printer(print_width_dots=5120).validate_print_width()

		self._printer(print_width_dots=512).validate_print_width()
		self._printer(print_width_dots=0).validate_print_width()

	def test_a_network_printer_forgets_a_windows_name(self):
		printer = self._printer(
			connection_type="network", ip_address="192.168.8.192", windows_printer_name="EPSON"
		)

		printer.validate_connection()

		self.assertIsNone(printer.windows_printer_name)


class TestTheRightToLeftMark(RPOSTestCase):
	"""Both halves of the condition, because both were measured (D-090)."""

	def test_arabic_with_digits_is_marked(self):
		"""Unmarked, the renderer draws only the tail of it."""
		self.assertTrue(service.rtl("برغر لحم 200 جرام").startswith(service.RLM))
		self.assertTrue(service.rtl("ضريبة القيمة المضافة 15%").startswith(service.RLM))

	def test_arabic_without_digits_is_left_alone(self):
		"""Marking it is what turned "شيش طاووق" into "ﺱ طاووق"."""
		self.assertEqual(service.rtl("شيش طاووق"), "شيش طاووق")

	def test_the_text_itself_is_never_changed(self):
		"""Only prefixed. A filter that rewrote a dish name would be worse."""
		for text in ("برغر لحم 200 جرام", "شيش طاووق", "Cash", "طاولة 5"):
			self.assertTrue(service.rtl(text).endswith(text))

	def test_nothing_renders_as_the_word_none(self):
		self.assertEqual(service.rtl(None), "")

	def test_it_is_registered_as_a_jinja_filter(self):
		"""The templates call it as `| rtl`; unregistered, every print fails."""
		rendered = frappe.render_template("{{ 'قطعة 200 جرام' | rtl }}", {})
		self.assertTrue(rendered.startswith(service.RLM))


class TestWhichTemplate(RPOSTestCase):
	def test_the_shipped_default_is_found(self):
		name = service.resolve_template("customer_receipt", paper_width="80mm", branch=BRANCH)
		self.assertEqual(frappe.db.get_value("POS Print Template", name, "template_type"), "customer_receipt")

	def test_a_branch_template_beats_the_default(self):
		"""A branch that customised its receipt keeps it."""
		title = "RPOS Test Branch Receipt"
		if not frappe.db.exists("POS Print Template", title):
			frappe.get_doc(
				{
					"doctype": "POS Print Template",
					"title": title,
					"title_ar": "اختبار",
					"template_type": "customer_receipt",
					"paper_width": "80mm",
					"branch": BRANCH,
					"template_html": "<html><body>branch</body></html>",
				}
			).insert(ignore_permissions=True)

		self.assertEqual(
			service.resolve_template("customer_receipt", paper_width="80mm", branch=BRANCH),
			title,
		)

	def test_an_explicit_choice_beats_everything(self):
		self.assertEqual(
			service.resolve_template(
				"customer_receipt", paper_width="80mm", branch=BRANCH, explicit="Customer Receipt 58mm"
			),
			"Customer Receipt 58mm",
		)

	def test_no_template_is_an_error_not_a_blank_page(self):
		"""A missing template must stop, not render an empty roll of paper."""
		with self.assertRaises(frappe.ValidationError):
			service.resolve_template("shift_report", paper_width="nonsense", branch=BRANCH)


class TestAJobIsAddressed(PrintingTestBase):
	def test_a_kot_reaches_its_station_s_printer(self):
		kot = self._sent_kot()
		job = service.print_kot(kot.name)

		self.assertIsNotNone(job)
		doc = frappe.get_doc("POS Print Job", job)
		self.assertEqual(doc.printer, self.printer)
		self.assertEqual(doc.agent, self.agent)
		self.assertEqual(doc.job_type, "kot")
		self.assertEqual(doc.reference_name, kot.name)
		self.assertEqual(doc.status, "queued")
		self.assertGreater(doc.payload_bytes, 0)

	def test_the_agent_is_copied_not_followed(self):
		"""Moving a printer to another agent must not move a queued job.

		A ticket already rendered for the kitchen printer belongs to whoever
		owned it when it was queued; re-reading the link at claim time would let
		an edit on a form redirect work that is already in flight.
		"""
		kot = self._sent_kot()
		job = service.print_kot(kot.name)

		other = _agent("RPOS Test Other Agent")
		frappe.db.set_value("POS Printer", self.printer, "print_agent", other)

		self.assertEqual(frappe.db.get_value("POS Print Job", job, "agent"), self.agent)
		frappe.db.set_value("POS Printer", self.printer, "print_agent", self.agent)

	def test_a_station_with_no_printer_says_so(self):
		"""BR-070 level 7 has run out and `pending` would be a lie."""
		frappe.db.set_value("Production Center", self.grill, "printer", None)
		frappe.db.set_value("POS Profile", self.profile, "default_printer", None)

		kot = self._sent_kot()
		self.assertIsNone(service.print_kot(kot.name))
		self.assertEqual(frappe.db.get_value("Kitchen Order Ticket", kot.name, "print_status"), "failed")

	def test_a_station_that_does_not_auto_print_stays_pending(self):
		"""Nobody asked. Not printed, and not failed either."""
		frappe.db.set_value("Production Center", self.grill, "auto_print_on_send", 0)
		try:
			kot = self._sent_kot()
			self.assertIsNone(service.print_kot(kot.name))
			self.assertEqual(frappe.db.get_value("Kitchen Order Ticket", kot.name, "print_status"), "pending")
		finally:
			frappe.db.set_value("Production Center", self.grill, "auto_print_on_send", 1)

	def test_a_reprint_prints_even_when_the_station_does_not_auto_print(self):
		"""A reprint is a person asking for paper (FR-6.4)."""
		frappe.db.set_value("Production Center", self.grill, "auto_print_on_send", 0)
		try:
			kot = self._sent_kot()
			self.assertIsNotNone(service.print_kot(kot.name, force=True))
		finally:
			frappe.db.set_value("Production Center", self.grill, "auto_print_on_send", 1)

	def test_a_printer_with_no_agent_is_refused(self):
		frappe.db.set_value("POS Printer", self.printer, "print_agent", None)
		try:
			kot = self._sent_kot()
			# print_kot swallows it, which is the contract — but it must not
			# have queued anything for nobody to collect.
			before = frappe.db.count("POS Print Job")
			service.print_kot(kot.name)
			self.assertEqual(frappe.db.count("POS Print Job"), before)
		finally:
			frappe.db.set_value("POS Printer", self.printer, "print_agent", self.agent)


class TestWhatTheKitchenReads(PrintingTestBase):
	"""A cook reads names, not document ids (D-087)."""

	def test_the_station_is_named_not_numbered(self):
		kot = self._sent_kot()
		center = frappe.get_doc("Production Center", kot.production_center)

		context = service.kot_context(kot, center)

		self.assertEqual(context["station"], center.title_ar or center.title)
		self.assertNotEqual(context["station"], kot.production_center)

	def test_the_table_is_its_number_not_its_record(self):
		"""The record's name is long enough to widen the page.

		In an RTL ticket that pushes the start of every line off the right edge
		of the roll, and the item names print sheared off — which is what the
		first real kitchen ticket did.
		"""
		table = frappe.db.get_value("Restaurant Table", {}, ["name", "table_number"], as_dict=True)
		if not table:
			self.skipTest("no tables on this site")

		kot = self._sent_kot()
		kot.db_set("table", table.name, update_modified=False)
		kot.reload()

		context = service.kot_context(kot, frappe.get_doc("Production Center", kot.production_center))

		self.assertEqual(context["table_number"], table.table_number)

	def test_a_ticket_with_no_table_still_renders(self):
		"""Takeaway has no table, and a missing one must not stop the food."""
		kot = self._sent_kot()
		kot.db_set("table", None, update_modified=False)
		kot.reload()

		context = service.kot_context(kot, frappe.get_doc("Production Center", kot.production_center))

		self.assertIsNone(context["table_number"])
		self.assertIsNotNone(service.print_kot(kot.name))

	def test_a_ticket_with_an_add_on_prints_and_names_it(self):
		"""D-390 — every ticket carrying an add-on failed to queue.

		The template called `frappe.parse_json`, which the sandboxed renderer
		does not offer, and read `title` from rows that store `option_ar`.
		"""
		kot = self._sent_kot()
		modifiers = frappe.as_json(
			[
				{
					"group": "Drink Size",
					"option": "Small",
					"option_ar": "صغير",
					"amount": 0,
					"price_effect": "none",
				}
			]
		)
		frappe.db.set_value("KOT Item", kot.items[0].name, "modifiers", modifiers)
		kot.reload()

		context = service.kot_context(kot, frappe.get_doc("Production Center", kot.production_center))
		self.assertEqual(context["doc"].items[0].modifier_lines, ["صغير"])

		template = frappe.db.get_value(
			"POS Print Template", {"template_type": "kot", "is_default": 1, "paper_width": "80mm"}, "name"
		)
		self.assertIn("صغير", service.render_html(template, context))
		self.assertIsNotNone(service.print_kot(kot.name))


class TestTheAgentSeam(PrintingTestBase):
	def _as_agent(self):
		user = frappe.db.get_value("POS Print Agent", self.agent, "user")
		frappe.set_user(user)
		return user

	def tearDown(self):
		frappe.set_user("Administrator")
		super().tearDown()

	def _unreported_for(self, job, seconds):
		frappe.db.set_value("POS Print Job", job, "claimed_at", add_to_date(now_datetime(), seconds=-seconds))

	def test_claiming_marks_the_job_taken(self):
		kot = self._sent_kot()
		job = service.print_kot(kot.name)
		self._as_agent()

		claimed = api.claim(version="test", host="bench")["jobs"]
		names = [row["name"] for row in claimed]

		self.assertIn(job, names)
		self.assertEqual(frappe.db.get_value("POS Print Job", job, "status"), "claimed")

	def test_a_claim_carries_the_connection_not_the_document(self):
		"""The agent gets an address and bytes, and nothing else about the sale."""
		kot = self._sent_kot()
		service.print_kot(kot.name)
		self._as_agent()

		row = api.claim()["jobs"][0]

		self.assertEqual(row["printer"]["ip_address"], "127.0.0.1")
		self.assertEqual(row["printer"]["port"], 9100)
		self.assertTrue(base64.b64decode(row["payload"]).startswith(service.INIT))

	def test_a_windows_printer_is_named_to_the_agent_as_windows_lists_it(self):
		"""`D-212` — a USB printer on a Windows PC is reached through its spooler,
		and the name is the whole address."""
		frappe.db.set_value(
			"POS Printer",
			self.printer,
			{"connection_type": "windows", "windows_printer_name": "POS-X Thermal Printer"},
		)
		frappe.clear_document_cache("POS Printer", self.printer)
		kot = self._sent_kot()
		service.print_kot(kot.name)
		self._as_agent()

		row = api.claim()["jobs"][0]

		self.assertEqual(row["printer"]["connection_type"], "windows")
		self.assertEqual(row["printer"]["windows_printer_name"], "POS-X Thermal Printer")

	def _measured_width(self, dots):
		frappe.db.set_value("POS Printer", self.printer, "print_width_dots", dots)
		frappe.clear_document_cache("POS Printer", self.printer)
		self.addCleanup(frappe.clear_document_cache, "POS Printer", self.printer)
		self.addCleanup(frappe.db.set_value, "POS Printer", self.printer, "print_width_dots", 0)

	def test_a_ticket_is_drawn_as_wide_as_the_printer_reaches_not_as_its_paper(self):
		"""`D-215` — a 180 dpi head on 80mm paper reaches 512 dots; drawn at 576,
		the right of every Arabic line fell off the user's receipt."""
		self._measured_width(512)
		kot = self._sent_kot()

		with patch.object(service, "html_to_png", wraps=service.html_to_png) as render:
			service.print_kot(kot.name)

		self.assertEqual(render.call_args.kwargs["width_dots"], 512)

	def test_the_test_page_ruler_marks_512_for_a_180_dpi_printer(self):
		"""Where somebody finds the number to type in the first place."""
		frappe.db.set_value("POS Printer", self.printer, "paper_width", "80mm")
		frappe.clear_document_cache("POS Printer", self.printer)

		with patch.object(service, "html_to_png", wraps=service.html_to_png) as render:
			api.test_print(self.printer)

		self.assertIn(">512<", render.call_args.args[0])

	def test_a_claimed_job_is_not_handed_out_twice(self):
		"""Two tickets in the kitchen become two plates of food."""
		kot = self._sent_kot()
		service.print_kot(kot.name)
		self._as_agent()

		first = {row["name"] for row in api.claim()["jobs"]}
		second = {row["name"] for row in api.claim()["jobs"]}

		self.assertTrue(first)
		self.assertFalse(first & second)

	def test_a_job_the_agent_never_reported_is_not_handed_out_again(self):
		"""`D-405` — it used to come back after two minutes and print again, and
		did: one receipt, two tickets and a drawer kick, four times each (`D-404`)."""
		kot = self._sent_kot()
		job = service.print_kot(kot.name)
		self._as_agent()
		api.claim()["jobs"]
		self._unreported_for(job, service.UNREPORTED_SECONDS + 10)

		self.assertNotIn(job, [row["name"] for row in api.claim()["jobs"]])
		service.sweep_jobs()
		self.assertNotIn(job, [row["name"] for row in api.claim()["jobs"]])
		self.assertEqual(frappe.db.get_value("POS Print Job", job, "status"), "unconfirmed")
		self.assertEqual(frappe.db.get_value("POS Print Job", job, "agent"), self.agent)

	def test_a_ticket_whose_moment_has_passed_is_not_printed(self):
		"""D-108 — a kitchen ticket has a shelf life.

		An agent switched off all day and connected at closing would otherwise
		print every ticket the day queued: a cook receiving twenty orders that
		were served, cancelled or paid hours ago, with no way to tell which.
		"""
		kot = self._sent_kot()
		job = service.print_kot(kot.name)
		frappe.db.set_value(
			"POS Print Job",
			job,
			"creation",
			add_to_date(now_datetime(), seconds=-(service.SHELF_SECONDS + 10)),
			update_modified=False,
		)

		self._as_agent()
		claimed = [row["name"] for row in api.claim()["jobs"]]

		self.assertNotIn(job, claimed)
		self.assertEqual(frappe.db.get_value("POS Print Job", job, "status"), "failed")

	def test_it_is_marked_rather_than_deleted(self):
		"""'Queued and never printed' is the answer to a real question."""
		kot = self._sent_kot()
		job = service.print_kot(kot.name)
		frappe.db.set_value(
			"POS Print Job",
			job,
			"creation",
			add_to_date(now_datetime(), seconds=-(service.SHELF_SECONDS + 10)),
			update_modified=False,
		)

		self._as_agent()
		api.claim()["jobs"]

		self.assertTrue(frappe.db.exists("POS Print Job", job))
		self.assertTrue(frappe.db.get_value("POS Print Job", job, "error"))

	def test_an_expired_ticket_says_so_on_the_ticket_too(self):
		"""`D-211` — the job was marked failed while its ticket kept saying
		`pending`, so the order screen could never warn about the one failure
		that lasts longest: a printer off all afternoon."""
		kot = self._sent_kot()
		job = service.print_kot(kot.name)
		frappe.db.set_value(
			"POS Print Job",
			job,
			"creation",
			add_to_date(now_datetime(), seconds=-(service.SHELF_SECONDS + 10)),
			update_modified=False,
		)

		self._as_agent()
		api.claim()["jobs"]

		self.assertEqual(frappe.db.get_value("Kitchen Order Ticket", kot.name, "print_status"), "failed")
		self.assertFalse(
			frappe.db.exists("POS Print Job", {"retry_of": job}),
			"too late for its printer, too late for the backup",
		)

	def _aged_by(self, job, seconds):
		frappe.db.set_value(
			"POS Print Job",
			job,
			"creation",
			add_to_date(now_datetime(), seconds=-seconds),
			update_modified=False,
		)

	def test_a_drawer_kick_lives_thirty_seconds_and_a_ticket_two_minutes(self):
		"""`D-412` — a drawer that springs open a minute after the sale is cash on
		show with nobody at the till; a ticket printed after its order was called
		through by voice and served is a second plate."""
		frappe.db.set_value("POS Profile", self.profile, "default_printer", self.printer)
		kick = service.open_drawer(self.profile, reason="test")
		young = service.print_kot(self._sent_kot().name)
		old = service.print_kot(self._sent_kot().name)
		self._aged_by(kick, 40)
		self._aged_by(young, 90)
		self._aged_by(old, 130)

		self._as_agent()
		claimed = [row["name"] for row in api.claim()["jobs"]]

		self.assertNotIn(kick, claimed)
		self.assertNotIn(old, claimed)
		self.assertIn(young, claimed, "ninety seconds is still inside two minutes")
		self.assertEqual(frappe.db.get_value("POS Print Job", kick, "status"), "failed")
		self.assertEqual(frappe.db.get_value("POS Print Job", old, "status"), "failed")

	def test_a_fresh_ticket_is_untouched_by_that(self):
		kot = self._sent_kot()
		job = service.print_kot(kot.name)

		self._as_agent()

		self.assertIn(job, [row["name"] for row in api.claim()["jobs"]])

	def test_an_agent_cannot_report_on_another_agent_s_job(self):
		kot = self._sent_kot()
		job = service.print_kot(kot.name)

		other = _agent("RPOS Test Other Agent")
		frappe.set_user(frappe.db.get_value("POS Print Agent", other, "user"))

		with self.assertRaises(frappe.PermissionError):
			api.report(job=job, printed=1)

	def test_a_user_who_is_not_an_agent_is_refused(self):
		with self.assertRaises(frappe.PermissionError):
			pos_print_agent.for_session()


class TestWhatTheAgentReports(PrintingTestBase):
	def test_a_printed_job_marks_its_ticket_printed(self):
		"""One answer, not two (CLAUDE.md §5.5)."""
		kot = self._sent_kot()
		job = service.print_kot(kot.name)

		service.settle(job, printed=True)

		self.assertEqual(frappe.db.get_value("POS Print Job", job, "status"), "printed")
		self.assertEqual(frappe.db.get_value("Kitchen Order Ticket", kot.name, "print_status"), "printed")
		self.assertEqual(frappe.db.get_value("Kitchen Order Ticket", kot.name, "printer_used"), self.printer)

	def test_a_failure_keeps_the_reason_the_screen_says_it_by(self):
		"""`D-403` — agent 1.1.0 names why; the test print says it in words."""
		kot = self._sent_kot()
		job = service.print_kot(kot.name)

		service.settle(job, printed=False, error="PrintFailure: status 0x10", reason="paper_out")

		self.assertEqual(frappe.db.get_value("POS Print Job", job, "reason"), "paper_out")

	def test_a_site_not_yet_migrated_still_takes_the_report(self):
		"""`D-404` — the code ran before the column existed; every report failed and every
		ticket printed again every two minutes. The outcome must land regardless."""
		kot = self._sent_kot()
		job = service.print_kot(kot.name)
		from frappe.model.meta import Meta

		real = Meta.has_field

		def without_reason(meta, fieldname):
			return False if (meta.name, fieldname) == ("POS Print Job", "reason") else real(meta, fieldname)

		with patch.object(Meta, "has_field", without_reason):
			service.settle(job, printed=True, reason="paper_out")

		self.assertEqual(frappe.db.get_value("POS Print Job", job, "status"), "printed")

	def test_a_reason_it_does_not_know_is_not_kept(self):
		"""An agent may name a reason this server has no words for; the raw error stays."""
		kot = self._sent_kot()
		job = service.print_kot(kot.name)

		service.settle(job, printed=False, error="something new", reason="cosmic_rays")

		self.assertFalse(frappe.db.get_value("POS Print Job", job, "reason"))
		self.assertEqual(frappe.db.get_value("POS Print Job", job, "error"), "something new")

	def test_a_failure_goes_to_the_fallback_printer(self):
		"""BR-072 — the same bytes, somewhere else."""
		kot = self._sent_kot()
		job = service.print_kot(kot.name)

		service.settle(
			job, printed=False, error="Connection refused", reason="unreachable", nothing_sent=True
		)

		retry = frappe.db.get_value(
			"POS Print Job", {"retry_of": job}, ["name", "printer", "status", "payload"], as_dict=True
		)
		self.assertIsNotNone(retry)
		self.assertEqual(retry.printer, self.backup_printer)
		self.assertEqual(retry.status, "queued")
		self.assertEqual(retry.payload, frappe.db.get_value("POS Print Job", job, "payload"))

	def test_the_fallback_does_not_fall_back_again(self):
		"""One hop. A chain that loops prints until the paper runs out."""
		kot = self._sent_kot()
		job = service.print_kot(kot.name)
		service.settle(job, printed=False, error="first", reason="unreachable", nothing_sent=True)

		retry = frappe.db.get_value("POS Print Job", {"retry_of": job}, "name")
		service.settle(retry, printed=False, error="second", reason="unreachable", nothing_sent=True)

		self.assertFalse(frappe.db.exists("POS Print Job", {"retry_of": retry}))

	def test_a_failure_says_what_went_wrong(self):
		# No backup: with one, the ticket is still on its way (`D-211`, below).
		frappe.db.set_value("POS Printer", self.printer, "fallback_printer", None)
		kot = self._sent_kot()
		job = service.print_kot(kot.name)

		service.settle(job, printed=False, error="Out of paper")

		self.assertEqual(frappe.db.get_value("POS Print Job", job, "error"), "Out of paper")
		self.assertEqual(frappe.db.get_value("Kitchen Order Ticket", kot.name, "print_status"), "failed")

	def test_a_ticket_the_backup_may_still_print_is_not_yet_failed(self):
		"""`D-211` — a warning now would send the cashier to reprint a ticket about
		to come out of the backup printer: two tickets, two plates."""
		kot = self._sent_kot()
		job = service.print_kot(kot.name)

		service.settle(
			job, printed=False, error="Connection refused", reason="unreachable", nothing_sent=True
		)

		self.assertEqual(frappe.db.get_value("Kitchen Order Ticket", kot.name, "print_status"), "pending")

	def test_when_the_backup_fails_too_the_ticket_is_failed(self):
		kot = self._sent_kot()
		job = service.print_kot(kot.name)
		service.settle(job, printed=False, error="first", reason="unreachable", nothing_sent=True)
		retry = frappe.db.get_value("POS Print Job", {"retry_of": job}, "name")

		service.settle(retry, printed=False, error="second", reason="unreachable", nothing_sent=True)

		self.assertEqual(frappe.db.get_value("Kitchen Order Ticket", kot.name, "print_status"), "failed")


class NothingPrintsTwiceByItself(PrintingTestBase):
	"""`D-405`, `docs/15` §5.12 — the acceptance tests of stage 1.

	A job is printed again, or printed somewhere else, only when it is **known**
	not to have printed. Everything else is said to the cashier, who can see the
	printer. Driven through the agent's own endpoints, as the agent drives them.
	"""

	def setUp(self):
		super().setUp()
		self.other = _agent("RPOS Test Other Agent")

	def tearDown(self):
		frappe.set_user("Administrator")
		super().tearDown()

	def _as(self, agent):
		frappe.set_user(frappe.db.get_value("POS Print Agent", agent, "user"))

	def _taken(self):
		"""A ticket the agent has taken and not yet reported on."""
		kot = self._sent_kot()
		job = service.print_kot(kot.name)
		self._as(self.agent)
		self.assertIn(job, [row["name"] for row in api.claim()["jobs"]])
		frappe.set_user("Administrator")
		return kot, job

	def _aged(self, job, field, seconds):
		frappe.db.set_value(
			"POS Print Job", job, field, add_to_date(now_datetime(), seconds=-seconds), update_modified=False
		)

	def _status(self, job):
		return frappe.db.get_value("POS Print Job", job, "status")

	def _ticket(self, kot):
		return frappe.db.get_value("Kitchen Order Ticket", kot.name, "print_status")

	def _reprinted(self, kot):
		"""The cashier's reprint, and the worker that renders it."""
		kitchen.reprint(kot.name)
		return service.print_kot(kot.name, force=True)

	# ق١ ------------------------------------------------------------------

	def test_q1_a_slow_report_never_sends_the_ticket_to_another_agent(self):
		_kot, job = self._taken()
		self._aged(job, "claimed_at", service.UNREPORTED_SECONDS + 30)
		service.sweep_jobs()

		self._as(self.other)
		self.assertNotIn(job, [row["name"] for row in api.claim()["jobs"]])
		self._as(self.agent)
		self.assertNotIn(job, [row["name"] for row in api.claim()["jobs"]])

		self.assertEqual(frappe.db.get_value("POS Print Job", job, "agent"), self.agent)
		self.assertFalse(frappe.db.exists("POS Print Job", {"retry_of": job}))

	def test_q1_nor_before_the_sweep_has_looked(self):
		_kot, job = self._taken()
		self._aged(job, "claimed_at", 600)

		self._as(self.other)
		self.assertNotIn(job, [row["name"] for row in api.claim()["jobs"]])
		self.assertEqual(self._status(job), "claimed")

	# ق٢ ------------------------------------------------------------------

	def test_q2_no_report_is_said_to_the_cashier_and_stays_where_it_is(self):
		kot, job = self._taken()
		self._aged(job, "claimed_at", service.UNREPORTED_SECONDS + 1)

		service.sweep_jobs()

		self.assertEqual(self._status(job), "unconfirmed")
		self.assertEqual(self._ticket(kot), "failed")
		alert = next(row for row in kitchen.print_alerts(BRANCH, 50) if row["kot_name"] == kot.name)
		self.assertTrue(alert["unconfirmed"])
		self.assertEqual(alert["state"], "failed")

	def test_q2_a_report_still_on_time_is_left_alone(self):
		kot, job = self._taken()
		self._aged(job, "claimed_at", service.UNREPORTED_SECONDS - 10)

		service.sweep_jobs()

		self.assertEqual(self._status(job), "claimed")
		self.assertEqual(self._ticket(kot), "pending")

	def test_q2_a_ticket_no_agent_took_rings_and_still_waits(self):
		"""Nobody took it, so nothing was sent: known unprinted, and an agent
		that comes back still prints it."""
		kot = self._sent_kot()
		job = service.print_kot(kot.name)
		self._aged(job, "creation", service.UNTAKEN_SECONDS + 5)

		service.sweep_jobs()

		self.assertEqual(self._status(job), "queued")
		self.assertEqual(self._ticket(kot), "failed")
		alert = next(row for row in kitchen.print_alerts(BRANCH, 50) if row["kot_name"] == kot.name)
		self.assertFalse(alert["unconfirmed"], "nothing was sent, so it is known not to have printed")

		self._as(self.agent)
		self.assertIn(job, [row["name"] for row in api.claim()["jobs"]])
		api.report(job=job, printed=1)
		self.assertEqual(self._ticket(kot), "printed")

	def test_q2_a_dead_agent_s_backlog_expires_without_it(self):
		"""`D-108` used to run only when the agent itself asked again — which a
		dead agent never does."""
		kot = self._sent_kot()
		job = service.print_kot(kot.name)
		self._aged(job, "creation", service.SHELF_SECONDS + 10)

		service.sweep_jobs()

		self.assertEqual(self._status(job), "failed")
		self.assertFalse(frappe.db.exists("POS Print Job", {"retry_of": job}))

	# ق٣أ -----------------------------------------------------------------

	def test_q3a_a_reprint_cancels_the_copy_nobody_took(self):
		kot = self._sent_kot()
		first = service.print_kot(kot.name)

		second = self._reprinted(kot)

		self.assertEqual(self._status(first), "cancelled")
		self._as(self.agent)
		taken = [row["name"] for row in api.claim()["jobs"]]
		self.assertNotIn(first, taken, "the agent that comes back must not print the original")
		self.assertIn(second, taken)

	def test_q3a_a_report_on_a_cancelled_copy_changes_nothing(self):
		kot = self._sent_kot()
		first = service.print_kot(kot.name)
		self._reprinted(kot)

		service.settle(first, printed=True)

		self.assertEqual(self._status(first), "cancelled")

	# ق٣ب -----------------------------------------------------------------

	def test_q3b_a_reprint_leaves_a_taken_copy_with_its_agent(self):
		"""It may be on the roll or in the Windows queue; no row pulls it back."""
		kot, first = self._taken()

		second = self._reprinted(kot)

		self.assertEqual(self._status(first), "claimed")
		self.assertEqual(self._status(second), "queued")
		self.assertNotEqual(first, second)

	def test_q3b_the_taken_copy_going_quiet_does_not_ring_over_the_reprint(self):
		kot, first = self._taken()
		self._reprinted(kot)
		self._aged(first, "claimed_at", service.UNREPORTED_SECONDS + 1)

		service.sweep_jobs()

		self.assertEqual(self._status(first), "unconfirmed")
		self.assertEqual(self._ticket(kot), "pending", "the reprint speaks for the ticket now")

	# ق٤ ------------------------------------------------------------------

	def test_q4_a_late_report_on_the_original_leaves_the_reprint_alone(self):
		kot, first = self._taken()
		self._aged(first, "claimed_at", service.UNREPORTED_SECONDS + 1)
		service.sweep_jobs()
		second = self._reprinted(kot)

		self._as(self.agent)
		api.report(job=first, printed=1)

		self.assertEqual(self._status(first), "printed")
		self.assertEqual(self._status(second), "queued")

	def test_q4_a_late_failure_of_the_original_does_not_ring_for_the_reprint(self):
		kot, first = self._taken()
		self._aged(first, "claimed_at", service.UNREPORTED_SECONDS + 1)
		service.sweep_jobs()
		second = self._reprinted(kot)
		self._as(self.agent)
		api.claim()["jobs"]
		api.report(job=second, printed=1)

		api.report(job=first, printed=0, error="Connection refused", reason="unreachable")

		self.assertEqual(self._ticket(kot), "printed")
		self.assertFalse(frappe.db.exists("POS Print Job", {"retry_of": first}))

	def test_q4_a_late_failure_does_not_overrule_the_cashier(self):
		kot, job = self._taken()
		self._aged(job, "claimed_at", service.UNREPORTED_SECONDS + 1)
		service.sweep_jobs()
		kitchen.confirm_printed(kot.name)

		self._as(self.agent)
		api.report(job=job, printed=0, error="Connection refused", reason="unreachable")

		self.assertEqual(self._ticket(kot), "printed")
		self.assertFalse(frappe.db.exists("POS Print Job", {"retry_of": job}), "late is never a reason")

	def test_q4_a_late_success_closes_its_own_alert(self):
		kot, job = self._taken()
		self._aged(job, "claimed_at", service.UNREPORTED_SECONDS + 1)
		service.sweep_jobs()

		self._as(self.agent)
		api.report(job=job, printed=1)

		self.assertEqual(self._status(job), "printed")
		self.assertEqual(self._ticket(kot), "printed")

	# ق٦أ -----------------------------------------------------------------

	def test_q6a_a_failure_that_sent_nothing_goes_to_the_backup_once(self):
		kot, job = self._taken()

		self._as(self.agent)
		api.report(job=job, printed=0, error="cannot reach", reason="unreachable", nothing_sent=1)
		api.report(job=job, printed=0, error="cannot reach", reason="unreachable", nothing_sent=1)

		self.assertEqual(self._status(job), "failed")
		self.assertEqual(frappe.db.count("POS Print Job", {"retry_of": job}), 1)
		self.assertEqual(self._ticket(kot), "pending")

	def test_q6a_the_agent_saying_nothing_left_it_is_known(self):
		kot = self._sent_kot()
		job = service.print_kot(kot.name)
		service.settle(job, printed=False, error="x", reason="paper_out", nothing_sent=True)
		self.assertEqual(self._status(job), "failed")

	# ق٦ب -----------------------------------------------------------------

	def test_q6b_anything_else_is_unconfirmed_and_stays_off_the_backup(self):
		"""Not said is not known (`D-423`): a reason alone, even one that usually
		sends nothing, is the agent's words for the screen, not its account of bytes."""
		for reason in ("not_taken", None, "cosmic_rays", "unreachable"):
			with self.subTest(reason=reason):
				kot = self._sent_kot()
				job = service.print_kot(kot.name)
				service.settle(job, printed=False, error="broke", reason=reason)
				self.assertEqual(self._status(job), "unconfirmed")
				self.assertFalse(frappe.db.exists("POS Print Job", {"retry_of": job}))
				self.assertEqual(self._ticket(kot), "failed")

	# The cashier's answer --------------------------------------------------

	def test_it_printed_is_an_answer_and_is_on_the_bill_s_story(self):
		kot, job = self._taken()
		self._aged(job, "claimed_at", service.UNREPORTED_SECONDS + 1)
		service.sweep_jobs()

		kitchen.confirm_printed(kot.name)

		self.assertEqual(self._ticket(kot), "printed")
		self.assertTrue(
			frappe.db.exists(
				"POS Order Activity", {"restaurant_order": kot.restaurant_order, "action": "print_confirmed"}
			)
		)

	def test_it_printed_is_refused_for_a_ticket_that_is_not_waiting(self):
		kot = self._sent_kot()
		service.settle(service.print_kot(kot.name), printed=True)

		with self.assertRaises(frappe.ValidationError):
			kitchen.confirm_printed(kot.name)


class AnAgentLearnsHowToTakePaperFromATill(PrintingTestBase):
	"""`D-414`, `docs/15` §5.9 — the key, the pages and the listening, from the server."""

	def tearDown(self):
		frappe.set_user("Administrator")
		super().tearDown()

	def _as_agent(self):
		frappe.set_user(frappe.db.get_value("POS Print Agent", self.agent, "user"))

	def _settings(self):
		return api.claim(settings=1)["settings"]

	def test_it_gets_a_strong_key_the_same_every_time(self):
		self._as_agent()

		first = self._settings()["token"]

		self.assertGreaterEqual(len(first), 40, "thirty-two random bytes, not eight characters")
		self.assertEqual(self._settings()["token"], first)

	def test_new_keys_for_the_agent_are_a_new_key_for_the_tills(self):
		"""Pairing again revokes the old secret; a till's key goes with it."""
		self._as_agent()
		before = self._settings()["token"]
		frappe.set_user("Administrator")

		pos_print_agent._issue_keys(frappe.get_doc("POS Print Agent", self.agent))

		self._as_agent()
		self.assertNotEqual(self._settings()["token"], before)

	def test_it_takes_paper_from_this_site_only(self):
		from urllib.parse import urlsplit

		from frappe.utils import get_url

		self._as_agent()
		site = urlsplit(get_url())

		self.assertIn(f"{site.scheme}://{site.netloc}", self._settings()["origins"])

	def test_it_hears_its_own_computer_unless_told(self):
		self._as_agent()
		self.assertFalse(self._settings()["listen_on_network"])

		frappe.db.set_value("POS Print Agent", self.agent, "listen_on_network", 1)

		self.assertTrue(self._settings()["listen_on_network"])

	def test_nobody_else_is_told(self):
		with self.assertRaises(frappe.PermissionError):
			self._settings()


class TheAgentSaysWhetherAnythingLeftIt(PrintingTestBase):
	"""`D-414` — the agent says it, and nothing else does (`D-423`)."""

	def tearDown(self):
		frappe.set_user("Administrator")
		super().tearDown()

	def _report(self, **kwargs):
		kot = self._sent_kot()
		job = service.print_kot(kot.name)
		frappe.set_user(frappe.db.get_value("POS Print Agent", self.agent, "user"))
		api.claim()["jobs"]
		api.report(job=job, printed=0, error="x", **kwargs)
		frappe.set_user("Administrator")
		return job

	def test_nothing_sent_goes_to_the_backup_whatever_the_reason(self):
		job = self._report(reason="cosmic_rays", nothing_sent=1)

		self.assertEqual(frappe.db.get_value("POS Print Job", job, "status"), "failed")
		self.assertTrue(frappe.db.exists("POS Print Job", {"retry_of": job}))

	def test_something_sent_is_unconfirmed_even_for_an_unreachable_reason(self):
		job = self._report(reason="unreachable", nothing_sent=0)

		self.assertEqual(frappe.db.get_value("POS Print Job", job, "status"), "unconfirmed")
		self.assertFalse(frappe.db.exists("POS Print Job", {"retry_of": job}))


class TheTillDrawsItsOwnPaper(PrintingTestBase):
	"""`D-415`, `docs/15` §5.1 to §5.3 — paper a direct till asked for goes back to it as HTML."""

	def setUp(self):
		super().setUp()
		frappe.db.set_value(
			"POS Profile", self.profile, {"rpos_print_route": "direct", "rpos_print_agent": self.agent}
		)
		frappe.clear_document_cache("POS Profile", self.profile)
		self.addCleanup(frappe.clear_document_cache, "POS Profile", self.profile)
		frappe.local.response = frappe._dict({"docs": []})

	def tearDown(self):
		frappe.local.request = None
		frappe.set_user("Administrator")
		super().tearDown()

	def _from_the_till(self, profile=None):
		"""Requests from here on carry the till's header, as the till's client sends it."""
		from types import SimpleNamespace
		from urllib.parse import quote

		# `path` too: Frappe 16 reads it while rendering a template.
		headers = {"X-RPOS-Till": quote(profile or self.profile)}
		frappe.local.request = SimpleNamespace(headers=headers, path="/api/method/rpos")

	def _papers(self):
		return frappe.local.response.get("rpos_papers") or []

	def test_a_ticket_goes_back_as_html_and_the_server_draws_nothing(self):
		self._from_the_till()

		with patch.object(service, "html_to_png", side_effect=AssertionError("drawn on the server")):
			kot = self._sent_kot()

		(paper,) = self._papers()
		self.assertIn("<html", paper["html"])
		self.assertEqual(paper["printer"]["ip_address"], "127.0.0.1")
		job = frappe.get_doc("POS Print Job", paper["job"])
		self.assertEqual((job.is_direct, job.status, job.agent), (1, "queued", self.agent))
		self.assertFalse(job.payload, "no bitmap is kept (docs/15 §5.2)")
		self.assertEqual(job.reference_name, kot.name)

	def test_a_test_page_from_the_till_is_the_till_s_to_print(self):
		"""`D-486` — «This device»: the paper proves the road the receipts take."""
		self._from_the_till()

		with patch.object(service, "html_to_png", side_effect=AssertionError("drawn on the server")):
			answer = api.test_print(self.printer)

		self.assertTrue(answer["to_till"])
		self.assertEqual([paper["job"] for paper in self._papers()], [answer["job"]])

	def test_the_device_page_is_for_who_sets_up_devices(self):
		from restaurant_pos.tests.test_order import _make_cashier

		self.assertIn(self.printer, [row.name for row in api.till_printers(self.profile)])
		frappe.set_user(_make_cashier())
		for ask in (lambda: api.till_printers(self.profile), lambda: api.test_print(self.printer)):
			with self.assertRaises(frappe.PermissionError):
				ask()

	def test_the_agent_never_fetches_a_till_s_paper(self):
		self._from_the_till()
		self._sent_kot()
		job = self._papers()[0]["job"]
		frappe.local.request = None

		frappe.set_user(frappe.db.get_value("POS Print Agent", self.agent, "user"))
		self.assertNotIn(job, [row["name"] for row in api.claim()["jobs"]])

	def test_the_agent_s_report_settles_it_as_any_other(self):
		self._from_the_till()
		kot = self._sent_kot()
		job = self._papers()[0]["job"]
		frappe.local.request = None

		frappe.set_user(frappe.db.get_value("POS Print Agent", self.agent, "user"))
		api.report(job=job, printed=1)

		self.assertEqual(frappe.db.get_value("POS Print Job", job, "status"), "printed")
		self.assertEqual(frappe.db.get_value("Kitchen Order Ticket", kot.name, "print_status"), "printed")

	def _failed_with_nothing_sent(self, job):
		frappe.local.request = None
		frappe.set_user(frappe.db.get_value("POS Print Agent", self.agent, "user"))
		api.report(job=job, printed=0, error="cannot reach", reason="unreachable", nothing_sent=1)
		frappe.set_user("Administrator")

	def _backup_out_of_reach(self):
		"""A cable printer on another computer: the server's to send to (`D-416`)."""
		frappe.db.set_value(
			"POS Printer",
			self.backup_printer,
			{
				"connection_type": "windows",
				"windows_printer_name": "Cashier USB",
				"print_agent": _agent("RPOS Test Other Agent"),
			},
		)
		frappe.clear_document_cache("POS Printer", self.backup_printer)
		self.addCleanup(frappe.clear_document_cache, "POS Printer", self.backup_printer)

	def test_a_backup_the_till_reaches_goes_with_the_paper(self):
		"""`D-417` — the till sends it there itself; the server keeps nothing."""
		self._from_the_till()
		self._sent_kot()

		(paper,) = self._papers()
		self.assertEqual(paper["fallback"]["job"], f"{paper['job']}-b")
		self.assertEqual(paper["fallback"]["printer"]["name"], self.backup_printer)
		self.assertIsNone(frappe.cache().get_value(service._paper_key(paper["job"])))

	def test_the_agent_s_failure_report_makes_the_row_the_till_prints_under(self):
		"""No request of its own: the row comes from the report the agent sends anyway."""
		self._from_the_till()
		kot = self._sent_kot()
		(paper,) = self._papers()

		with patch.object(service, "html_to_png", side_effect=AssertionError("drawn on the server")):
			self._failed_with_nothing_sent(paper["job"])

		retry = frappe.get_doc("POS Print Job", paper["fallback"]["job"])
		self.assertEqual(
			(retry.retry_of, retry.printer, retry.agent, retry.is_direct, retry.status),
			(paper["job"], self.backup_printer, self.agent, 1, "queued"),
		)
		self.assertFalse(retry.payload)
		self.assertEqual(frappe.db.get_value("Kitchen Order Ticket", kot.name, "print_status"), "pending")

		frappe.set_user(frappe.db.get_value("POS Print Agent", self.agent, "user"))
		api.report(job=retry.name, printed=1)
		frappe.set_user("Administrator")
		self.assertEqual(frappe.db.get_value("Kitchen Order Ticket", kot.name, "print_status"), "printed")

	def test_a_known_failure_sends_the_till_s_own_paper_to_the_backup(self):
		"""`D-416` — found on the user's printers: the backup got a copy of nothing."""
		self._backup_out_of_reach()
		self._from_the_till()
		kot = self._sent_kot()
		(paper,) = self._papers()

		with patch.object(service, "html_to_png", wraps=service.html_to_png) as drawn:
			self._failed_with_nothing_sent(paper["job"])

		self.assertNotIn("fallback", paper)
		retry = frappe.get_doc("POS Print Job", {"retry_of": paper["job"]})
		self.assertEqual((retry.printer, retry.is_direct, retry.status), (self.backup_printer, 0, "queued"))
		backup = frappe.get_doc("POS Printer", self.backup_printer)
		drawn.assert_called_once_with(paper["html"], width_dots=service.print_dots(backup))
		payload = base64.b64decode(retry.payload)
		self.assertTrue(payload.startswith(b"\x1b@\x1dv0"), "a raster, not an empty copy")
		self.assertEqual(retry.payload_bytes, len(payload))
		self.assertEqual(
			frappe.db.get_value("Kitchen Order Ticket", kot.name, "print_status"),
			"pending",
			"the backup has it: no bell",
		)

	def test_a_paper_no_longer_held_rings_instead_of_sending_nothing(self):
		self._backup_out_of_reach()
		self._from_the_till()
		kot = self._sent_kot()
		job = self._papers()[0]["job"]
		frappe.cache().delete_value(service._paper_key(job))

		self._failed_with_nothing_sent(job)

		self.assertFalse(frappe.db.exists("POS Print Job", {"retry_of": job}))
		self.assertEqual(frappe.db.get_value("Kitchen Order Ticket", kot.name, "print_status"), "failed")

	def test_an_agent_that_did_not_answer_is_unconfirmed_and_rings(self):
		self._from_the_till()
		kot = self._sent_kot()
		job = self._papers()[0]["job"]

		api.not_handed(job=job, error="Failed to fetch")

		self.assertEqual(frappe.db.get_value("POS Print Job", job, "status"), "unconfirmed")
		self.assertEqual(frappe.db.get_value("Kitchen Order Ticket", kot.name, "print_status"), "failed")
		self.assertFalse(frappe.db.exists("POS Print Job", {"retry_of": job}), "never printed again")

	def test_no_report_in_a_minute_is_unconfirmed_never_expired_as_unsent(self):
		"""It went to the agent at once; it may well be on the roll."""
		self._from_the_till()
		self._sent_kot()
		job = self._papers()[0]["job"]
		frappe.local.request = None
		frappe.db.set_value(
			"POS Print Job",
			job,
			"creation",
			add_to_date(now_datetime(), seconds=-(service.SHELF_SECONDS + 10)),
			update_modified=False,
		)

		service.sweep_jobs()

		self.assertEqual(frappe.db.get_value("POS Print Job", job, "status"), "unconfirmed")

	def test_a_printer_on_another_computer_is_drawn_by_the_server(self):
		"""A cable printer is reached only by the agent it is plugged into (`D-402`)."""
		other = _agent("RPOS Test Other Agent")
		frappe.db.set_value(
			"POS Printer",
			self.printer,
			{"connection_type": "windows", "windows_printer_name": "Kitchen USB", "print_agent": other},
		)
		frappe.clear_document_cache("POS Printer", self.printer)
		self.addCleanup(frappe.clear_document_cache, "POS Printer", self.printer)
		self._from_the_till()

		with patch.object(frappe, "enqueue") as queued:
			self._sent_kot()

		self.assertEqual(self._papers(), [])
		self.assertTrue(
			any(call.args[0].endswith("printing.render_and_queue") for call in queued.call_args_list),
			"drawn off the request, as before",
		)

	def test_without_the_till_s_header_nothing_changes(self):
		"""The desk, a worker, a scheduled job: the server draws and queues."""
		kot = self._sent_kot()

		self.assertEqual(self._papers(), [])
		job = service.print_kot(kot.name, force=True)
		self.assertEqual(frappe.db.get_value("POS Print Job", job, "is_direct"), 0)
		self.assertTrue(frappe.db.get_value("POS Print Job", job, "payload"))

	def test_a_terminal_printing_through_the_server_is_unchanged(self):
		frappe.db.set_value("POS Profile", self.profile, "rpos_print_route", "server")
		frappe.clear_document_cache("POS Profile", self.profile)
		self._from_the_till()

		self.assertIsNone(service.requesting_terminal())

	def test_a_drawer_kick_goes_back_as_its_bytes(self):
		frappe.db.set_value("POS Profile", self.profile, "default_printer", self.printer)
		frappe.clear_document_cache("POS Profile", self.profile)
		self._from_the_till()

		service.open_drawer(self.profile, reason="test")

		(paper,) = self._papers()
		self.assertEqual(base64.b64decode(paper["raw"]), service.drawer_kick(2))

	def test_the_till_learns_its_agent_only_once_the_agent_has_a_key(self):
		"""Switched to direct before its agent is 1.2, the till keeps printing via the server."""
		from frappe.utils.password import set_encrypted_password

		from restaurant_pos.api import session

		frappe.db.delete("__Auth", {"doctype": "POS Print Agent", "name": self.agent})
		self.assertEqual(session._printing(self.profile), {"direct": False})
		self.assertFalse(
			pos_print_agent.direct_token(self.agent, create=False), "a till's session makes no key"
		)

		set_encrypted_password("POS Print Agent", self.agent, "k" * 43, "direct_token")
		printing = session._printing(self.profile)
		self.assertEqual((printing["direct"], printing["token"]), (True, "k" * 43))
		self.assertEqual(printing["agent_url"], "http://127.0.0.1:17891")


class TheServerRingsTheAgent(PrintingTestBase):
	"""`D-418` — the agent hears there is paper instead of asking every two seconds."""

	def _rings(self, action):
		with patch.object(frappe, "publish_realtime") as published:
			action()
		return [call for call in published.call_args_list if call.args and call.args[0] == "rpos_print_jobs"]

	def test_a_queued_job_rings_its_agent_s_user_once_committed(self):
		kot = self._sent_kot()

		(ring,) = self._rings(lambda: service.print_kot(kot.name, force=True))

		self.assertEqual(ring.kwargs["user"], frappe.db.get_value("POS Print Agent", self.agent, "user"))
		self.assertTrue(ring.kwargs["after_commit"], "before the commit the agent asks too soon")

	def test_a_backup_copy_rings_too(self):
		"""Every path passes the job's own insert: none has to remember."""
		kot = self._sent_kot()
		job = service.print_kot(kot.name, force=True)

		rings = self._rings(
			lambda: service.settle(job, printed=False, reason="unreachable", nothing_sent=True)
		)

		self.assertTrue(frappe.db.exists("POS Print Job", {"retry_of": job}))
		self.assertEqual(len(rings), 1)

	def test_a_till_s_own_paper_rings_nothing(self):
		frappe.db.set_value(
			"POS Profile", self.profile, {"rpos_print_route": "direct", "rpos_print_agent": self.agent}
		)
		frappe.clear_document_cache("POS Profile", self.profile)
		self.addCleanup(frappe.clear_document_cache, "POS Profile", self.profile)
		self.addCleanup(setattr, frappe.local, "request", None)
		frappe.local.response = frappe._dict({"docs": []})
		from types import SimpleNamespace
		from urllib.parse import quote

		frappe.local.request = SimpleNamespace(
			headers={"X-RPOS-Till": quote(self.profile)}, path="/api/method/rpos"
		)

		self.assertEqual(self._rings(self._sent_kot), [])
		self.assertTrue(frappe.local.response.get("rpos_papers"), "it went to the till")

	def test_the_minute_s_ask_carries_the_settings_in_one_answer(self):
		"""One request a minute, not a claim and a settings call (`D-418`)."""
		kot = self._sent_kot()
		job = service.print_kot(kot.name, force=True)
		frappe.set_user(frappe.db.get_value("POS Print Agent", self.agent, "user"))
		self.addCleanup(frappe.set_user, "Administrator")

		answer = api.claim(version="1.4.0", settings=1)

		self.assertEqual([row["name"] for row in answer["jobs"]], [job])
		self.assertEqual(answer["settings"], api._settings_for(self.agent))
		self.assertNotIn("settings", api.claim(), "not asked, not sent: the agent asks once a minute")

	def test_the_agent_learns_where_to_listen(self):
		frappe.set_user(frappe.db.get_value("POS Print Agent", self.agent, "user"))
		self.addCleanup(frappe.set_user, "Administrator")

		self.assertEqual(
			api.claim(settings=1)["settings"]["socket"], {"site": frappe.local.site, "port": None}
		)

		# Set and put back by hand: `patch.object` on `frappe.local` deletes the
		# attribute on the way out, and Frappe reads it on every request after.
		self.addCleanup(setattr, frappe.local, "dev_server", getattr(frappe.local, "dev_server", False))
		frappe.local.dev_server = True
		port = api.claim(settings=1)["settings"]["socket"]["port"]
		self.assertEqual(port, frappe.conf.socketio_port, "a bench's notices are on their own port")


class APrinterHasAnAgent(PrintingTestBase):
	"""`D-419`, `D-486` — chosen for a printer on a cable, filled in for one on the network."""

	def _without_agent(self, **values):
		printer = frappe.copy_doc(frappe.get_doc("POS Printer", self.printer))
		printer.update({"title": "RPOS Test Printer With No Agent", "print_agent": None, **values})
		return printer

	def test_a_printer_on_a_cable_is_not_saved_without_its_agent(self):
		with self.assertRaisesRegex(frappe.ValidationError, "print agent on the computer"):
			self._without_agent(connection_type="windows", windows_printer_name="SEWOO").insert(
				ignore_permissions=True
			)

	def test_a_network_printer_takes_the_branch_s_agent(self):
		printer = self._without_agent().insert(ignore_permissions=True)

		self.assertEqual(
			frappe.db.get_value("POS Print Agent", printer.print_agent, "branch"), printer.branch
		)

	def test_a_ticket_for_a_printer_saved_before_the_rule_rings_the_bell(self):
		"""Drawn in a worker, the error reached nobody: the ticket stayed pending, no bell."""
		kot = self._sent_kot()
		frappe.db.set_value("POS Printer", self.printer, "print_agent", None)

		with self.assertRaises(frappe.ValidationError):
			service.queue(
				printer=self.printer,
				branch=BRANCH,
				job_type="kot",
				rendered=service.Rendered(payload=b"x", width_dots=0, height_dots=0),
				reference_doctype="Kitchen Order Ticket",
				reference_name=kot.name,
			)

		self.assertEqual(frappe.db.get_value("Kitchen Order Ticket", kot.name, "print_status"), "failed")


class AnAgentIsSeenWithoutAWriteEveryPoll(PrintingTestBase):
	"""`docs/15` §2 — the heartbeat was a third of every database write."""

	def tearDown(self):
		frappe.set_user("Administrator")
		super().tearDown()

	def test_a_poll_within_the_minute_writes_nothing(self):
		agent = frappe.get_doc("POS Print Agent", self.agent)
		agent.seen(version="1.1.0", host="till")
		first = frappe.db.get_value("POS Print Agent", self.agent, "last_seen")

		frappe.get_doc("POS Print Agent", self.agent).seen(version="1.1.0", host="till")

		self.assertEqual(frappe.db.get_value("POS Print Agent", self.agent, "last_seen"), first)

	def test_an_old_heartbeat_is_written_again(self):
		frappe.db.set_value(
			"POS Print Agent",
			self.agent,
			"last_seen",
			add_to_date(now_datetime(), seconds=-(pos_print_agent.SEEN_EVERY_SECONDS + 5)),
		)
		before = frappe.db.get_value("POS Print Agent", self.agent, "last_seen")

		frappe.get_doc("POS Print Agent", self.agent).seen()

		self.assertGreater(frappe.db.get_value("POS Print Agent", self.agent, "last_seen"), before)

	def test_a_new_version_is_written_at_once(self):
		agent = frappe.get_doc("POS Print Agent", self.agent)
		agent.seen(version="1.1.0", host="till")

		frappe.get_doc("POS Print Agent", self.agent).seen(version="1.2.0", host="till")

		self.assertEqual(frappe.db.get_value("POS Print Agent", self.agent, "agent_version"), "1.2.0")


class TheOrderScreenFollowsWhatIsPrinting(PrintingTestBase):
	"""`D-211` — the screen checks back while a ticket is on its way, and stops.

	What did *not* print is the bell's to say now (`D-298`), not the bill's.
	"""

	def test_a_ticket_on_its_way_is_counted(self):
		kot = self._sent_kot()
		service.print_kot(kot.name)

		self.assertEqual(order_api.get_order(kot.restaurant_order)["tickets_printing"], 1)

	def test_a_printed_ticket_is_not(self):
		kot = self._sent_kot()
		service.settle(service.print_kot(kot.name), printed=True)

		self.assertEqual(order_api.get_order(kot.restaurant_order)["tickets_printing"], 0)


class TheBellSaysWhatDidNotPrint(PrintingTestBase):
	"""`D-298` — one bell for the branch instead of a banner per ticket on the bill.

	Simphony's flashing Alerts button: what did not reach the kitchen, the
	station it was for, and a way to answer for it.
	"""

	def setUp(self):
		super().setUp()
		# No backup: with one, a failed ticket is still on its way (`D-211`).
		frappe.db.set_value("POS Printer", self.printer, "fallback_printer", None)

	def _failed(self):
		kot = self._sent_kot()
		service.settle(service.print_kot(kot.name), printed=False, error="Out of paper")
		return kot

	def _alert(self, kot) -> dict:
		return next(row for row in kitchen.print_alerts(BRANCH, 50) if row["kot_name"] == kot.name)

	def test_a_ticket_that_did_not_print_is_named_with_its_station(self):
		kot = self._failed()

		alert = self._alert(kot)

		title, title_ar = frappe.db.get_value("Production Center", self.grill, ["title", "title_ar"])
		self.assertEqual((alert["station"], alert["station_ar"]), (title, title_ar or title))
		self.assertEqual(alert["state"], "failed")
		self.assertEqual(alert["restaurant_order"], kot.restaurant_order)

	def test_a_ticket_that_never_got_a_print_job_is_listed_too(self):
		"""The user's site: the badge said one and the list showed nothing to act on.

		A ticket that fails before any job is made — no printer anywhere, or a
		template that will not render — was counted off the ticket and listed
		off the jobs, so the two disagreed.
		"""
		kot = self._sent_kot()
		with patch.object(service, "print_document", side_effect=RuntimeError("no renderer")):
			service.print_kot(kot.name)

		self.assertEqual(self._alert(kot)["state"], "failed")

	def test_an_item_no_station_takes_prints_nowhere(self):
		"""`D-396` — not on the cashier's printer either, and no alert: nothing failed."""
		frappe.db.set_value("POS Profile", self.profile, "default_printer", self.printer)
		order = self._order()
		row = orders.add_item(order, item=ITEM, qty=1)
		row.production_center = None
		order.save(ignore_permissions=True)

		with patch.object(service, "enqueue_print") as queued:
			kitchen.send_to_kitchen(order)

		queued.assert_not_called()

	def test_a_station_without_a_printer_does_not_borrow_the_cashiers(self):
		"""`D-396` — a ticket comes out of its station's printer or none."""
		frappe.db.set_value("POS Profile", self.profile, "default_printer", self.printer)
		own = frappe.db.get_value("Production Center", self.grill, "printer")
		frappe.db.set_value("Production Center", self.grill, "printer", None)
		try:
			self.assertIsNone(service.kot_printer(self.grill, self.profile))
		finally:
			frappe.db.set_value("Production Center", self.grill, "printer", own)

	def test_the_newest_is_first(self):
		older = self._failed()
		newer = self._failed()

		names = [row["kot_name"] for row in kitchen.print_alerts(BRANCH, 50)]

		self.assertLess(names.index(newer.name), names.index(older.name))

	def test_told_by_hand_the_copy_nobody_took_never_prints(self):
		"""`D-412` — the kitchen has it by word of mouth; the waiting copy coming
		out when the agent is back would be made a second time."""
		kot = self._sent_kot()
		job = service.print_kot(kot.name)
		service.mark_kot_failed(kot.name)

		kitchen.mark_kitchen_told(kot.name)

		self.assertEqual(frappe.db.get_value("POS Print Job", job, "status"), "cancelled")

	def test_told_by_hand_it_stays_on_the_list_with_who_answered(self):
		"""Recorded, not hidden: the paper never came, and the list says who answered for it."""
		kot = self._failed()

		kitchen.mark_kitchen_told(kot.name)

		self.assertEqual(self._alert(kot)["state"], "told")
		self.assertEqual(frappe.db.get_value("Kitchen Order Ticket", kot.name, "print_status"), "failed")
		self.assertEqual(
			frappe.db.get_value("Kitchen Order Ticket", kot.name, "kitchen_told_by"), frappe.session.user
		)
		self.assertTrue(
			frappe.db.exists(
				"POS Order Activity", {"restaurant_order": kot.restaurant_order, "action": "kitchen_told"}
			)
		)

	def test_a_ticket_that_printed_cannot_be_told(self):
		kot = self._sent_kot()
		service.settle(service.print_kot(kot.name), printed=True)

		with self.assertRaises(frappe.ValidationError):
			kitchen.mark_kitchen_told(kot.name)

	def test_a_reprint_asks_the_question_again(self):
		"""If the next try fails too, the bell says so rather than keep the earlier answer."""
		kot = self._failed()
		kitchen.mark_kitchen_told(kot.name)

		kitchen.reprint(kot.name)

		self.assertIsNone(frappe.db.get_value("Kitchen Order Ticket", kot.name, "kitchen_told_by"))
		self.assertEqual(self._alert(kot)["state"], "printing")

	def test_a_ticket_reprinted_onto_paper_says_so(self):
		kot = self._failed()
		frappe.db.set_value("Kitchen Order Ticket", kot.name, "print_status", "printed")

		self.assertEqual(self._alert(kot)["state"], "printed")

	def test_twenty_at_a_time_and_the_next_page_is_asked_for(self):
		"""The user's rule, with a page of two so the test does not make twenty-one bills.

		The size is the settings' (`D-301`); patched here, so the test owns it.
		Paged through the bell's feed, which pages announcements alongside (`D-303`).
		"""
		from restaurant_pos.utils import bell

		first, second, third = self._failed(), self._failed(), self._failed()

		with patch.object(kitchen, "alerts_per_page", return_value=2):
			page = bell.feed(BRANCH, "nobody@example.com", pos_profile=self.profile)
			after = bell.feed(BRANCH, "nobody@example.com", start=2, pos_profile=self.profile)

		self.assertEqual([row["key"] for row in page["items"]], [third.name, second.name])
		self.assertTrue(page["more"])
		self.assertEqual(after["items"][0]["key"], first.name)


class TestTheShippedTemplates(RPOSTestCase):
	"""They are the thing a customer is handed, and they render on the server."""

	def test_every_shipped_template_is_installed(self):
		for template_type in print_templates.SOURCES:
			for paper_width in print_templates.ROOT_PX:
				self.assertTrue(
					frappe.db.exists(
						"POS Print Template",
						{"template_type": template_type, "paper_width": paper_width, "is_default": 1},
					),
					f"{template_type} {paper_width} is missing",
				)

	def test_an_untouched_template_takes_a_correction(self):
		"""A fix to a shipped template must reach sites that already have it.

		The first real receipt printed the currency into the total. Without this,
		the repair would have reached new installations only, and every site that
		migrated before it would have kept the bug for good.
		"""
		title = "Customer Receipt 80mm"
		frappe.db.set_value(
			"POS Print Template", title, "template_html", "<html>stale</html>", update_modified=False
		)

		print_templates.create_default_templates()

		self.assertNotEqual(
			frappe.db.get_value("POS Print Template", title, "template_html"), "<html>stale</html>"
		)

	def test_a_template_somebody_edited_is_never_overwritten(self):
		"""A restaurant's own receipt design is theirs."""
		title = "Bill Preview 80mm"
		mine = "<html><body>my own receipt</body></html>"

		doc = frappe.get_doc("POS Print Template", title)
		doc.template_html = mine
		doc.save(ignore_permissions=True)

		print_templates.create_default_templates()

		self.assertEqual(frappe.db.get_value("POS Print Template", title, "template_html"), mine)


class TestTheCustomerReceipt(PaymentTestBase):
	"""Built on the payment base, because a receipt needs a real invoice.

	A Sales Invoice needs a fiscal year, a warehouse and a default customer that
	only `PaymentTestBase` arranges — and a receipt rendered from a hand-made
	dict would prove nothing about the one a customer is handed.
	"""

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.agent = _agent("RPOS Test Agent")
		cls.printer = _printer("RPOS Test Printer", agent=cls.agent)
		frappe.db.commit()

	def setUp(self):
		super().setUp()
		frappe.db.set_value("POS Printer", self.printer, "print_agent", self.agent)
		frappe.db.delete("POS Print Job", {"agent": self.agent})

	def test_a_paid_order_queues_a_receipt_on_the_cashier_s_printer(self):
		"""FR-7.5 — it goes with the payment, not with a button."""
		frappe.db.set_value("POS Profile", self.profile, "default_printer", self.printer)
		result = self._pay(self._payable_order())

		# `process_payment` enqueues rather than renders, so this calls what the
		# worker would call — covering the render itself, not the intent to.
		job = service.print_receipt(result["sales_invoice"], order_name=result["order_name"])

		self.assertIsNotNone(job)
		doc = frappe.get_doc("POS Print Job", job)
		self.assertEqual(doc.job_type, "customer_receipt")
		self.assertEqual(doc.printer, self.printer)
		self.assertEqual(doc.reference_name, result["sales_invoice"])
		self.assertGreater(doc.payload_bytes, 0)

	def test_a_terminal_with_no_printer_queues_nothing_and_does_not_raise(self):
		"""The money has already moved; a printer cannot undo that."""
		frappe.db.set_value("POS Profile", self.profile, "default_printer", None)
		result = self._pay(self._payable_order())

		self.assertIsNone(service.print_receipt(result["sales_invoice"], order_name=result["order_name"]))

	def _printed_template(self, receipt_template: str | None) -> str:
		frappe.db.set_value(
			"POS Profile",
			self.profile,
			{"default_printer": self.printer, "receipt_template": receipt_template},
		)
		self.addCleanup(frappe.db.set_value, "POS Profile", self.profile, "receipt_template", None)
		result = self._pay(self._payable_order())

		with patch.object(service, "render_html", wraps=service.render_html) as render:
			job = service.print_receipt(result["sales_invoice"], order_name=result["order_name"])

		self.assertIsNotNone(job)
		return render.call_args.args[0]

	def test_the_template_chosen_on_the_terminal_is_what_prints(self):
		"""D-214 — and sent as it is: a design for other paper is the restaurant's
		to judge on the roll, not something refused here."""
		paper = frappe.db.get_value("POS Printer", self.printer, "paper_width")
		other_paper = frappe.db.get_value(
			"POS Print Template",
			{"template_type": "customer_receipt", "paper_width": ["!=", paper]},
			"name",
		)

		self.assertEqual(self._printed_template(other_paper), other_paper)

	def test_a_terminal_that_chose_nothing_prints_the_resolved_receipt(self):
		paper = frappe.db.get_value("POS Printer", self.printer, "paper_width")

		self.assertEqual(
			self._printed_template(None),
			service.resolve_template("customer_receipt", paper_width=paper, branch=BRANCH),
		)


class TestTheFinancialReportOnPaper(PaymentTestBase):
	"""`D-219` — the X and Z reports, on the terminal's printer.

	Built on the payment base for a real sale in the drawer: a report printed
	over a drawer that took nothing proves the template renders, and nothing
	about the figures a manager reads off it.
	"""

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.agent = _agent("RPOS Test Agent")
		cls.printer = _printer("RPOS Test Printer", agent=cls.agent)
		frappe.db.commit()

	def setUp(self):
		super().setUp()
		frappe.db.set_value("POS Printer", self.printer, {"print_agent": self.agent, "is_active": 1})
		frappe.db.set_value("POS Profile", self.profile, "default_printer", self.printer)
		frappe.db.delete("POS Print Job", {"agent": self.agent})

	def _till(self) -> str:
		from restaurant_pos.utils import shift as shift_service

		return shift_service.selling_till(self.profile).name

	def _printed(self, entry: str):
		with (
			patch.object(service, "render_html", wraps=service.render_html) as render,
			patch.object(service, "html_to_png", wraps=service.html_to_png) as png,
		):
			job = service.print_shift_report(pos_profile=self.profile, opening_entry=entry)

		self.assertIsNotNone(job)
		self.assertEqual(frappe.db.get_value("POS Print Job", job, "job_type"), "shift_report")
		return render.call_args.args[1], png.call_args.args[0]

	def test_the_desk_preview_draws_the_financial_report(self):
		"""The template preview rendered the report's pre-D-219 context and failed on 'company'."""
		from restaurant_pos.api import printing as printing_api

		self._pay(self._payable_order())
		template = frappe.db.get_value(
			"POS Print Template", {"template_type": "shift_report", "is_default": 1}, "name"
		)

		result = printing_api.preview_template(template)

		self.assertTrue(result["image"].startswith("data:image/png;base64,"))

	def test_an_open_drawer_prints_an_x_report_of_what_it_took(self):
		self._pay(self._payable_order())

		context, html = self._printed(self._till())

		self.assertEqual(context["kind"], "X")
		self.assertIn(f"{context['report']['sales']:.2f}", html)
		# Nobody has counted a drawer that is still open.
		self.assertIsNone(context["drawers"][0]["counted"])

	def test_it_says_how_the_expected_figure_was_reached(self):
		"""`D-449` — cash put in and a card sold were in the figure and nowhere on the paper."""
		from restaurant_pos.utils import cash_movement

		self._pay(self._payable_order())
		entry = self._till()
		cash_movement.record(self.profile, direction="in", amount=37, reason="RPOS change")

		context, html = self._printed(entry)

		made_of = context["made_of"]
		self.assertAlmostEqual(
			made_of["opening"]
			+ made_of["taken"]
			- made_of["refunded"]
			+ made_of["cards_sold"]
			+ made_of["moved_in"]
			- made_of["moved_out"],
			context["drawers"][0]["expected"],
			places=2,
		)
		self.assertIn("+37.00", html)
		self.assertIn("RPOS change", html)

	def test_a_closed_drawer_prints_z(self):
		"""X or Z is read from the drawer, never passed — a final report over a
		drawer still taking money is not final."""
		entry = self._till()
		frappe.db.set_value("POS Opening Entry", entry, "status", "Closed")
		self.addCleanup(frappe.db.set_value, "POS Opening Entry", entry, "status", "Open")

		context, _ = self._printed(entry)

		self.assertEqual(context["kind"], "Z")

	def test_it_is_read_on_a_screen_with_no_printer_and_the_same_figures(self):
		"""`D-506` — for an office: nothing queued, nothing outside the page, nothing typed run."""
		from restaurant_pos.api import shift as shift_api
		from restaurant_pos.utils import cash_movement

		self._pay(self._payable_order())
		entry = self._till()
		cash_movement.record(self.profile, direction="in", amount=37, reason="<script>x</script>")
		frappe.db.set_value("POS Profile", self.profile, "default_printer", None)
		logo = pathlib.Path(frappe.get_site_path("public", "files", "rpos-test-logo.png")).resolve()
		logo.write_bytes(b"logo")
		self.addCleanup(logo.unlink)

		jobs = frappe.db.count("POS Print Job")
		company = frappe.db.get_value("POS Profile", self.profile, "company")
		had = frappe.db.get_value("Company", company, "company_logo")
		self.addCleanup(frappe.clear_document_cache, "Company", company)
		self.addCleanup(frappe.db.set_value, "Company", company, "company_logo", had)
		frappe.db.set_value("Company", company, "company_logo", "/files/rpos-test-logo.png")
		frappe.clear_document_cache("Company", company)
		page = shift_api.view_till_report(entry)

		self.assertEqual(frappe.db.count("POS Print Job"), jobs)
		sales = service.shift_report_context(pos_profile=self.profile, opening_entry=entry)["report"]["sales"]
		self.assertIn(f"{sales:.2f}", page["html"])
		self.assertIn("+37.00", page["html"])
		self.assertNotIn("<script", page["html"])
		self.assertIn("data:image/png;base64,", page["html"])
		self.assertNotIn("file://", page["html"])
		self.assertIn(self.profile, page["title"])

	def test_a_logo_is_inside_the_page_where_a_site_is_served_from(self):
		"""Its path is relative there, and a company with a logo printed nothing at all."""
		logo = pathlib.Path(frappe.get_site_path("public", "files", "rpos-test-logo.png")).resolve()
		logo.write_bytes(b"logo")
		self.addCleanup(logo.unlink)
		relative = os.path.relpath(frappe.get_site_path())
		with patch.object(frappe.local, "site_path", relative):
			found = service.logo_url(frappe._dict(company_logo="/files/rpos-test-logo.png"))
		self.assertEqual(found, "data:image/png;base64," + base64.b64encode(b"logo").decode())

	def test_only_who_reads_the_report_sees_it(self):
		from restaurant_pos.api import shift as shift_api

		with (
			patch.object(shift_api.reporting, "may_read", return_value=False),
			self.assertRaises(frappe.PermissionError),
		):
			shift_api.view_till_report(self._till())

	def test_the_button_is_refused_on_a_terminal_with_no_printer(self):
		"""`D-148` — refused before promising: the paper comes out behind the cashier."""
		from restaurant_pos.api import shift as shift_api

		frappe.db.set_value("POS Profile", self.profile, "default_printer", None)

		with patch.object(service, "enqueue_print") as queued, self.assertRaises(frappe.ValidationError):
			shift_api.print_till_report(self._till())

		queued.assert_not_called()

	def test_the_button_queues_the_drawer_s_report(self):
		from restaurant_pos.api import shift as shift_api

		entry = self._till()
		with patch.object(service, "enqueue_print") as queued:
			shift_api.print_till_report(entry)

		queued.assert_called_once_with("print_shift_report", pos_profile=self.profile, opening_entry=entry)


class TestTheQueueDoesNotGrowForever(PrintingTestBase):
	def test_an_old_finished_job_loses_its_bytes_but_keeps_its_row(self):
		"""D-085 — history is worth keeping; a week-old bitmap is not."""
		kot = self._sent_kot()
		job = service.print_kot(kot.name)
		service.settle(job, printed=True)

		frappe.db.set_value(
			"POS Print Job",
			job,
			"creation",
			add_to_date(now_datetime(), days=-(service.PAYLOAD_DAYS + 1)),
			update_modified=False,
		)

		service.prune_jobs()

		self.assertTrue(frappe.db.exists("POS Print Job", job))
		self.assertFalse(frappe.db.get_value("POS Print Job", job, "payload"))
		self.assertEqual(frappe.db.get_value("POS Print Job", job, "status"), "printed")

	def test_a_job_still_waiting_keeps_its_bytes(self):
		"""Pruning must never empty something that has not printed yet."""
		kot = self._sent_kot()
		job = service.print_kot(kot.name)

		frappe.db.set_value(
			"POS Print Job",
			job,
			"creation",
			add_to_date(now_datetime(), days=-(service.JOB_DAYS + 1)),
			update_modified=False,
		)

		service.prune_jobs()

		self.assertTrue(frappe.db.get_value("POS Print Job", job, "payload"))


class TestTheCashDrawer(PrintingTestBase):
	"""D-093 — the drawer is a printer command, not a device of its own."""

	def setUp(self):
		super().setUp()
		frappe.db.set_value("POS Profile", self.profile, "default_printer", self.printer)

	def test_the_kick_is_five_bytes_of_esc_p(self):
		self.assertEqual(
			service.drawer_kick(2),
			b"\x1bp" + bytes([0, service.DRAWER_ON, service.DRAWER_OFF]),
		)

	def test_pin_five_is_a_different_pulse(self):
		"""A drawer on the wrong pin never opens and says nothing."""
		self.assertNotEqual(service.drawer_kick(2), service.drawer_kick(5))
		self.assertEqual(service.drawer_kick(5)[2], 1)

	def test_opening_it_queues_a_job_for_the_cashier_printer(self):
		job = service.open_drawer(self.profile, reason="test")

		self.assertIsNotNone(job)
		doc = frappe.get_doc("POS Print Job", job)
		self.assertEqual(doc.job_type, "drawer")
		self.assertEqual(doc.printer, self.printer)
		self.assertEqual(base64.b64decode(doc.payload), service.drawer_kick(2))

	def test_the_agent_needs_to_know_nothing_about_drawers(self):
		"""It is bytes on the same queue, claimed like any other job.

		This is the whole reason the drawer needed no agent change: had it been
		a new command the agent had to understand, every restaurant would have
		had to update the program on its machine to get one.
		"""
		service.open_drawer(self.profile, reason="test")
		frappe.set_user(frappe.db.get_value("POS Print Agent", self.agent, "user"))
		try:
			claimed = [row for row in api.claim()["jobs"] if row["job_type"] == "drawer"]
		finally:
			frappe.set_user("Administrator")

		self.assertTrue(claimed)
		self.assertEqual(base64.b64decode(claimed[0]["payload"]), service.drawer_kick(2))

	def test_a_drawer_that_did_not_open_is_never_sent_to_the_backup(self):
		"""`D-428` — the backup's drawer is another counter's: opened there, with nobody at it."""
		job = service.open_drawer(self.profile, reason="test")
		self.assertTrue(
			frappe.db.get_value("POS Printer", self.printer, "fallback_printer"), "a backup exists"
		)

		service.settle(job, printed=False, error="cannot reach", reason="unreachable", nothing_sent=True)

		self.assertFalse(frappe.db.exists("POS Print Job", {"retry_of": job}))
		self.assertIsNone(service.backup_printer(self.printer, "drawer"), "nor named to a direct till")
		self.assertEqual(service.backup_printer(self.printer, "kot"), self.backup_printer)

	def test_a_terminal_with_no_printer_does_not_raise(self):
		"""It is called from taking money; it must never stop that."""
		frappe.db.set_value("POS Profile", self.profile, "default_printer", None)

		self.assertIsNone(service.open_drawer(self.profile, reason="test"))


class TestTheTestPage(PrintingTestBase):
	def test_it_queues_a_job_for_the_printer(self):
		result = api.test_print(printer=self.printer)
		doc = frappe.get_doc("POS Print Job", result["job"])

		self.assertEqual(doc.job_type, "test")
		self.assertEqual(doc.printer, self.printer)
		self.assertGreater(doc.payload_bytes, 0)

	def test_it_does_not_depend_on_a_template(self):
		"""It is what tells a printer fault from a template fault.

		If a receipt prints wrong, the test page has to be the fixed thing to
		compare against — so it must not be editable alongside the receipt.
		"""
		self.assertFalse(frappe.db.exists("POS Print Template", {"template_type": "test"}))


class TestAskingForThePaperAgain(ReturnTestBase):
	"""Reprinting a receipt — a sale's, and a refund's (`FR-7.5`, `D-143`).

	The cashier could reprint a *kitchen ticket* and nothing else: the receipt
	the customer actually holds had no way back to paper, for a sale or for a
	return. A till that cannot reprint sends the customer to the office.

	One endpoint answers both, so these tests hold it to the harder half: a
	credit note is on no order — it reverses one — and it still has to find the
	printer it belongs to.
	"""

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		# A reprint now refuses a terminal with no printer (`D-148`), which is the
		# right refusal and makes a printer part of the arrangement here — these
		# tests are about what reaches the queue, not about a shop with no
		# hardware. That case has a test of its own below.
		cls.agent = _agent("RPOS Test Agent")
		cls.printer = _printer("RPOS Test Printer", agent=cls.agent)
		frappe.db.commit()

	def setUp(self):
		super().setUp()
		frappe.db.set_value("POS Profile", self.profile, "default_printer", self.printer)

	def _refund(self, order) -> str:
		result = service_returns.create_return(
			order, items=[{"row": self._row(order), "qty": 1}], reason_code=RETURN_REASON
		)
		return result["credit_note"]

	def test_a_sale_goes_back_on_the_printer(self):
		order = self._paid()

		with patch("restaurant_pos.api.printing.service.enqueue_print") as queued:
			result = api.reprint_receipt(order.sales_invoice)

		queued.assert_called_once_with(
			"print_receipt", invoice_name=order.sales_invoice, order_name=order.name
		)
		self.assertTrue(result["queued"])

	def test_a_refund_finds_the_bill_it_reverses(self):
		"""The credit note is linked to no order; `return_against` is the way home."""
		order = self._paid()
		credit = self._refund(order)

		with patch("restaurant_pos.api.printing.service.enqueue_print") as queued:
			api.reprint_receipt(credit)

		queued.assert_called_once_with("print_receipt", invoice_name=credit, order_name=order.name)

	def test_it_is_audited(self):
		"""08 §5 — paper handed out twice is a thing somebody may have to explain."""
		order = self._paid()
		credit = self._refund(order)

		with patch("restaurant_pos.api.printing.service.enqueue_print"):
			api.reprint_receipt(credit)

		entries = frappe.get_all(
			"POS Audit Log",
			filters={"restaurant_order": order.name, "action_type": "reprint_receipt"},
			fields=["details"],
		)
		details = [frappe.parse_json(row.details) for row in entries]
		self.assertIn({"sales_invoice": credit, "is_return": 1}, details)

	def test_the_same_request_twice_prints_once(self):
		"""09 §8 — a queued reprint replayed after an outage is not two receipts."""
		order = self._paid()

		# A fresh id every run: the sync entry outlives the test that wrote it,
		# so a fixed one would be "already handled" from the second run onwards
		# and this test would pass without ever calling the endpoint.
		queue_id = frappe.generate_hash(length=12)

		with patch("restaurant_pos.api.printing.service.enqueue_print") as queued:
			first = api.reprint_receipt(order.sales_invoice, queue_id=queue_id)
			again = api.reprint_receipt(order.sales_invoice, queue_id=queue_id)

		queued.assert_called_once()
		self.assertEqual(again["invoice"], first["invoice"])
		# The replay says so, rather than pretending to be a fresh print.
		self.assertTrue(again["already_processed"])

	def test_an_invoice_nobody_here_issued_is_refused_by_name(self):
		"""And with a sentence — never a bare framework error (`CLAUDE.md` §5.4)."""
		with self.assertRaises(frappe.ValidationError) as caught:
			api.reprint_receipt("ACC-SINV-NOT-A-THING")

		self.assertIn("ACC-SINV-NOT-A-THING", str(caught.exception))

	def test_a_terminal_with_no_printer_says_so_instead_of_promising(self):
		"""`D-148` — found by pressing the button on a live till.

		The render happens off the request, and `print_receipt` gives up quietly
		when there is no printer — deliberately, because it is also called from
		taking money and a printer must never undo a payment. So the reprint
		endpoint queued a job that produced nothing and the screen said "sent to
		the printer": a confirmation for an event that did not happen, which is
		the one report this product refuses to give (`D-074`).
		"""
		order = self._paid()
		frappe.db.set_value("POS Profile", self.profile, "default_printer", None)

		with patch("restaurant_pos.api.printing.service.enqueue_print") as queued:
			with self.assertRaises(frappe.ValidationError):
				api.reprint_receipt(order.sales_invoice)

		queued.assert_not_called()

	def _receipt_job(self, order, status, **values) -> str:
		job = service.queue(
			printer=self.printer,
			branch=order.branch,
			job_type="customer_receipt",
			rendered=service.Rendered(payload=b"x", width_dots=0, height_dots=0),
			reference_doctype=SALE,
			reference_name=order.sales_invoice,
		)
		frappe.db.set_value("POS Print Job", job, {"status": status, **values})
		return job

	def _in_the_bell(self, order, till=None):
		rows = service.receipt_alerts(till or self.profile, 50)
		return [row for row in rows if row["invoice"] == order.sales_invoice]

	def test_a_receipt_that_did_not_print_is_in_this_till_s_bell_until_it_does(self):
		"""`D-487` — the user looked in the bell for it, and it was empty."""
		from restaurant_pos.utils import bell

		order = self._paid()
		self._receipt_job(order, "failed", creation="2026-01-01 10:00:00")

		(row,) = self._in_the_bell(order)
		self.assertEqual((row["state"], row["unconfirmed"]), ("failed", False))
		self.assertEqual(self._in_the_bell(order, till="another till"), [])
		feed = bell.feed(order.branch, "nobody@example.com", pos_profile=self.profile)
		self.assertTrue(any(item["key"] == row["key"] for item in feed["items"]))

		self._receipt_job(order, "printed", creation="2026-01-01 10:01:00")
		(after,) = self._in_the_bell(order)
		self.assertEqual((after["state"], after["key"]), ("printed", row["key"]))

		self._receipt_job(order, "unconfirmed", creation="2026-01-01 10:02:00")
		(again,) = self._in_the_bell(order)
		self.assertEqual((again["state"], again["unconfirmed"]), ("failed", True))
		self.assertNotEqual(again["key"], row["key"], "news again, though the first was read")

	def test_a_receipt_the_backup_took_is_not_in_the_bell(self):
		order = self._paid()
		first = self._receipt_job(order, "failed", creation="2026-01-01 10:00:00")
		self._receipt_job(order, "printed", retry_of=first, creation="2026-01-01 10:00:01")

		self.assertEqual(self._in_the_bell(order), [])

	def test_a_receipt_that_never_came_out_needs_no_right(self):
		"""`D-486` — a second paper is a permission; the first one is the guest's."""
		from restaurant_pos.tests.test_order import _make_cashier

		order = self._paid()
		cashier = _make_cashier()
		job = service.queue(
			printer=self.printer,
			branch=order.branch,
			job_type="customer_receipt",
			rendered=service.Rendered(payload=b"x", width_dots=0, height_dots=0),
			reference_doctype=SALE,
			reference_name=order.sales_invoice,
		)

		self.addCleanup(frappe.set_user, "Administrator")
		with patch("restaurant_pos.api.printing.service.enqueue_print") as queued:
			with patch("restaurant_pos.api.printing.assert_permission", side_effect=frappe.PermissionError):
				frappe.set_user(cashier)
				with self.assertRaises(frappe.PermissionError):
					api.reprint_receipt(order.sales_invoice)
				frappe.db.set_value("POS Print Job", job, "status", "failed")
				api.reprint_receipt(order.sales_invoice)

		queued.assert_called_once()

	def test_a_cashier_without_the_right_gets_nothing(self):
		order = self._paid()
		frappe.db.set_value("POS Permission Set", "POS Cashier", "can_reprint_receipt", 0)
		cashier = _make_cashier()

		frappe.set_user(cashier)
		frappe.local.rpos_permission_cache = {}
		try:
			with patch("restaurant_pos.api.printing.service.enqueue_print") as queued:
				with self.assertRaises(frappe.PermissionError):
					api.reprint_receipt(order.sales_invoice)

			queued.assert_not_called()
		finally:
			frappe.set_user("Administrator")
			frappe.local.rpos_permission_cache = {}
			frappe.db.set_value("POS Permission Set", "POS Cashier", "can_reprint_receipt", 1)


class TheBellIsSetPerTerminal(RPOSTestCase):
	"""`D-301` — the tone a manager picks is a tone the till can play."""

	def test_every_tone_offered_is_one_the_till_has(self):
		import json
		from pathlib import Path

		tones = json.loads(
			(Path(frappe.get_app_path("restaurant_pos")) / "public" / "alert_tones.json").read_text()
		)
		offered = frappe.get_meta("POS Profile").get_field("rpos_alert_tone").options.split("\n")

		self.assertEqual(set(offered), {name for name in tones if not name.startswith("_")})

	def test_the_bells_page_stays_between_five_and_fifty(self):
		settings = frappe.get_single("Restaurant POS Settings")
		settings.alerts_per_page = 500

		with self.assertRaises(frappe.ValidationError):
			settings.validate()

	def test_the_page_follows_the_settings(self):
		with patch.object(frappe.db, "get_single_value", return_value=10):
			self.assertEqual(kitchen.alerts_per_page(), 10)
