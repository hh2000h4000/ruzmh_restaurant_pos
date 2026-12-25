# Copyright (c) 2026, RPOS and contributors
# For license information, please see license.txt

"""POS session payload tests.

Refs: 07 §2, 09 §3, FR-1.3, FR-3.5, FR-15.4, 04 §8
"""

import frappe

from restaurant_pos.api import session
from restaurant_pos.setup import test_fixtures
from restaurant_pos.tests.integration import RPOSTestCase
from restaurant_pos.tests.test_order import ITEM, OrderTestBase

#: Items these tests invent. They are sellable, so anything left behind turns up
#: on the cashier's menu — the suite and the demo share one site.
SCRATCH_ITEMS = ["RPOS-TEST-UNPRICED"] + [f"RPOS-TEST-BULK-{index}" for index in range(10)]


class TestLoadPosSession(OrderTestBase):
	def setUp(self):
		frappe.local.rpos_permission_cache = {}

	@classmethod
	def tearDownClass(cls):
		"""Take the scratch items off the menu again.

		A test that adds ten items to prove the catalogue does not go O(n) has
		to remove them, or the next person to open the till sees ten dishes
		called RPOS-TEST-BULK-3.
		"""
		for code in SCRATCH_ITEMS:
			if frappe.db.exists("Item", code):
				for price in frappe.get_all("Item Price", filters={"item_code": code}, pluck="name"):
					frappe.delete_doc("Item Price", price, force=True, ignore_permissions=True)
				frappe.delete_doc("Item", code, force=True, ignore_permissions=True)

		frappe.db.commit()
		super().tearDownClass()

	def _load(self):
		return session.load_pos_session(self.profile, device_token=test_fixtures.DEVICE_TOKEN)

	def test_the_payload_has_every_key_the_contract_promises(self):
		"""07 §2 — the Vue app is written against exactly these keys."""
		payload = self._load()

		for key in (
			"pos_profile",
			"restaurant_section",
			"screen_layout",
			"order_types",
			"payment_methods",
			"active_shift",
			"items",
			"item_groups",
			"promotions",
			"permissions",
		):
			self.assertIn(key, payload)

	def test_a_terminal_does_not_sell_offline_until_it_is_ticked(self):
		"""`D-440` — off by itself, and the till is told either way."""
		self.assertFalse(self._load()["pos_profile"].rpos_allow_offline)

		frappe.db.set_value("POS Profile", self.profile, "rpos_allow_offline", 1)
		self.addCleanup(frappe.db.set_value, "POS Profile", self.profile, "rpos_allow_offline", 0)
		self.assertTrue(self._load()["pos_profile"].rpos_allow_offline)

	def test_the_till_is_told_how_big_its_tiles_are(self):
		"""`D-460` — medium until the terminal says otherwise."""
		self.assertEqual(self._load()["pos_profile"].rpos_tile_size, "medium")

		frappe.db.set_value("POS Profile", self.profile, "rpos_tile_size", "large")
		self.addCleanup(frappe.db.set_value, "POS Profile", self.profile, "rpos_tile_size", "medium")
		self.assertEqual(self._load()["pos_profile"].rpos_tile_size, "large")

	def test_permissions_never_include_a_credential(self):
		payload = self._load()
		self.assertNotIn("manager_pin", payload["permissions"])
		self.assertNotIn("pos_manager_pin", payload["permissions"])

	def test_the_catalog_carries_prices_and_arabic_names(self):
		payload = self._load()
		burger = next(row for row in payload["items"] if row["item_code"] == ITEM)

		self.assertEqual(burger["rate"], 25)
		self.assertTrue(burger["display_name"])
		self.assertIn("modifier_groups", burger)

	def test_an_item_brings_the_barcodes_a_reader_will_type(self):
		"""`D-341` — with the menu, so a scan at the till asks the server nothing."""
		item = frappe.get_doc("Item", ITEM)
		item.append("barcodes", {"barcode": "RPOSTEST6281000001"})
		item.save(ignore_permissions=True)

		burger = next(row for row in self._load()["items"] if row["item_code"] == ITEM)

		self.assertEqual(burger["barcodes"], ["RPOSTEST6281000001"])

	def test_an_item_with_none_brings_an_empty_list(self):
		frappe.db.delete("Item Barcode", {"parent": ITEM})

		burger = next(row for row in self._load()["items"] if row["item_code"] == ITEM)

		self.assertEqual(burger["barcodes"], [])

	def test_an_item_group_brings_its_picture(self):
		"""`D-192` — ERPNext's own `Item Group.image` is the group's tile picture."""
		group = frappe.db.get_value("Item", ITEM, "item_group")
		frappe.db.set_value("Item Group", group, "image", "/files/rpos-test-group.png")

		row = next(row for row in self._load()["item_groups"] if row["name"] == group)

		self.assertEqual(row["image"], "/files/rpos-test-group.png")

	def _default(self, field: str, url: str | None) -> None:
		"""Set a default picture on the settings page, and clear it after the test."""
		frappe.db.set_single_value("Restaurant POS Settings", field, url)
		self.addCleanup(frappe.db.set_single_value, "Restaurant POS Settings", field, None)

	def _pictures(self, group: str) -> tuple[str | None, str | None]:
		payload = self._load()
		dish = next(row for row in payload["items"] if row["item_code"] == ITEM)
		tile = next(row for row in payload["item_groups"] if row["name"] == group)
		# `D-459` — the tile is told whose picture it is, for the two are drawn differently.
		self.defaults = (tile["default_image"], dish["default_image"])
		return tile["image"], dish["image"]

	def test_a_group_and_a_dish_with_no_picture_show_the_defaults(self):
		"""`D-197` — the pictures the manager set on the settings page."""
		group = frappe.db.get_value("Item", ITEM, "item_group")
		frappe.db.set_value("Item Group", group, "image", None)
		frappe.db.set_value("Item", ITEM, "image", None)
		self._default("default_group_image", "/files/rpos-test-default-group.png")
		self._default("default_item_image", "/files/rpos-test-default-dish.png")

		self.assertEqual(
			self._pictures(group), ("/files/rpos-test-default-group.png", "/files/rpos-test-default-dish.png")
		)
		self.assertEqual(self.defaults, (True, True))

	def test_a_picture_of_its_own_wins_over_the_default(self):
		group = frappe.db.get_value("Item", ITEM, "item_group")
		frappe.db.set_value("Item Group", group, "image", "/files/rpos-test-group.png")
		frappe.db.set_value("Item", ITEM, "image", "/files/rpos-test-dish.png")
		self._default("default_group_image", "/files/rpos-test-default-group.png")
		self._default("default_item_image", "/files/rpos-test-default-dish.png")

		self.assertEqual(self._pictures(group), ("/files/rpos-test-group.png", "/files/rpos-test-dish.png"))
		self.assertEqual(self.defaults, (False, False))

	def test_with_no_default_set_the_till_draws_its_icon(self):
		"""Nothing on the page and nothing of its own: `null`, and the tile's placeholder."""
		group = frappe.db.get_value("Item", ITEM, "item_group")
		frappe.db.set_value("Item Group", group, "image", None)
		frappe.db.set_value("Item", ITEM, "image", None)
		self._default("default_group_image", None)
		self._default("default_item_image", None)

		self.assertEqual(self._pictures(group), (None, None))

	def test_a_cleared_default_is_not_an_empty_picture(self):
		"""Clearing the field leaves `""`, and `<img src="">` is a broken tile."""
		group = frappe.db.get_value("Item", ITEM, "item_group")
		frappe.db.set_value("Item Group", group, "image", None)
		frappe.db.set_value("Item", ITEM, "image", None)
		self._default("default_group_image", "")
		self._default("default_item_image", "")

		self.assertEqual(self._pictures(group), (None, None))

	def test_an_item_with_no_price_is_null_not_zero(self):
		"""D-020 — the UI must tell 'unpriced' apart from 'free'."""
		code = "RPOS-TEST-UNPRICED"
		if not frappe.db.exists("Item", code):
			frappe.get_doc(
				{
					"doctype": "Item",
					"item_code": code,
					"item_name": code,
					"item_group": frappe.db.get_value("Item Group", {"is_group": 0}, "name"),
					"stock_uom": "Nos",
					"is_stock_item": 0,
				}
			).insert(ignore_permissions=True)

		payload = self._load()
		row = next(r for r in payload["items"] if r["item_code"] == code)
		self.assertIsNone(row["rate"])

	def test_order_types_are_the_ones_an_order_could_actually_use(self):
		"""FR-1.3 — the buttons and the create-order guard must agree."""
		from restaurant_pos.utils.order import is_order_type_allowed

		payload = self._load()
		profile = payload["pos_profile"]

		for row in payload["order_types"]:
			config = frappe.get_cached_doc("Restaurant Order Type", row["name"])
			self.assertTrue(
				is_order_type_allowed(config, profile),
				f"{row['name']} was offered but would be refused",
			)

	def test_an_inactive_order_type_is_not_offered(self):
		frappe.db.set_value("Restaurant Order Type", self.dine_in, "is_active", 0)
		frappe.clear_cache(doctype="Restaurant Order Type")
		try:
			offered = {row["name"] for row in self._load()["order_types"]}
			self.assertNotIn(self.dine_in, offered)
		finally:
			frappe.db.set_value("Restaurant Order Type", self.dine_in, "is_active", 1)
			frappe.clear_cache(doctype="Restaurant Order Type")

	def test_an_order_type_restricted_to_another_branch_is_hidden(self):
		"""BR-003."""
		other = frappe.get_doc(
			{
				"doctype": "Restaurant Order Type",
				"title": "RPOS Test Elsewhere",
				"title_ar": "مكان آخر",
				"customer_mode": "optional",
				"send_to_kitchen_on": "manual",
				"is_active": 1,
				"allowed_branches": [{"branch": "_RPOS Nonexistent"}],
			}
		)
		other.flags.ignore_links = True
		other.insert(ignore_permissions=True, ignore_links=True)
		try:
			offered = {row["name"] for row in self._load()["order_types"]}
			self.assertNotIn(other.name, offered)
		finally:
			frappe.delete_doc("Restaurant Order Type", other.name, force=True, ignore_permissions=True)

	def test_a_restriction_pointing_at_nothing_does_not_blank_the_terminal(self):
		"""Debris in allowed_order_types must not leave a till with no buttons.

		A force-deleted order type leaves the link behind. Counting it as a live
		restriction hides every order type and gives the manager nothing to go
		on — the worst failure a till can have.
		"""
		profile = frappe.get_doc("POS Profile", self.profile)
		original = list(profile.allowed_order_types)

		profile.allowed_order_types = []
		profile.append("allowed_order_types", {"order_type": "OT-DOES-NOT-EXIST"})
		# `ignore_links` is a flag, not a save() argument — and it is what lets
		# the test create the debris a force-delete would leave behind.
		profile.flags.ignore_links = True
		profile.save(ignore_permissions=True)

		try:
			offered = self._load()["order_types"]
			self.assertTrue(offered, "a dangling restriction emptied the terminal")
		finally:
			profile.allowed_order_types = []
			for row in original:
				profile.append("allowed_order_types", {"order_type": row.order_type})
			profile.save(ignore_permissions=True)

	def test_the_screen_layout_comes_with_its_buttons(self):
		"""FR-3.5."""
		payload = self._load()
		layout = payload["screen_layout"]
		if not layout:
			self.skipTest("no screen layout assigned to this profile")

		self.assertIn("buttons", layout)
		self.assertIn("grid_columns", layout)

	def test_the_theme_tokens_are_present(self):
		"""FR-15.4 — the Vue app reads colours from here, never from a literal."""
		theme = self._load()["theme"]
		for token in ("primary", "primary_contrast", "surface", "background", "text"):
			self.assertTrue(theme[token].startswith("#"), token)

	def test_the_waiting_screens_message_travels_with_the_menu(self):
		"""`FR-13.1`, `D-202` — that window loads no session, so the till sends it."""
		self._default("idle_message", "وجبة الغداء ٤٩ ريالاً")

		self.assertEqual(self._load()["customer_display"]["message"], "وجبة الغداء ٤٩ ريالاً")

	def test_with_nothing_written_the_screen_is_told_nothing(self):
		"""`null`, not `""` — the screen draws a rule above the message it has."""
		self._default("idle_message", "")

		self.assertIsNone(self._load()["customer_display"]["message"])

	def _banners(self, *rows: tuple[str, int]) -> None:
		"""Put these banners on the settings page, and take them off afterwards."""
		settings = frappe.get_single("Restaurant POS Settings")
		settings.banners = []
		for image, active in rows:
			settings.append("banners", {"image": image, "is_active": active})
		settings.save(ignore_permissions=True)

		def clear() -> None:
			doc = frappe.get_single("Restaurant POS Settings")
			doc.banners = []
			doc.save(ignore_permissions=True)

		self.addCleanup(clear)

	def test_the_banners_travel_in_the_managers_order(self):
		"""`D-203` — a marketing banner is a designed image, and usually several."""
		self._banners(("/files/offer-1.png", 1), ("/files/offer-2.png", 1))

		self.assertEqual(
			self._load()["customer_display"]["banners"],
			["/files/offer-1.png", "/files/offer-2.png"],
		)

	def test_a_banner_switched_off_stays_off_the_guests_screen(self):
		"""And stays on the page: a seasonal offer comes back, and deleting loses the file."""
		self._banners(("/files/offer-1.png", 0), ("/files/offer-2.png", 1))

		self.assertEqual(self._load()["customer_display"]["banners"], ["/files/offer-2.png"])

	def test_the_seconds_fall_back_to_the_house_figure(self):
		"""Zero from the desk is "not set", not "change every instant"."""
		self._default("banner_seconds", 0)

		self.assertEqual(self._load()["customer_display"]["seconds"], session.DEFAULT_BANNER_SECONDS)

	def test_the_open_shift_is_reported(self):
		payload = self._load()
		self.assertIsNotNone(payload["active_shift"])
		self.assertEqual(payload["active_shift"]["status"], "open")

	def test_the_menu_brings_its_modifier_groups(self):
		"""D-076 — the popup must not need the network to price an option.

		Scoped to what this terminal's menu can reach, and carrying the options,
		because a group without them cannot be shown or priced.
		"""
		payload = self._load()

		self.assertIn("modifier_groups", payload)
		wanted = {group for item in payload["items"] for group in (item.get("modifier_groups") or [])}
		self.assertEqual({group["name"] for group in payload["modifier_groups"]}, wanted)

		for group in payload["modifier_groups"]:
			self.assertIn("options", group)

	def test_a_closed_drawer_stops_the_terminal_selling(self):
		"""BR-044, D-054 — the screens gate on this, so it must be the real rule.

		`active_shift` is only the day, and it stays open when a cashier hands
		their drawer back. Every screen read that, so closing a till left the
		till still selling.
		"""
		from restaurant_pos.utils import shift as shift_service

		self.assertTrue(self._load()["can_sell"])

		till = shift_service.selling_till(self.profile)
		frappe.db.set_value("POS Opening Entry", till.name, "status", "Closed")
		try:
			payload = self._load()
			self.assertIsNotNone(payload["active_shift"], "the day is still open")
			self.assertFalse(payload["can_sell"], "but there is no drawer to sell into")
		finally:
			frappe.db.set_value("POS Opening Entry", till.name, "status", "Open")

	def test_a_closed_shift_is_reported_as_none(self):
		"""BR-044 — the UI must be able to force an open-shift screen."""
		shift = frappe.db.get_value("POS Profile", self.profile, "restaurant_shift")
		frappe.db.set_value("Restaurant Shift", shift, "status", "closed")
		try:
			self.assertIsNone(self._load()["active_shift"])
		finally:
			frappe.db.set_value("Restaurant Shift", shift, "status", "open")

	def test_loading_does_not_scale_queries_with_the_menu(self):
		"""04 §8 — login is the slowest screen; it must not be O(items)."""
		calls = 0
		real_get_all = frappe.get_all

		def counting(*args, **kwargs):
			nonlocal calls
			calls += 1
			return real_get_all(*args, **kwargs)

		frappe.get_all = counting
		try:
			self._load()
			baseline = calls
		finally:
			frappe.get_all = real_get_all

		# Add ten more items and confirm the query count is unchanged.
		group = frappe.db.get_value("Item Group", {"is_group": 0}, "name")
		for index in range(10):
			code = f"RPOS-TEST-BULK-{index}"
			if not frappe.db.exists("Item", code):
				frappe.get_doc(
					{
						"doctype": "Item",
						"item_code": code,
						"item_name": code,
						"item_group": group,
						"stock_uom": "Nos",
						"is_stock_item": 0,
					}
				).insert(ignore_permissions=True)

		calls = 0
		frappe.get_all = counting
		try:
			self._load()
			with_more_items = calls
		finally:
			frappe.get_all = real_get_all

		self.assertEqual(
			with_more_items,
			baseline,
			"load_pos_session issued more queries for a bigger menu — N+1",
		)


