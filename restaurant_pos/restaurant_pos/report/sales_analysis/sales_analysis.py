# Copyright (c) 2026, RPOS and contributors
# For license information, please see license.txt

"""Every sale of the till, grouped the way the reader asks (`D-503`).

**Asked for by the user:** «item sales by payment method» was two reports joined
by hand in Excel. The other reports each answer one question; here the reader
picks what the lines are, in what order, and which figures stand beside them.

**The same bills as the others.** The bill is `Invoice Sales`' and its lines,
their VAT and their cost are `Item Sales`', so nothing is worked out twice.

**A bill paid two ways is shared between them by what each paid**, line by line,
and only when the payment is asked about: half a coffee was paid in cash. Each
method then comes to exactly what it took, and the parts to the whole.

**The rounding of a bill belongs to no dish**, so by item it is a line of its own.

Refs: FR-11.2, D-502, D-503
"""

import frappe
from frappe import _
from frappe.utils import cint, flt, get_datetime, now_datetime

from restaurant_pos.restaurant_pos.report.invoice_sales import invoice_sales
from restaurant_pos.restaurant_pos.report.item_sales import item_sales
from restaurant_pos.utils import reporting
from restaurant_pos.utils import shift as shifts
from restaurant_pos.utils.bulk import get_all_in
from restaurant_pos.utils.sale_doc import SALE

#: What a line can be grouped by, in the order it is offered: its label and width.
DIMENSIONS = {
	"day": ("Day", 110),
	"hour": ("Hour", 80),
	"time": ("Time", 80),
	"shift": ("Shift", 160),
	"invoice": ("Invoice", 150),
	"item_group": ("Item Group", 150),
	"item": ("Item", 200),
	"payment": ("Mode of Payment", 140),
	"order_type": ("Order Type", 120),
	"cashier": ("Cashier", 140),
	"customer": ("Customer", 160),
	"branch": ("Branch", 130),
	"till": ("Terminal", 130),
	"table": ("Table", 100),
	"offer": ("Offer", 150),
	"coupon": ("Coupon", 120),
}
#: Read in their own order; the rest put the most money first.
IN_ORDER = ("day", "hour", "time", "shift", "invoice")
#: Read by the clock, where half past midnight ends the evening it belongs to.
CLOCK = ("hour", "time")

FIGURES = {
	"bills": "Number of Bills",
	"qty": "Item Quantity",
	"price": "Average Price",
	"discount": "Total Discount",
	"offer_amount": "Offer Discount",
	"manual_discount": "Manual Discount",
	"loyalty": "Points Spent",
	"sales": "Sales (excl. VAT)",
	"tax": "VAT",
	"rounding": "Rounding Difference",
	"total": "Sales (incl. VAT)",
	"cost": "Cost",
	"profit": "Profit",
	"margin": "Margin %",
}
COSTED = ("cost", "profit", "margin")
ACROSS = ("payment", "shift", "order_type", "cashier", "branch", "till", "day")

#: What came off the bill: all of it, then what it was made of.
REDUCTIONS = ("discount", "offer_amount", "manual_discount", "loyalty")
NOTHING_OFF = dict.fromkeys(REDUCTIONS, 0.0)
#: Added up; the other figures are worked out from these.
SUMS = ("qty", *REDUCTIONS, "sales", "tax", "rounding", "total", "cost")
TOTAL = SUMS.index("total")

DEFAULT = {
	"group_by": ("day", "shift", "invoice", "item"),
	# Before VAT beside after it: the profit is reckoned from the first.
	"figures": ("qty", "price", "sales", "total", "cost", "profit"),
	"across": "",
}

#: Past these the answer is a file nobody reads and a server nobody else can use.
MOST_ROWS = 50000
MOST_BILLS = 150000
#: Read and added up this many bills at a time, so a year costs the memory of an evening.
BATCH = 4000
MOST_ACROSS = 31


def execute(filters=None):
	filters = frappe._dict(filters or {})
	across = _asked(filters, "across", ACROSS)
	across = across[0] if across else None
	dims = [name for name in _asked(filters, "group_by", DIMENSIONS) if name != across]
	if not dims:
		frappe.throw(_("Choose at least one column to group by."))
	figures = [name for name in FIGURES if name in _asked(filters, "figures", FIGURES)]
	message = None
	if not reporting.may_read(item_sales.COST_REPORT):
		if set(figures) & set(COSTED):
			message = item_sales._no_cost()
		figures = [name for name in figures if name not in COSTED]

	cube = _Cube(dims, across, bills="bills" in figures)
	costed = bool(set(figures) & set(COSTED))
	for bill, rows in _bills_with_rows(filters, {*dims, across}, costed=costed):
		cube.add(bill, rows)
	if cube.shared and "item" in dims:
		shared = _("A bill paid two ways is shared between its items by what each method paid.")
		message = " ".join(filter(None, (message, shared)))
	return _table(cube, figures, levels=cint(filters.levels), message=message)


