# Copyright (c) 2026, RPOS and contributors
# For license information, please see license.txt

"""What Ruzmh's screens are given (`docs/19`, `D-494`).

Refs: FR-11.2, D-492, D-494
"""

import csv
from pathlib import Path
from unittest.mock import patch

import frappe
from frappe import _
from frappe.utils import add_days, flt, get_datetime, today

from restaurant_pos.restaurant_pos.report.gift_card_activity.gift_card_activity import KINDS
from restaurant_pos.restaurant_pos.report.item_sales import item_sales
from restaurant_pos.setup.install import create_jobs
from restaurant_pos.tests.test_order import _ensure_shift
from restaurant_pos.tests.test_payment import CASH, PaymentTestBase
from restaurant_pos.utils import report_catalog, returns, shift

READER = "rpos_catalog_reader@example.com"
REASON = "goods_returned"


def _report(name: str, **filters) -> list:
	script = frappe.scrub(name)
	module = frappe.get_module(f"restaurant_pos.restaurant_pos.report.{script}.{script}")
	return module.execute({"from_date": today(), "to_date": today(), **filters})[1]


class CatalogTestBase(PaymentTestBase):
	def tearDown(self):
		frappe.set_user("Administrator")
		# A drawer closed here is not the next test's.
		_ensure_shift(self.profile)
		super().tearDown()

	def _read_as(self, *roles: str, branch: str | None = None) -> None:
		if not frappe.db.exists("User", READER):
			frappe.get_doc(
				{"doctype": "User", "email": READER, "first_name": "RPOS Reader", "send_welcome_email": 0}
			).insert(ignore_permissions=True)
		frappe.get_doc("User", READER).add_roles(*roles)
		if branch:
			frappe.get_doc(
				{"doctype": "User Permission", "user": READER, "allow": "Branch", "for_value": branch}
			).insert(ignore_permissions=True)
		frappe.set_user(READER)

	def _sold(self, qty: int = 2):
		order = self._payable_order(qty=qty)
		self._pay(order)
		order.reload()
		return order

	def _closed_a_drawer(self) -> None:
		drawer = frappe.db.get_value(
			"POS Opening Entry", {"pos_profile": self.profile, "status": "Open", "docstatus": 1}, "name"
		)
		drawer = drawer or shift.open_till(pos_profile=self.profile, opening_floats={CASH: 100})["entry"]
		shift.close_till(opening_entry=drawer)

	def _day_opened_at(self, branch: str, moment: str) -> None:
		day = frappe.db.get_value("Restaurant Shift", {"branch": branch, "status": "open"}, "name")
		frappe.db.set_value("Restaurant Shift", day, "opened_at", moment)

	def _gave_back_one(self, order) -> float:
		line = returns.returnable(order)["items"][0]["row"]
		return returns.create_return(order, items=[{"row": line, "qty": 1}], reason_code=REASON)[
			"refund_amount"
		]