class TestTheSettingsPage(RPOSTestCase):
	"""`D-197` — the till's settings, a page in the desk."""

	def test_a_private_picture_is_refused(self):
		"""A cashier may not fetch a private file; the tile would draw a broken picture."""
		settings = frappe.get_single("Restaurant POS Settings")
		settings.default_item_image = "/private/files/rpos-test-dish.png"

		with self.assertRaises(frappe.ValidationError):
			settings.save(ignore_permissions=True)

	def test_a_private_banner_is_refused_too(self):
		"""The guest sees it, so the same rule applies on every row (`D-203`)."""
		settings = frappe.get_single("Restaurant POS Settings")
		settings.append("banners", {"image": "/private/files/rpos-offer.png"})

		with self.assertRaises(frappe.ValidationError):
			settings.save(ignore_permissions=True)

	def test_a_public_picture_is_kept(self):
		settings = frappe.get_single("Restaurant POS Settings")
		settings.default_item_image = "/files/rpos-test-dish.png"
		settings.save(ignore_permissions=True)
		self.addCleanup(frappe.db.set_single_value, "Restaurant POS Settings", "default_item_image", None)

		self.assertEqual(
			frappe.db.get_single_value("Restaurant POS Settings", "default_item_image"),
			"/files/rpos-test-dish.png",
		)


