# Copyright (c) 2026, RPOS and contributors
# For license information, please see license.txt

"""The app's number says something, and Frappe finds what is new in it (`D-504`)."""

from frappe.tests import IntegrationTestCase
from frappe.utils.change_log import get_change_log_for_app

from restaurant_pos import __version__


class TestVersion(IntegrationTestCase):
	def test_the_version_running_says_what_is_new_in_it(self):
		log = get_change_log_for_app("restaurant_pos", from_version="0.0.1", to_version=__version__)
		self.assertEqual(log[0][0], __version__, "write change_log/v<major>/v<version>.md")
		self.assertTrue(log[0][1].strip())
