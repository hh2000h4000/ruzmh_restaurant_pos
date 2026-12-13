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