def _asked(filters, name: str, known) -> list[str]:
	"""The reader's choice, or ours when none was made. Spread over nothing is a choice too."""
	given = filters.get(name)
	if given is None or (not given and name != "across"):
		given = DEFAULT[name]
	if isinstance(given, str):
		given = [part.strip() for part in given.split(",")]
	chosen = list(dict.fromkeys(part for part in given if part))
	for part in chosen:
		if part not in known:
			frappe.throw(_("There is no column named {0}.").format(frappe.utils.escape_html(part)))
	return chosen


# --------------------------------------------------------------------------- #
# Lines
# --------------------------------------------------------------------------- #


def _bills_with_rows(filters, asked: set, *, costed: bool):
	"""Each bill as ``(what it can be grouped by, its rows)``, a batch of them in memory at a time.

	Only what was asked for is read: the payments, the drawers and the cost are
	each a walk of their own over every bill of a year.
	"""
	period = reporting.window(filters)
	orders = reporting.settled_orders(filters, period, invoice_sales.ORDER_FIELDS)
	if len(orders) > MOST_BILLS:
		frappe.throw(_("{0} bills are too many for one report. Choose a shorter period.").format(len(orders)))
	credits = reporting.credit_notes(filters, period)
	drawer = shifts.drawer_finder(period.reach[0], now_datetime()) if "shift" in asked else None

	while orders or credits:
		some, orders = orders[:BATCH], orders[BATCH:]
		returned, credits = credits[:BATCH], credits[BATCH:]
		bills = invoice_sales._bills(some, returned)
		dishes: dict[str, list] = {}
		for line in item_sales._lines_of(list(bills), filters.item_group, costed=costed):
			dishes.setdefault(line.parent, []).append(line)
		paid = _paid(list(bills)) if "payment" in asked else None

		for name, bill in bills.items():
			if name not in dishes:
				continue
			at = get_datetime(bill["at"])
			about = {
				"invoice": name,
				"order_type": bill["order_type"],
				"cashier": bill["cashier"],
				"customer": bill["customer_name"],
				"branch": bill["branch"],
				"till": bill["till"],
				"table": bill["table"],
				"offer": bill.get("offer"),
				"coupon": bill.get("coupon"),
				"bill": None if bill["against"] else name,
			}
			if asked & {"day", *CLOCK}:
				day = period.day_of(bill["branch"], at)
				about |= {
					"day": str(day),
					"hour": f"{at.hour:02d}:00",
					"time": f"{at.hour:02d}:{at.minute:02d}",
					"past_midnight": at.date() > day,
				}
			if drawer:
				about["shift"] = drawer(bill["till"], bill["user"], get_datetime(bill["settled_at"]))
			rows = _of_bill(bill, dishes[name], whole=not filters.item_group, costed=costed)
			yield about, rows if paid is None else _by_payment(rows, paid.get(name))


def _of_bill(bill: dict, dishes: list, *, whole: bool, costed: bool) -> list[dict]:
	"""A bill's dishes with their money, and its rounding on a line of its own."""
	rows = []
	taken_off = []
	for dish in dishes:
		cost = {"cost": 0.0, "uncosted_qty": 0.0, "short_costed_qty": 0.0, "expected_qty": 0.0}
		if costed:
			item_sales._add_cost(cost, dish)
		# Written to the halala already: `round` only drops what adding floats leaves.
		sales, tax, qty = round(dish.net_amount or 0, 2), round(dish.vat, 2), dish.qty or 0.0
		rows.append(
			{
				"item_group": dish.item_group,
				"item": dish.item_name,
				"item_code": dish.item_code,
				"qty": qty,
				**NOTHING_OFF,
				"sales": sales,
				"tax": tax,
				"rounding": 0.0,
				"total": round(sales + tax, 2),
				"cost": cost["cost"],
			}
		)
		taken_off.append(max((dish.price_list_rate or 0.0) * qty - sales - tax, 0.0))

	if whole and bill["discount"]:
		# The bill says how much; the lines only say where it fell.
		where = taken_off if sum(taken_off) else [abs(row["total"]) for row in rows]
		for figure in REDUCTIONS:
			if bill.get(figure):
				for row, part in zip(rows, _split(bill[figure], where), strict=True):
					row[figure] = part

	left = round(bill["total"] - sum(row["total"] for row in rows), 2)
	if whole and left:
		rows.append(
			dict.fromkeys(SUMS, 0.0)
			| {
				"item_group": _("Rounding Difference"),
				"item": _("Rounding Difference"),
				"item_code": "",
				"rounding": left,
				"total": left,
			}
		)
	return rows


