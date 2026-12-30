# Copyright (c) 2026, RPOS and contributors
# For license information, please see license.txt

"""Every report opens, and filters, for every role written on it (`D-466`).

Frappe asks three questions — the report's roles, the `report` right on its
DocType, and the right to select what a Link filter names — and a report that
passes only the first is a button that refuses the manager it was built for.
"""

import pathlib
import re

import frappe

from restaurant_pos.tests.integration import RPOSTestCase

REPORTS = pathlib.Path(frappe.get_app_path("restaurant_pos")) / "restaurant_pos" / "report"
LINK = re.compile(r'fieldtype: "Link",\s*options: "([^"]+)"')

#: On the convention every Frappe report follows; an administrator sets rights, and
#: ERPNext gives this role none on its own masters.
NOT_A_READER = "System Manager"


def _may(role: str, doctype: str, *rights: str) -> bool:
	return any(
		row.role in (role, "All", "Desk User")
		and not row.permlevel
		and any(row.get(right) for right in rights)
		for row in frappe.get_meta(doctype).permissions
	)


class EveryReportOpensForItsRoles(RPOSTestCase):
	def test_the_report_and_its_filters(self):
		refused = []
		for name in frappe.get_all(
			"Report", filters={"module": "Restaurant POS", "is_standard": "Yes"}, pluck="name"
		):
			report = frappe.get_doc("Report", name)
			script = (REPORTS / frappe.scrub(name) / f"{frappe.scrub(name)}.js").read_text(encoding="utf-8")
			for role in {row.role for row in report.roles} - {NOT_A_READER}:
				if not (_may(role, report.ref_doctype, "report") and _may(role, report.ref_doctype, "read")):
					refused.append(f"{name}: {role} may not report on {report.ref_doctype}")
				refused += [
					f"{name}: {role} may not filter by {doctype}"
					for doctype in set(LINK.findall(script))
					if not _may(role, doctype, "select", "read")
				]
		self.assertEqual(refused, [])

	def test_a_cashier_is_on_none_of_them(self):
		cashiers = ("POS Cashier", "POS Senior Cashier")
		self.assertFalse(
			frappe.get_all(
				"Has Role",
				filters={
					"parenttype": "Report",
					"role": ("in", cashiers),
					"parent": ("in", frappe.get_all("Report", {"module": "Restaurant POS"}, pluck="name")),
				},
			)
		)

	def test_a_slow_answer_does_not_send_the_report_to_the_background_for_everyone(self):
		"""Frappe does that after fifteen seconds, for good: one year asked, and today's waits (`D-503`)."""
		self.assertFalse(
			frappe.get_all(
				"Report",
				{"module": "Restaurant POS", "is_standard": "Yes", "disable_prepared_report_automation": 0},
			)
		)