class TestTheList(CatalogTestBase):
	def test_ruzmh_finds_it_through_the_hook(self):
		self.assertIn(
			"restaurant_pos.utils.report_catalog.catalog", frappe.get_hooks("simple_screens_reports")
		)
		given = report_catalog.catalog()
		for name in ("today", "overview", "not_posted"):
			self.assertTrue(callable(frappe.get_attr(given[name])))

	def test_every_filter_is_one_the_report_reads(self):
		"""A misspelt one would reach the report and be ignored: everything, under a chosen filter."""
		for key, spec in report_catalog.catalog()["reports"].items():
			script = frappe.scrub(spec["report"])
			page = Path(
				frappe.get_app_path("restaurant_pos", "restaurant_pos", "report", script, f"{script}.js")
			).read_text(encoding="utf-8")
			for option in spec["options"]:
				with self.subTest(report=key, option=option):
					self.assertIn(f'fieldname: "{option}"', page)

	def test_every_report_of_ours_is_offered_but_the_vat_return(self):
		"""Ruzmh has a VAT return of its own: two under one name could be filed wrong."""
		ours = frappe.get_all("Report", filters={"module": "Restaurant POS", "disabled": 0}, pluck="name")
		offered = [spec["report"] for spec in report_catalog.catalog()["reports"].values()]
		self.assertCountEqual([*offered, "VAT Return"], ours)

	def test_one_read_with_no_date_waits_for_a_ruzmh_that_knows_it(self):
		for key, spec in report_catalog.catalog()["reports"].items():
			with self.subTest(report=key):
				self.assertEqual(bool(spec.get("more")), spec["filters"] == "none")

	def test_every_word_has_its_arabic(self):
		with open(frappe.get_app_path("restaurant_pos", "translations", "ar.csv"), encoding="utf-8") as file:
			known = {row[0] for row in csv.reader(file) if row and (len(row) < 3 or not row[2])}
		# Said by ERPNext, or in a context of ours.
		core = {"Branch", "Order Type", "Item Group", "Cashier", "Action Type", "Warehouse", "Customer"}
		core.update(KINDS)
		for key, spec in report_catalog.catalog()["reports"].items():
			words = {spec["label"], spec["group"]}
			for option in spec["options"].values():
				words.add(option["definition"]["label"])
				words.update(row["label"] for row in option["definition"].get("options", []))
			with self.subTest(report=key):
				self.assertFalse(words - known - core)

	def test_a_report_the_desk_adds_up_is_not_said_to_add_itself_up(self):
		"""Both, and Ruzmh would lift a real line off as the total."""
		for key, spec in report_catalog.catalog()["reports"].items():
			if frappe.db.get_value("Report", spec["report"], "add_total_row"):
				with self.subTest(report=key):
					self.assertFalse(spec["total_in_rows"])

	def test_the_last_line_of_each_is_its_total(self):
		"""Ruzmh lifts it off: a cashier lifted off as the total would go missing."""
		self._sold()
		self._closed_a_drawer()
		for spec in report_catalog.catalog()["reports"].values():
			if not spec["total_in_rows"] or spec["filters"] == "none":
				continue
			with self.subTest(report=spec["report"]):
				*lines, total = _report(spec["report"], from_date=add_days(today(), -30)) or [None]
				if total is None:  # nothing of its kind was sold
					continue
				lines = [line for line in lines if not line.get("subtotal")]
				self.assertTrue(lines)
				for field in ("bills", "total", "amount", "net"):
					if field in total and field in lines[0]:
						self.assertAlmostEqual(
							flt(total[field]), sum(flt(line[field]) for line in lines), places=1
						)

	def test_four_ways_of_reading_the_sales_come_to_one_net(self):
		order = self._sold()
		self._gave_back_one(order)
		net = _report("Daily Sales")[-1]["net"]
		self.assertAlmostEqual(_report("Hourly Sales", slot_minutes="60")[-1]["net"], net, places=2)
		self.assertAlmostEqual(_report("Channel Sales")[-1]["net"], net, places=2)
		self.assertAlmostEqual(_report("Invoice Sales")[-1]["total"], net, places=2)

	def test_an_exception_is_said_in_words(self):
		self._gave_back_one(self._sold())
		frappe.local.lang = "ar"
		self.addCleanup(setattr, frappe.local, "lang", "en")
		said = {row["action_type"] for row in _report("Sales Exceptions", action_type="return_created")}
		self.assertEqual(said, {_("return_created")})
		self.assertNotIn("return_created", said)

	def test_drawers_by_cashier_have_a_total_too(self):
		self._closed_a_drawer()
		*lines, total = _report("Drawer Variances", by_cashier=1)
		self.assertIsNone(total["cashier"])
		self.assertEqual(total["drawers"], sum(line["drawers"] for line in lines))
		self.assertAlmostEqual(total["net"], sum(line["net"] for line in lines), places=2)


class TestToday(CatalogTestBase):
	def test_the_page_says_what_daily_sales_says(self):
		order = self._sold()
		self._gave_back_one(order)

		page = report_catalog.overview(branch=order.branch)
		line = next(
			row
			for row in _report(
				"Daily Sales", branch=order.branch, from_date=page["date"], to_date=page["date"]
			)
			if row["day"] == page["date"]
		)
		self.assertAlmostEqual(page["net_sales"], line["net"], places=2)
		self.assertEqual(page["bills"], line["bills"])
		self.assertAlmostEqual(page["average_bill"], line["average"], places=2)
		self.assertEqual(page["returns"]["count"], line["returns_count"])
		self.assertAlmostEqual(page["returns"]["amount"], line["returns"], places=2)
		self.assertAlmostEqual(sum(row["amount"] for row in page["by_hour"]), page["net_sales"], places=1)
		self.assertIn(order.branch, [row["value"] for row in page["branches"]])
		self.assertTrue(page["top_items"])

	def test_an_evening_opened_yesterday_is_still_the_day(self):
		order = self._sold()
		before = report_catalog.overview(branch=order.branch)["bills"]
		self.assertTrue(before)
		self._day_opened_at(order.branch, f"{add_days(today(), -1)} 16:00:00")

		page = report_catalog.overview(branch=order.branch)
		self.assertEqual(page["date"], add_days(today(), -1))
		self.assertEqual(report_catalog.today(order.branch), add_days(today(), -1))
		self.assertGreaterEqual(page["bills"], before)

	def test_last_week_stops_at_this_hour(self):
		order = self._sold()
		self._day_opened_at(order.branch, f"{today()} 00:00:00")
		last_week = add_days(today(), -7)
		with patch.object(report_catalog, "now_datetime", return_value=get_datetime(f"{today()} 15:00:00")):
			was = report_catalog.overview(branch=order.branch)["same_day_last_week"]["net_sales"]
			for at, counted in (("14:59:00", True), ("15:30:00", False)):
				with self.subTest(at=at):
					frappe.db.set_value("Restaurant Order", order.name, "closed_at", f"{last_week} {at}")
					page = report_catalog.overview(branch=order.branch)
					gained = page["same_day_last_week"]["net_sales"] - was
					self.assertAlmostEqual(gained, flt(order.total_amount) if counted else 0, places=0)

	def test_a_cashier_and_another_branch_s_manager_are_refused(self):
		order = self._sold()
		self._read_as("POS Cashier")
		for ask in (report_catalog.overview, report_catalog.cashiers):
			self.assertRaises(frappe.PermissionError, ask)

		frappe.set_user("Administrator")
		other = frappe.db.get_value("Branch", {"name": ("!=", order.branch)}, "name")
		self.assertTrue(other)
		self._read_as("Restaurant Manager", branch=other)
		self.assertRaises(frappe.PermissionError, report_catalog.overview, branch=order.branch)
		self.assertRaises(frappe.PermissionError, report_catalog.today, order.branch)
		self.assertEqual([row["value"] for row in report_catalog.overview()["branches"]], [other])