def _by_payment(rows: list[dict], paid: list[tuple[str, float]] | None) -> list[dict]:
	"""Each row once per payment on its bill, with its share."""
	if not paid:
		return [row | {"payment": _("No Payment", context="RPOS report")} for row in rows]
	if len(paid) == 1:
		return [row | {"payment": paid[0][0]} for row in rows]

	weights = [amount for _method, amount in paid]
	shares = [
		{figure: _split(row[figure], weights, None if figure in ("qty", "cost") else 2) for figure in SUMS}
		for row in rows
	]
	# Rounded dish by dish, a method comes out a halala off what it took. The
	# largest dish takes that, before VAT, so the bill and the method both agree.
	largest = max(shares, key=lambda share: abs(sum(share["total"])))
	for at, due in enumerate(_split(flt(sum(row["total"] for row in rows), 2), weights)):
		off = flt(due - sum(share["total"][at] for share in shares), 2)
		for figure in ("sales", "total"):
			largest[figure][at] = flt(largest[figure][at] + off, 2)
	return [
		row | {"payment": method} | {figure: share[figure][at] for figure in SUMS}
		for row, share in zip(rows, shares, strict=True)
		for at, (method, _amount) in enumerate(paid)
	]


def _split(amount: float, weights: list[float], places: int | None = 2) -> list[float]:
	"""An amount by weight, the last part taking what the rounding left."""
	whole = sum(weights)
	if not whole or not amount:
		return [amount, *[0.0] * (len(weights) - 1)]
	parts = [amount * weight / whole for weight in weights[:-1]]
	if places is not None:
		parts = [flt(part, places) for part in parts]
	last = amount - sum(parts)
	return [*parts, last if places is None else flt(last, places)]


def _paid(invoices: list[str]) -> dict[str, list[tuple[str, float]]]:
	paid: dict[str, dict[str, float]] = {}
	for row in get_all_in(
		"Sales Invoice Payment",
		filters={"parenttype": SALE, "parent": ("in", invoices)},
		fields=["parent", "mode_of_payment", "amount"],
		order_by="idx asc",
	):
		if row.amount:
			methods = paid.setdefault(row.parent, {})
			methods[row.mode_of_payment] = methods.get(row.mode_of_payment, 0.0) + abs(row.amount)
	return {name: list(methods.items()) for name, methods in paid.items()}


# --------------------------------------------------------------------------- #
# Table
# --------------------------------------------------------------------------- #


class _Sum:
	"""What a set of rows comes to."""

	__slots__ = ("across", "bills", "figures")

	def __init__(self):
		self.figures = [0.0] * len(SUMS)
		self.bills = set()
		self.across: dict[str, float] = {}

	def take(self, other: "_Sum") -> None:
		"""A line of the report into the level above it."""
		self.figures = [mine + its for mine, its in zip(self.figures, other.figures, strict=True)]
		self.bills |= other.bills
		for value, amount in other.across.items():
			self.across[value] = self.across.get(value, 0.0) + amount

	def row(self, figures: list[str], columns: list[str]) -> dict:
		got = {name: flt(value, 2) for name, value in zip(SUMS, self.figures, strict=True)}
		got["bills"] = len(self.bills)
		got["price"] = flt((got["total"] - got["rounding"]) / got["qty"], 2) if got["qty"] else 0.0
		got["profit"] = flt(got["sales"] - got["cost"], 2)
		got["margin"] = flt(got["profit"] / got["sales"] * 100, 2) if got["sales"] else 0.0
		return {name: got[name] for name in figures} | {
			f"across_{at}": flt(self.across.get(value), 2) for at, value in enumerate(columns)
		}


