# Copyright (c) 2026, RPOS and contributors
# For license information, please see license.txt

"""The print agent installed from the till in one step (`D-424`, `docs/11` §4).

What the restaurant depends on: one request leaves the terminal printing
direct through an agent that pairs itself from its file's name; a computer
already printing is never taken from without being asked; another terminal's
agent is never taken at all; and only a manager may do it.
"""

import re
from unittest.mock import patch

import frappe

from restaurant_pos.api import printing as api
from restaurant_pos.api import session as session_api
from restaurant_pos.restaurant_pos.doctype.pos_print_agent import pos_print_agent
from restaurant_pos.tests.test_order import _make_cashier
from restaurant_pos.tests.test_printing import PrintingTestBase, _agent
from restaurant_pos.utils import agent_install

ORIGIN = "https://pos.example.com"
PROGRAM = b"MZ the agent"


class TheAgentFromTheTill(PrintingTestBase):
	def setUp(self):
		super().setUp()
		program = frappe.get_doc(
			{
				"doctype": "File",
				"file_name": "RPOS-Print-Agent.exe",
				"is_private": 1,
				"content": PROGRAM,
			}
		).insert(ignore_permissions=True)
		frappe.db.set_single_value("Restaurant POS Settings", "print_agent_file", program.file_url)
		frappe.db.set_value(
			"POS Profile", self.profile, {"rpos_print_route": "server", "rpos_print_agent": None}
		)
		self.addCleanup(frappe.set_user, "Administrator")

	def _code(self, filename: str) -> str:
		return re.search(r"_(\d{8})(_v[\d.]+)?\.exe$", filename).group(1)

	def test_one_request_leaves_the_till_printing_direct_through_an_agent_that_pairs_from_its_name(self):
		answer = agent_install.prepare(self.profile, ORIGIN)

		route, agent = frappe.db.get_value(
			"POS Profile", self.profile, ["rpos_print_route", "rpos_print_agent"]
		)
		self.assertEqual((route, agent), ("direct", answer["agent"]))
		self.assertTrue(answer["filename"].startswith("RPOS-Print-Agent_https_pos.example.com_443_"))

		paired = pos_print_agent.pair(self._code(answer["filename"]))
		self.assertEqual(paired["agent"], agent, "the code in the name pairs this agent")

	def test_the_ticket_hands_the_program_over_once_to_whoever_asked(self):
		ticket = agent_install.prepare(self.profile, ORIGIN)["ticket"]

		api.agent_file(ticket)
		self.assertEqual(frappe.local.response.filecontent, PROGRAM)
		self.assertEqual(frappe.local.response.type, "download")

		with self.assertRaises(frappe.PermissionError):
			api.agent_file(ticket)

	def test_the_terminal_s_agent_on_a_computer_is_moved_only_when_asked(self):
		mine = _agent("RPOS Test Till Agent")
		frappe.db.set_value("POS Print Agent", mine, "host_name", "POS1")
		frappe.db.set_value("POS Profile", self.profile, "rpos_print_agent", mine)

		self.assertEqual(agent_install.prepare(self.profile, ORIGIN), {"needs_move": "POS1"})
		self.assertFalse(frappe.db.get_value("POS Print Agent", mine, "pairing_code_hash"), "no code yet")

		self.assertEqual(agent_install.prepare(self.profile, ORIGIN, move=True)["agent"], mine)

	def test_another_terminal_s_agent_is_never_taken(self):
		"""Shared, it is the agent of a computer serving both: re-paired here, the other stops."""
		frappe.db.set_value("POS Print Agent", self.agent, "host_name", "POS1")
		frappe.db.set_value("POS Profile", self.profile, "rpos_print_agent", self.agent)

		# The test site has one terminal; the second is the question's answer.
		with patch.object(agent_install, "other_terminals_on", return_value=["كاشير 2"]):
			answer = agent_install.prepare(self.profile, ORIGIN, move=True)

		self.assertNotEqual(answer["agent"], self.agent)
		self.assertFalse(frappe.db.get_value("POS Print Agent", self.agent, "pairing_code_hash"))

	def test_the_downloaded_name_says_the_version_last_where_the_agent_reads_nothing(self):
		"""`D-427` — seen in the download bar; 1.6.1 reads the start of the name only."""
		frappe.db.set_single_value("Restaurant POS Settings", "print_agent_version", "1.6.2")

		filename = agent_install.prepare(self.profile, ORIGIN)["filename"]

		self.assertRegex(filename, r"^RPOS-Print-Agent_https_pos\.example\.com_443_\d{8}_v1\.6\.2\.exe$")

	def test_a_bench_address_keeps_its_scheme_and_port(self):
		answer = agent_install.prepare(self.profile, "http://127.0.0.1:8000")
		self.assertTrue(answer["filename"].startswith("RPOS-Print-Agent_http_127.0.0.1_8000_"))

	def test_a_localhost_name_reaches_windows_as_127_0_0_1_and_its_page_still_prints(self):
		"""`D-425` — Chrome resolves `rpos.localhost`; Windows did not, and pairing failed."""
		answer = agent_install.prepare(self.profile, "http://rpos.localhost:8000")

		self.assertTrue(answer["filename"].startswith("RPOS-Print-Agent_http_127.0.0.1_8000_"))
		frappe.set_user(frappe.db.get_value("POS Print Agent", answer["agent"], "user"))
		self.assertIn("http://rpos.localhost:8000", api.claim(settings=1)["settings"]["origins"])

	def test_without_the_program_uploaded_it_says_so(self):
		frappe.db.set_single_value("Restaurant POS Settings", "print_agent_file", None)
		with self.assertRaises(frappe.ValidationError):
			agent_install.prepare(self.profile, ORIGIN)

	def test_the_till_asks_for_its_agent_s_key_again_from_this_machine_only(self):
		"""`D-425` — a till holding a key the agent dropped when it was paired again."""
		from restaurant_pos.utils import device

		agent = agent_install.prepare(self.profile, ORIGIN)["agent"]
		pos_print_agent.pair(self._code(agent_install.prepare(self.profile, ORIGIN, move=True)["filename"]))
		token = device.pair(device.issue_code(self.profile)["code"])["device_token"]

		printing = session_api.till_printing(self.profile, device_token=token)
		self.assertEqual(printing["token"], pos_print_agent.direct_token(agent, create=False))

		with self.assertRaises(frappe.AuthenticationError):
			session_api.till_printing(self.profile, device_token="another machine")

	def _pair_the_app(self, device_name: str = "samsung SM-X200") -> str:
		"""As the app does: a cashier signed in on the paired till, and nobody's code typed."""
		from restaurant_pos.utils import device

		token = device.pair(device.issue_code(self.profile)["code"], device_name=device_name)["device_token"]
		frappe.set_user(_make_cashier())
		with patch.object(agent_install, "_address", return_value=("https", "pos.example.com", 443)):
			code = session_api.pair_app_printing(self.profile, token, device_name)["agent_code"]
		frappe.set_user("Administrator")
		self.token = token
		agent = pos_print_agent.pair(code, host=device_name)["agent"]
		frappe.db.set_value("POS Print Agent", agent, "host_name", device_name)
		return agent

	def _printer(self, agent: str | None, **values) -> str:
		printer = frappe.copy_doc(frappe.get_doc("POS Printer", self.printer))
		printer.update(
			{"title": f"RPOS App {frappe.generate_hash(length=6)}", "print_agent": agent, **values}
		)
		return printer.insert(ignore_permissions=True).name

	def test_a_till_in_the_app_prints_direct_through_it(self):
		"""`D-485` — the user paired both and the till still printed through the server."""
		frappe.db.set_value("POS Profile", self.profile, "rpos_agent_address", "http://192.168.1.9:17891")

		agent = self._pair_the_app()

		printing = session_api.till_printing(self.profile, device_token=self.token)
		self.assertEqual((printing["direct"], printing["agent"]), (True, agent))
		self.assertEqual(printing["agent_url"], "http://127.0.0.1:17891", "the app's own, not a computer's")

	def test_a_tablet_in_place_of_another_takes_its_agent_and_its_printers(self):
		"""`D-486` — the printers stayed on the broken tablet's agent, and the office's papers with them."""
		first = self._pair_the_app()
		printer = self._printer(first)

		self.assertEqual(self._pair_the_app("LENOVO TB-X306"), first)
		self.assertEqual(frappe.db.get_value("POS Printer", printer, "print_agent"), first)

	def test_a_computer_with_a_printer_on_a_cable_keeps_its_agent(self):
		computer = _agent("RPOS Test Till Agent")
		frappe.db.set_value("POS Print Agent", computer, "host_name", "POS1")
		frappe.db.set_value("POS Profile", self.profile, "rpos_print_agent", computer)
		self._printer(computer, connection_type="windows", windows_printer_name="SEWOO")

		self.assertNotEqual(self._pair_the_app(), computer)
		self.assertFalse(frappe.db.get_value("POS Print Agent", computer, "pairing_code_hash"))

	def test_a_network_printer_added_before_any_agent_is_taken_by_the_first(self):
		frappe.db.savepoint("before_agents")
		self.addCleanup(frappe.db.rollback, save_point="before_agents")
		branch = frappe.db.get_value("POS Printer", self.printer, "branch")
		frappe.db.set_value("POS Print Agent", {"branch": branch}, "is_active", 0)
		printer = self._printer(None)
		self.assertFalse(frappe.db.get_value("POS Printer", printer, "print_agent"))

		agent = self._pair_the_app()

		self.assertEqual(frappe.db.get_value("POS Printer", printer, "print_agent"), agent)

	def test_a_network_printer_on_an_agent_that_runs_stays_with_it(self):
		running = _agent("RPOS Test Till Agent")
		frappe.db.set_value("POS Print Agent", running, "last_seen", frappe.utils.now_datetime())
		waiting = agent_install._new_agent(
			self.profile, frappe.db.get_value("POS Print Agent", running, "branch")
		)
		kept, taken = self._printer(running), self._printer(waiting)

		agent = self._pair_the_app()

		self.assertEqual(frappe.db.get_value("POS Printer", kept, "print_agent"), running)
		self.assertEqual(frappe.db.get_value("POS Printer", taken, "print_agent"), agent)

	def test_another_machine_cannot_ask_for_it(self):
		with self.assertRaises(frappe.AuthenticationError):
			session_api.pair_app_printing(self.profile, "another machine", "x")

	def test_the_program_s_fingerprint_is_worked_out_on_save(self):
		import hashlib

		settings = frappe.get_single("Restaurant POS Settings")
		settings.print_agent_file = frappe.db.get_single_value("Restaurant POS Settings", "print_agent_file")
		settings.save(ignore_permissions=True)

		self.assertEqual(settings.print_agent_sha256, hashlib.sha256(PROGRAM).hexdigest())
		self.assertIsNone(settings.print_agent_version, "a program built before D-427 says no version")

	def test_the_version_is_read_from_inside_the_program_as_windows_shows_it(self):
		"""`D-427` — what `print_agent/build.py` writes: the key, padding, the value, in UTF-16."""
		resource = "FileVersion\0".encode("utf-16-le") + b"\0\0" + "1.6.1\0".encode("utf-16-le")
		self.assertEqual(agent_install.program_version(b"MZ" + b"\x90" * 64 + resource + b"\0" * 8), "1.6.1")
		self.assertIsNone(agent_install.program_version(PROGRAM))
		garbled = "FileVersion\0".encode("utf-16-le") + "not a version\0".encode("utf-16-le")
		self.assertIsNone(agent_install.program_version(garbled))

	def test_an_agent_is_told_the_fingerprint_unless_it_is_kept_on_its_version(self):
		"""`D-426` — riding on the minute's settings: no request of its own."""
		frappe.db.set_single_value("Restaurant POS Settings", "print_agent_sha256", "abc")
		frappe.set_user(frappe.db.get_value("POS Print Agent", self.agent, "user"))

		frappe.db.set_value("POS Print Agent", self.agent, "auto_update", 1)
		self.assertEqual(api.claim(settings=1)["settings"]["update"], {"sha256": "abc"})

		frappe.db.set_value("POS Print Agent", self.agent, "auto_update", 0)
		self.assertIsNone(api.claim(settings=1)["settings"]["update"])

	def test_the_program_goes_to_an_agent_and_to_nobody_else(self):
		frappe.set_user(frappe.db.get_value("POS Print Agent", self.agent, "user"))
		api.agent_program()
		self.assertEqual(frappe.local.response.filecontent, PROGRAM)

		frappe.set_user(_make_cashier())
		with self.assertRaises(frappe.PermissionError):
			api.agent_program()

	def test_a_cashier_may_not(self):
		cashier = _make_cashier()
		frappe.set_user(cashier)
		frappe.local.rpos_permission_cache = {}

		with self.assertRaises(frappe.PermissionError):
			agent_install.prepare(self.profile, ORIGIN)
		self.assertEqual(frappe.db.get_value("POS Profile", self.profile, "rpos_print_route"), "server")