class TestPing(OrderTestBase):
	def test_ping_answers(self):
		"""09 §2 — the sync engine reads a slow or failed answer as an outage."""
		result = session.ping()
		self.assertEqual(result["status"], "ok")
		self.assertIn("timestamp", result)


class TestTheScreenLayoutMode(RPOSTestCase):
	"""What a layout's coordinates mean, and when they mean nothing (`D-141`).

	`flow` is the mode a restaurant should use: the buttons go down in the order
	a manager dragged them into, and `col_start` is a number nobody has to
	invent. `grid` is for a screen somebody deliberately drew.

	The mode has to reach the terminal or the till cannot tell them apart — and
	the failure would be silent, because a flow layout rendered on a grid still
	draws *something*.
	"""

	def _layout(self, mode: str) -> str:
		doc = frappe.get_doc(
			{
				"doctype": "POS Screen Layout",
				"title": f"RPOS Test {mode}",
				"layout_mode": mode,
				"grid_columns": 4,
				"grid_rows": 3,
				"is_active": 1,
				"buttons": [
					{
						"button_type": "item_group",
						"item_group": frappe.db.get_value("Item Group", {"is_group": 0}, "name"),
						"col_start": 1,
						"col_span": 1,
						"row_start": 1,
						"row_span": 1,
					}
				],
			}
		).insert(ignore_permissions=True)
		self.addCleanup(frappe.delete_doc, "POS Screen Layout", doc.name, force=True)
		return doc.name

	def test_the_mode_reaches_the_terminal(self):
		from restaurant_pos.api.session import _screen_layout

		self.assertEqual(_screen_layout(self._layout("flow"))["layout_mode"], "flow")
		self.assertEqual(_screen_layout(self._layout("grid"))["layout_mode"], "grid")

	def test_a_new_layout_flows_by_default(self):
		"""Nobody should have to choose the mode to get the easy one."""
		doc = frappe.get_doc(
			{"doctype": "POS Screen Layout", "title": "RPOS Test default", "is_active": 1}
		).insert(ignore_permissions=True)
		self.addCleanup(frappe.delete_doc, "POS Screen Layout", doc.name, force=True)

		self.assertEqual(doc.layout_mode, "flow")

	def test_a_flow_layout_takes_a_second_button_without_a_quarrel(self):
		"""The defect the user found within a minute of being handed this.

		Every coordinate field defaults to 1, and the grid rules were still on
		in flow — so adding a second row was refused with "Cell (column 1, row
		1) is already used by row #1", about a grid the form does not show and
		the till does not read. Hiding the fields and ignoring them in the
		renderer was half a change (`D-142`).
		"""
		group = frappe.db.get_value("Item Group", {"is_group": 0}, "name")
		doc = frappe.get_doc(
			{
				"doctype": "POS Screen Layout",
				"title": "RPOS Test crowded flow",
				"layout_mode": "flow",
				"buttons": [
					{"button_type": "item_group", "item_group": group},
					{"button_type": "item_group", "item_group": group},
					{"button_type": "item_group", "item_group": group},
				],
			}
		).insert(ignore_permissions=True)
		self.addCleanup(frappe.delete_doc, "POS Screen Layout", doc.name, force=True)

		self.assertEqual(len(doc.buttons), 3)
		self.assertEqual([row.idx for row in doc.buttons], [1, 2, 3])

	def test_a_grid_layout_still_refuses_two_buttons_in_one_cell(self):
		"""The rule is right where it applies — it was only in the wrong place."""
		group = frappe.db.get_value("Item Group", {"is_group": 0}, "name")

		with self.assertRaises(frappe.ValidationError):
			frappe.get_doc(
				{
					"doctype": "POS Screen Layout",
					"title": "RPOS Test collision",
					"layout_mode": "grid",
					"grid_columns": 4,
					"grid_rows": 4,
					# Placed on purpose — both in the same cell.
					"buttons": [
						{"button_type": "item_group", "item_group": group, "col_start": 2, "row_start": 2},
						{"button_type": "item_group", "item_group": group, "col_start": 2, "row_start": 2},
					],
				}
			).insert(ignore_permissions=True)

	def test_a_flow_layout_switched_to_the_grid_is_laid_out_in_its_order(self):
		"""`D-295` — the owner switched to «grid» and was told cell (1, 1) was taken."""
		group = frappe.db.get_value("Item Group", {"is_group": 0}, "name")
		doc = frappe.get_doc(
			{
				"doctype": "POS Screen Layout",
				"title": "RPOS Test switched",
				"layout_mode": "flow",
				"buttons": [{"button_type": "item_group", "item_group": group} for _ in range(5)],
			}
		).insert(ignore_permissions=True)
		self.addCleanup(frappe.delete_doc, "POS Screen Layout", doc.name, force=True)

		doc.update({"layout_mode": "grid", "grid_columns": 2, "grid_rows": 3})
		doc.save(ignore_permissions=True)

		self.assertEqual(
			[(row.col_start, row.row_start) for row in doc.buttons],
			[(1, 1), (2, 1), (1, 2), (2, 2), (1, 3)],
		)

	def test_more_buttons_than_the_grid_holds_are_refused(self):
		group = frappe.db.get_value("Item Group", {"is_group": 0}, "name")
		doc = frappe.get_doc(
			{
				"doctype": "POS Screen Layout",
				"title": "RPOS Test overfull",
				"layout_mode": "flow",
				"buttons": [{"button_type": "item_group", "item_group": group} for _ in range(5)],
			}
		).insert(ignore_permissions=True)
		self.addCleanup(frappe.delete_doc, "POS Screen Layout", doc.name, force=True)

		doc.update({"layout_mode": "grid", "grid_columns": 2, "grid_rows": 2})
		with self.assertRaises(frappe.ValidationError):
			doc.save(ignore_permissions=True)

	def test_a_flow_layout_needs_no_grid_size(self):
		"""The point of the mode: no numbers to invent."""
		doc = frappe.get_doc(
			{"doctype": "POS Screen Layout", "title": "RPOS Test sizeless", "layout_mode": "flow"}
		).insert(ignore_permissions=True)
		self.addCleanup(frappe.delete_doc, "POS Screen Layout", doc.name, force=True)

		self.assertTrue(doc.name)