class TestWhatIsGivenBeside(CatalogTestBase):
	def test_sales_not_in_the_books_are_counted_with_their_vat(self):
		company = frappe.db.get_value("POS Profile", self.profile, "company")
		asked = (company, today(), today())
		before = report_catalog.not_posted(*asked)
		order = self._sold()
		net, vat = frappe.db.get_value(
			report_catalog.SALE, order.sales_invoice, ["base_net_total", "base_total_taxes_and_charges"]
		)

		after = report_catalog.not_posted(*asked)
		self.assertEqual(after["days"], 1)
		self.assertAlmostEqual(after["vat"] - before["vat"], flt(vat), places=2)
		self.assertAlmostEqual(after["net"] - before["net"], flt(net), places=2)
		self.assertEqual(after["count"] - before["count"], 1)

		self._gave_back_one(order)
		returned = report_catalog.not_posted(*asked)
		self.assertEqual(returned["count"] - after["count"], 1)
		self.assertLess(returned["net"], after["net"])
		credit = frappe.db.get_value(
			report_catalog.SALE,
			{"return_against": order.sales_invoice, "is_return": 1},
			"base_total_taxes_and_charges",
		)
		self.assertAlmostEqual(returned["vat"] - after["vat"], flt(credit), places=2)

		waiting = {"company": company, "docstatus": 1, "posting_date": today()}
		frappe.db.set_value(report_catalog.SALE, waiting, "consolidated_invoice", "RPOS-BOOKED")
		self.assertEqual(report_catalog.not_posted(*asked), {"days": 0, "count": 0, "net": 0, "vat": 0})

	def test_the_cashiers_offered_are_those_who_closed_a_drawer(self):
		closed = set(frappe.get_all("POS Closing Entry", filters={"docstatus": 1}, pluck="user"))
		offered = {row["value"] for row in report_catalog.cashiers()}
		self.assertLessEqual(offered, closed)
		self.assertEqual(report_catalog.cashiers("no cashier is called this"), [])

	def test_order_types_are_offered_in_the_reader_s_language(self):
		self.addCleanup(setattr, frappe.local, "lang", frappe.local.lang)
		code = frappe.db.get_value("Restaurant Order Type", {"title_ar": ("is", "set")}, "name")
		title, title_ar = frappe.db.get_value("Restaurant Order Type", code, ["title", "title_ar"])
		for lang, expected in (("en", title), ("ar", title_ar)):
			with self.subTest(lang=lang):
				frappe.local.lang = lang
				self.assertIn({"value": code, "label": expected}, report_catalog.order_types(expected))

	def test_cost_is_kept_from_who_may_not_read_it(self):
		"""`D-494` — a shift's manager ticked the box and read the margin of every dish."""
		self._sold()
		asked = {"from_date": today(), "to_date": today(), "show_cost": 1}
		self._read_as("POS Manager")
		columns, rows, message = item_sales.execute(asked)
		self.assertNotIn("cost", [column["fieldname"] for column in columns])
		for row in rows:
			self.assertFalse({"cost", "profit", "uncosted_qty"} & set(row), "sent, only not shown")
		self.assertTrue(message)

		frappe.set_user("Administrator")
		self._read_as("Restaurant Manager")
		self.assertIn("cost", [column["fieldname"] for column in item_sales.execute(asked)[0]])

	def test_the_two_jobs_are_there_and_kept_as_changed(self):
		create_jobs()
		job = frappe.get_doc("Role Profile", "Branch Manager")
		self.assertEqual([row.role for row in job.roles], ["Restaurant Manager"])
		# ERPNext holds a job made by `migrate` until a worker has passed over its
		# users, and the test site runs no worker.
		job.unlock()
		job.append("roles", {"role": "Stock User"})
		job.save()
		create_jobs()
		self.assertEqual(len(frappe.get_doc("Role Profile", "Branch Manager").roles), 2)
