# Copyright (c) 2026, RPOS and contributors
# For license information, please see license.txt

"""What is running out, said before it has (`D-479`).

**The level is ERPNext's own**: the re-order table on the item, a level and a
quantity for each warehouse. Nothing new to fill in, and an item without a
level is never spoken of.

    left = on the shelf  -  sold and not in the stock ledger yet

The second term is why ERPNext's own daily check is not enough here: the milk of
a day's coffees leaves the ledger when the day is posted (`D-313`), so until
then the ledger says the fridge is full.

**Told once.** Every hour the figures are worked out again, and only what
is new is said: once when an item reaches its level, once when it is out. It is
said again only after the stock has been clearly back (`BACK_ABOVE`) — an item
sitting on its level would otherwise ring all day.

**It informs and never stops a sale**: a dish is still never refused for its
ingredients (`D-321`).

Refs: FR-11.2, D-313, D-321, D-471, D-479
"""

import frappe
from frappe import _
from frappe.utils import add_days, flt, now_datetime, nowdate

from restaurant_pos.utils import availability, bell, terminal_branch
from restaurant_pos.utils.sale_doc import SALE, SALE_ITEM

ALERT = "POS Low Stock Alert"
REPORT = "Items to Buy"

LOW, OUT = "Low", "Out"

#: How far above its level an item must be before it can be announced again.
BACK_ABOVE = 1.2

#: The items of each kind named in the bell's one line; the rest are in its detail.
NAMED = 3

#: What was sold this recently is what the menu is, for `gaps`.
RECENT_DAYS = 30


# --------------------------------------------------------------------------- #
# The figures
# --------------------------------------------------------------------------- #


def places(among: list[str] | None = None) -> dict[str, list[str]]:
	"""warehouse -> the branches whose tills sell from it; every branch when none are named."""
	found: dict[str, list[str]] = {}
	for name in frappe.get_all("Branch", pluck="name") if among is None else among:
		tills = terminal_branch.terminals_in(name)
		for warehouse in frappe.get_all(
			"POS Profile",
			filters={"name": ("in", tills), "disabled": 0, "warehouse": ("is", "set")},
			pluck="warehouse",
			distinct=True,
		):
			found.setdefault(warehouse, []).append(name)
	return found


def watched(among: list[str] | None = None) -> list[frappe._dict]:
	"""Every item with a level where a branch sells from, with what is left of it."""
	# Every branch on the shelf counts, though one was asked for: two of them
	# selling from one store room empty it together.
	everywhere = places()
	rows = []
	for warehouse in places(among):
		rows += _in_warehouse(warehouse, everywhere.get(warehouse, []))
	return rows


def low(among: list[str] | None = None) -> list[frappe._dict]:
	"""What is at its level or under it: what is out first, then the shortest."""
	return sorted((row for row in watched(among) if row.state), key=_urgency)


def _urgency(row) -> tuple:
	return (row.state != OUT, row.left / row.level if row.level else 0, row.item_name)


def _in_warehouse(warehouse: str, branches: list[str]) -> list[frappe._dict]:
	levels: dict[str, frappe._dict] = {}
	for row in frappe.get_all(
		"Item Reorder",
		filters={"warehouse": warehouse, "parenttype": "Item"},
		fields=["parent as item", "warehouse_reorder_level as level", "warehouse_reorder_qty as qty"],
	):
		# One item may have a row to buy and another to transfer: the higher speaks first.
		if row.item not in levels or flt(row.level) > flt(levels[row.item].level):
			levels[row.item] = row
	if not levels:
		return []

	items = {
		item.name: item
		for item in frappe.get_all(
			"Item",
			filters={"name": ("in", list(levels)), "is_stock_item": 1, "disabled": 0},
			fields=["name", "item_name", "pos_display_name_ar", "stock_uom"],
		)
	}
	if not items:
		return []

	shelf = {
		row.item_code: row
		for row in frappe.get_all(
			"Bin",
			filters={"warehouse": warehouse, "item_code": ("in", list(items))},
			fields=["item_code", "actual_qty", "ordered_qty", "indented_qty"],
		)
	}
	sold: dict[str, float] = {}
	for branch in branches:
		for item, qty in availability.sold_and_not_posted(branch, warehouse, list(items)):
			sold[item] = sold.get(item, 0.0) + flt(qty)

	rows = []
	for code, item in items.items():
		on_shelf = shelf.get(code) or frappe._dict()
		level = flt(levels[code].level)
		left = flt(flt(on_shelf.actual_qty) - sold.get(code, 0.0), 3)
		ordered = flt(on_shelf.ordered_qty, 3)
		rows.append(
			frappe._dict(
				item=code,
				item_name=item.pos_display_name_ar or item.item_name,
				uom=item.stock_uom,
				warehouse=warehouse,
				left=left,
				level=level,
				ordered=ordered,
				# Asked for, not ordered: ERPNext may write these by itself, so
				# they are shown and nothing is taken off the list for them.
				requested=flt(on_shelf.indented_qty, 3),
				buy=_to_buy(left + ordered, level, flt(levels[code].qty)),
				state=OUT if left <= 0 else LOW if left <= level else None,
			)
		)
	return rows


def _to_buy(coming_to: float, level: float, usual: float) -> float:
	"""The item's usual order, or as much as brings it back to its level if that is more."""
	return flt(max(usual, level - coming_to), 3) if coming_to <= level else 0.0