class _Cube:
	"""The lines of the report, each added up as its bills go by."""

	def __init__(self, dims: list[str], across: str | None, *, bills: bool):
		self.dims = dims
		self.across = across
		self.count_bills = bills
		self.lines: dict[tuple, _Sum] = {}
		self.shown: dict[tuple, dict] = {}
		#: The times, each with what it is under, that came after their day's midnight.
		self.past_midnight: set[tuple] = set()
		#: Whether a bill paid two ways was shared between its items.
		self.shared = False

	def add(self, bill: dict, rows: list[dict]) -> None:
		first = rows[0].get("payment")
		for row in rows:
			said = [row[name] if name in row else bill[name] for name in self.dims]
			# Two dishes of one name are two dishes.
			key = tuple(
				(row["item_code"] if name == "item" else value) or ""
				for name, value in zip(self.dims, said, strict=True)
			)
			line = self.lines.get(key)
			if line is None:
				if len(self.lines) == MOST_ROWS:
					frappe.throw(
						_(
							"More than {0} rows are too many for one report. Choose a shorter period or fewer columns."
						).format(MOST_ROWS)
					)
				line = self.lines[key] = _Sum()
				# A level with no name would be a total over nothing.
				nameless = _("None", context="RPOS report")
				self.shown[key] = {
					name: value or nameless for name, value in zip(self.dims, said, strict=True)
				}
			if bill.get("past_midnight"):
				self.past_midnight.update(key[: at + 1] for at, name in enumerate(self.dims) if name in CLOCK)
			figures = line.figures
			for at, figure in enumerate(SUMS):
				figures[at] += row[figure]
			if self.count_bills and bill["bill"]:
				line.bills.add(bill["bill"])
			if self.across:
				value = (row[self.across] if self.across in row else bill[self.across]) or ""
				line.across[value] = line.across.get(value, 0.0) + row["total"]
			if row.get("payment") != first:
				self.shared = True


def _table(cube: _Cube, figures: list[str], *, levels, message):
	dims, across, shown = cube.dims, cube.across, cube.shown
	total = _Sum()
	# By every prefix of the grouping: the whole of it is a line, a shorter one is
	# what its lines come to, and that money is what puts it before its neighbours.
	sums: dict[tuple, _Sum] = dict(cube.lines)
	for key, line in cube.lines.items():
		total.take(line)
		for depth in range(1, len(dims)):
			sums.setdefault(key[:depth], _Sum()).take(line)

	columns = sorted(total.across, key=lambda value: value if across in IN_ORDER else -total.across[value])
	if len(columns) > MOST_ACROSS:
		frappe.throw(
			_("{0} columns are too many side by side. Choose a shorter period.").format(len(columns))
		)

	def place(key: tuple) -> list:
		return [
			(
				key[: at + 1] in cube.past_midnight
				if name in IN_ORDER
				else -sums[key[: at + 1]].figures[TOTAL],
				str(key[at]),
			)
			for at, name in enumerate(dims)
		]

	rows = []
	before = ()
	for key in sorted(shown, key=place):
		# Each level above the line says its own total once, before what is in it.
		for depth in range(1, len(dims)) if levels else ():
			if key[:depth] != before[:depth]:
				above = {name: shown[key][name] for name in dims[:depth]}
				rows.append(above | {"indent": depth - 1} | sums[key[:depth]].row(figures, columns))
		leaf = {"indent": len(dims) - 1} if levels else {}
		rows.append(shown[key] | leaf | sums[key].row(figures, columns))
		before = key
	if rows:
		rows.append({dims[0]: _("Period Total")} | total.row(figures, columns))
	return _columns(dims, figures, columns, across), rows, message


def label_of(name: str) -> str:
	"""A dimension's or a figure's name, in the reader's language."""
	text = DIMENSIONS[name][0] if name in DIMENSIONS else FIGURES[name]
	return _(text, context="RPOS report")


def _columns(dims: list[str], figures: list[str], columns: list[str], across: str | None) -> list[dict]:
	# Plain words and no links: the last line writes its own in the first of them.
	kinds = {"bills": "Int", "qty": "Float", "margin": "Float"}
	return [
		*(
			{"fieldname": name, "label": label_of(name), "fieldtype": "Data", "width": DIMENSIONS[name][1]}
			for name in dims
		),
		*(
			{
				"fieldname": name,
				"label": label_of(name),
				"fieldtype": kinds.get(name, "Currency"),
				"width": 120,
			}
			for name in figures
		),
		*(
			{
				"fieldname": f"across_{at}",
				"label": value or _("None", context="RPOS report"),
				"fieldtype": "Currency",
				"width": 120,
			}
			for at, value in enumerate(columns)
		),
	]
