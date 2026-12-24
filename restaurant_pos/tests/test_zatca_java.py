# Copyright (c) 2026, RPOS and contributors
# For license information, please see license.txt

"""Signing a bill quickly, and never at the price of the sale (`D-447`)."""

import os
from types import SimpleNamespace
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from restaurant_pos.utils import zatca_java


class TestTheSigningToolIsHurried(IntegrationTestCase):
	def setUp(self):
		self.settings = SimpleNamespace(
			company="_Test Company",
			zatca_cli_path=f"/nowhere/{frappe.generate_hash(length=8)}/bin/zatca-cli",
			java_home="/nowhere/jre",
			cert_path="/nowhere/cert",
			private_key_path="/nowhere/key",
		)
		self.archive = zatca_java.archive_path(self.settings)
		self.addCleanup(lambda: os.path.exists(self.archive) and os.remove(self.archive))
		saved = patch.dict(os.environ)
		saved.start()
		self.addCleanup(saved.stop)

	def build(self, run):
		with (
			patch.object(zatca_java.frappe, "get_all", return_value=["<Invoice/>"]),
			patch.object(zatca_java, "_run", side_effect=run),
		):
			zatca_java._build(self.settings)

	def test_without_an_archive_it_is_still_quick(self):
		zatca_java.hurry(self.settings)
		self.assertEqual(os.environ[zatca_java.OPTIONS], zatca_java.QUICK)

	def test_the_archive_is_used_once_it_is_whole(self):
		def run(command, settings, options):
			self.assertFalse(os.path.exists(self.archive))
			if "-Xshare:dump" in options:
				with open(options.split("SharedArchiveFile=")[1], "w") as file:
					file.write("classes")
			return True

		self.build(run)
		zatca_java.hurry(self.settings)
		self.assertIn(self.archive, os.environ[zatca_java.OPTIONS])

	def test_a_failed_build_leaves_nothing_to_use(self):
		self.build(lambda *args: False)
		self.assertFalse(os.path.exists(self.archive))

	def test_a_tool_that_is_not_there_does_not_stop_the_daily_job(self):
		self.assertFalse(zatca_java._run([self.settings.zatca_cli_path], self.settings, ""))

	def test_an_upgraded_tool_asks_for_its_own_archive(self):
		self.settings.zatca_cli_path += "-2"
		self.assertNotEqual(zatca_java.archive_path(self.settings), self.archive)