# --------------------------------------------------------------------------- #
# Telling
# --------------------------------------------------------------------------- #


def check() -> None:
	"""Every hour: say what has just run low or run out."""
	told = {
		(row.item, row.warehouse): row
		for row in frappe.get_all(ALERT, fields=["name", "item", "warehouse", "state"])
	}
	news = []
	for row in watched():
		before = told.pop((row.item, row.warehouse), None)
		if not row.state:
			if before and row.left > row.level * BACK_ABOVE:
				_forget(before.name)
			continue
		if before and (before.state == OUT or before.state == row.state):
			continue

		_remember(row, before)
		news.append(row)

	# Its level was taken off, or its branch sells from somewhere else now.
	for gone in told.values():
		_forget(gone.name)

	if news:
		_tell(sorted(news, key=_urgency))


def last_checked():
	"""When Frappe last ran `check`, from its own record of its jobs.

	Never a stamp of ours in the site's defaults: writing one empties the whole
	site's cache, and every screen pays for it (`D-480`).
	"""
	return frappe.db.get_value(
		"Scheduled Job Type", {"method": f"{check.__module__}.{check.__name__}"}, "last_execution"
	)


def _remember(row, before) -> None:
	said = {"state": row.state, "told_at": now_datetime()}
	if before:
		frappe.db.set_value(ALERT, before.name, said)
		return
	frappe.get_doc({"doctype": ALERT, "item": row.item, "warehouse": row.warehouse, **said}).insert(
		ignore_permissions=True
	)


def _forget(name: str) -> None:
	frappe.db.delete(ALERT, {"name": name})


def _tell(news: list) -> None:
	"""One ring and one mail for all of it, however many ran low together."""
	from restaurant_pos.utils import report_email

	with bell.site_language():
		bell.ring_office(
			"Report",
			REPORT,
			_subject(news),
			"\n".join(
				_("{0}: {1} {2} left, its level is {3}").format(
					row.item_name, plain(row.left), _(row.uom), plain(row.level)
				)
				for row in news
			),
			link=f"/desk/query-report/{REPORT.replace(' ', '%20')}",
		)

	found = {}
	for branch in frappe.get_all("Branch", pluck="name"):
		here = places([branch])
		found[branch] = [row for row in news if row.warehouse in here]
	report_email.send_low_stock(found)


def _subject(news: list) -> str:
	"""What is out and what is only low, apart: one is a problem now (`D-480`)."""
	said = []
	for state, words in ((OUT, _("Out of stock: {0}")), (LOW, _("Running out: {0}"))):
		names = [row.item_name for row in news if row.state == state]
		if not names:
			continue
		listed = ", ".join(names[:NAMED])
		if len(names) > NAMED:
			listed = _("{0} and {1} more").format(listed, len(names) - NAMED)
		said.append(words.format(listed))
	return " · ".join(said)


def plain(qty: float) -> str:
	"""A quantity as a person writes it: 1,250 and 0.5, not 1250.000."""
	text = f"{flt(qty, 3):,.3f}".rstrip("0").rstrip(".")
	return "0" if text == "-0" else text


# --------------------------------------------------------------------------- #
# What it cannot see
# --------------------------------------------------------------------------- #


def gaps(among: list[str] | None = None) -> list[frappe._dict]:
	"""What would run out in silence: no level, or sold with no recipe to count by."""
	rows = []
	for warehouse, branches in places(among).items():
		has_level = set(
			frappe.get_all(
				"Item Reorder", filters={"warehouse": warehouse, "parenttype": "Item"}, pluck="parent"
			)
		)
		sold = _sold_lately(branches)
		recipes = frappe.get_all("Product Bundle", filters={"disabled": 0}, fields=["name", "new_item_code"])
		used = set(
			frappe.get_all(
				"Product Bundle Item",
				filters={"parent": ("in", [recipe.name for recipe in recipes])},
				pluck="item_code",
			)
		)
		with_recipe = {recipe.new_item_code for recipe in recipes}

		for item in frappe.get_all(
			"Item",
			filters={"name": ("in", list(used | sold)), "disabled": 0, "rpos_is_combo": 0},
			fields=["name", "item_name", "pos_display_name_ar", "stock_uom", "is_stock_item"],
			order_by="item_name",
		):
			if item.is_stock_item and item.name not in has_level:
				problem = _("No re-order level", context="RPOS report")
			elif not item.is_stock_item and item.name in sold - with_recipe:
				problem = _("Sold without a recipe", context="RPOS report")
			else:
				continue
			rows.append(
				frappe._dict(
					item=item.name,
					item_name=item.pos_display_name_ar or item.item_name,
					uom=item.stock_uom,
					warehouse=warehouse,
					problem=problem,
				)
			)
	# Each kind together: one is fixed on the ingredient, the other on the dish.
	return sorted(rows, key=lambda row: (row.problem, row.item_name))


def _sold_lately(branches: list[str]) -> set[str]:
	sale, line = frappe.qb.DocType(SALE), frappe.qb.DocType(SALE_ITEM)
	return set(
		frappe.qb.from_(line)
		.join(sale)
		.on(sale.name == line.parent)
		.select(line.item_code)
		.distinct()
		.where(
			sale.rpos_branch.isin(branches)
			& (sale.docstatus == 1)
			& (sale.posting_date >= add_days(nowdate(), -RECENT_DAYS))
		)
		.run(pluck=True)
	)
