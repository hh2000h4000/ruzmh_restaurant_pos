# Copyright (c) 2026, RPOS and contributors
# For license information, please see license.txt

"""RPOS on ERPNext 16's apps screen (docs/17 break 21).

Without the hook the workspace is installed and nothing on the desk leads to it:
the user found the Selling sidebar and no way into ours.
"""

import os
from unittest.mock import patch

import frappe

from restaurant_pos.tests.integration import RPOSTestCase
from restaurant_pos.utils import permissions


def _entry() -> dict:
	(entry,) = frappe.get_hooks("add_to_apps_screen", app_name="restaurant_pos")
	return entry


class TheAppIsOnTheAppsScreen(RPOSTestCase):
	def test_it_opens_our_workspace(self):
		from frappe.desk.doctype.sidebar.sidebar import shell_slug

		self.assertEqual(_entry()["route"], "/desk/" + shell_slug("Restaurant POS"))
		self.assertTrue(frappe.db.exists("Workspace", "Restaurant POS"))

	def test_its_logo_is_shipped(self):
		logo = _entry()["logo"].removeprefix("/assets/restaurant_pos/")
		self.assertTrue(os.path.isfile(frappe.get_app_path("restaurant_pos", "public", logo)))

	def test_the_office_and_the_staff_see_it_and_nobody_else(self):
		for roles, shown in (
			(["System Manager"], True),
			([permissions.RPOS_ROLES[0]], True),
			(["Customer"], False),
		):
			with self.subTest(roles=roles), patch.object(frappe, "get_roles", return_value=roles):
				self.assertEqual(permissions.can_open_desk_app("someone@example.com"), shown)


SHELLS = ("Restaurant POS", "POS Menu", "POS Offers", "POS Reports", "POS Printing", "POS Setup")


def _arabic() -> set[str]:
	import csv

	with open(frappe.get_app_path("restaurant_pos", "translations", "ar.csv"), encoding="utf-8") as f:
		return {row[0] for row in csv.reader(f) if row}


class TheRailAndItsSidebars(RPOSTestCase):
	"""docs/17 break 22 — a rail of six areas, each with its own sidebar, as ERPNext ships."""

	def test_the_rail_names_every_sidebar_in_order(self):
		dock = frappe.get_doc("Dock", "restaurant_pos")
		self.assertEqual([row.link_to for row in dock.items], list(SHELLS))

	def test_every_link_leads_somewhere(self):
		for shell in SHELLS:
			for item in frappe.get_doc("Sidebar", shell).items:
				if item.type != "Link" or item.link_type == "URL":
					continue
				with self.subTest(shell=shell, label=item.label):
					self.assertTrue(frappe.db.exists(item.link_type, item.link_to))

	def test_every_label_reads_in_arabic(self):
		"""A label ERPNext already translates is left to it; ours are in our file."""
		ours, missing = _arabic(), []
		for shell in SHELLS:
			labels = {shell, *(row.label for row in frappe.get_doc("Sidebar", shell).items)}
			missing += [
				label for label in labels if label not in ours and frappe._(label, lang="ar") == label
			]
		self.assertEqual(missing, [])
