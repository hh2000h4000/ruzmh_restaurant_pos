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
from frappe.utils import cint, flt, get_datetime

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
IN_ORDER = ("day", "hour", "shift", "invoice")

FIGURES = {
	"bills": "Bills",
	"qty": "Net Quantity",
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
#: Added up; the other figures are worked out from these.
SUMS = ("qty", *REDUCTIONS, "sales", "tax", "rounding", "total", "cost")

DEFAULT = {
	"group_by": ("day", "shift", "invoice", "item"),
	# Before VAT beside after it: the profit is reckoned from the first.
	"figures": ("qty", "price", "sales", "total", "cost", "profit"),
	"across": "",
}

#: Past these the answer is a file nobody reads and a server nobody else can use.
MOST_ROWS = 20000
MOST_BILLS = 30000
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

	lines = _lines(filters, by_payment="payment" in (*dims, across), by_shift="shift" in (*dims, across))
	if any(line.get("part") for line in lines) and "item" in dims:
		shared = _("A bill paid two ways is shared between its items by what each method paid.")
		message = " ".join(filter(None, (message, shared)))
	return _table(lines, dims, figures, across, levels=cint(filters.levels), message=message)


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


def _lines(filters, *, by_payment: bool, by_shift: bool) -> list[dict]:
	"""One dict per dish on a bill, or per dish and payment when the payment is asked about."""
	period = reporting.window(filters)
	orders = reporting.settled_orders(filters, period, invoice_sales.ORDER_FIELDS)
	if len(orders) > MOST_BILLS:
		frappe.throw(_("{0} bills are too many for one report. Choose a shorter period.").format(len(orders)))
	bills = invoice_sales._bills(orders, reporting.credit_notes(filters, period))
	if not bills:
		return []

	dishes: dict[str, list] = {}
	for line in item_sales._lines_of(list(bills), filters.item_group):
		dishes.setdefault(line.parent, []).append(line)

	moments = [get_datetime(bill["settled_at"]) for bill in bills.values()]
	drawer = shifts.drawer_finder(min(moments), max(moments)) if by_shift else None
	paid = _paid(list(bills)) if by_payment else {}

	lines = []
	for name, bill in bills.items():
		if name not in dishes:
			continue
		at = get_datetime(bill["at"])
		about = {
			"day": str(period.day_of(bill["branch"], at)),
			"hour": f"{at.hour:02d}:00",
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
		if drawer:
			about["shift"] = drawer(bill["till"], bill["user"], get_datetime(bill["settled_at"]))
		rows = _of_bill(bill, dishes[name], whole=not filters.item_group)
		if by_payment:
			rows = _by_payment(rows, paid.get(name))
		lines.extend(row | about for row in rows)
	return lines


def _of_bill(bill: dict, dishes: list, *, whole: bool) -> list[dict]:
	"""A bill's dishes with their money, and its rounding on a line of its own."""
	rows = []
	taken_off = []
	for dish in dishes:
		cost = frappe._dict(cost=0.0, uncosted_qty=0.0, short_costed_qty=0.0, expected_qty=0.0)
		item_sales._add_cost(cost, dish)
		sales, tax = flt(dish.net_amount, 2), flt(dish.vat, 2)
		rows.append(
			{
				"item_group": dish.item_group,
				"item": dish.item_name,
				"item_code": dish.item_code,
				"qty": flt(dish.qty),
				**dict.fromkeys(REDUCTIONS, 0.0),
				"sales": sales,
				"tax": tax,
				"rounding": 0.0,
				"total": flt(sales + tax, 2),
				"cost": cost.cost,
			}
		)
		taken_off.append(max(flt(dish.price_list_rate) * flt(dish.qty) - sales - tax, 0.0))

	if whole:
		# The bill says how much; the lines only say where it fell.
		where = taken_off if sum(taken_off) else [abs(row["total"]) for row in rows]
		for figure in REDUCTIONS:
			if bill.get(figure):
				for row, part in zip(rows, _split(bill[figure], where), strict=True):
					row[figure] = part

	left = flt(bill["total"] - sum(row["total"] for row in rows), 2)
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
		row | {"payment": method, "part": True} | {figure: share[figure][at] for figure in SUMS}
		for row, share in zip(rows, shares, strict=True)
		for at, (method, _amount) in enumerate(paid)
	]


def _split(amount: float, weights: list[float], places: int | None = 2) -> list[float]:
	"""An amount by weight, the last part taking what the rounding left."""
	whole = sum(weights)
	if not whole:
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
		if flt(row.amount):
			methods = paid.setdefault(row.parent, {})
			methods[row.mode_of_payment] = methods.get(row.mode_of_payment, 0.0) + abs(flt(row.amount))
	return {name: list(methods.items()) for name, methods in paid.items()}


# --------------------------------------------------------------------------- #
# Table
# --------------------------------------------------------------------------- #


class _Sum:
	"""What a set of lines comes to."""

	__slots__ = ("across", "bills", "figures")

	def __init__(self):
		self.figures = dict.fromkeys(SUMS, 0.0)
		self.bills = set()
		self.across: dict[str, float] = {}

	def add(self, line: dict, across: str | None) -> None:
		for figure in SUMS:
			self.figures[figure] += line[figure]
		if line["bill"]:
			self.bills.add(line["bill"])
		if across:
			value = line[across] or ""
			self.across[value] = self.across.get(value, 0.0) + line["total"]

	def row(self, figures: list[str], columns: list[str]) -> dict:
		got = {name: flt(value, 2) for name, value in self.figures.items()}
		got["bills"] = len(self.bills)
		got["price"] = flt((got["total"] - got["rounding"]) / got["qty"], 2) if got["qty"] else 0.0
		got["profit"] = flt(got["sales"] - got["cost"], 2)
		got["margin"] = flt(got["profit"] / got["sales"] * 100, 2) if got["sales"] else 0.0
		return {name: got[name] for name in figures} | {
			f"across_{at}": flt(self.across.get(value), 2) for at, value in enumerate(columns)
		}


def _table(lines: list[dict], dims: list[str], figures: list[str], across: str | None, *, levels, message):
	total = _Sum()
	# By every prefix of the grouping: the whole of it is a line, a shorter one is
	# what its lines come to, and that money is what puts it before its neighbours.
	sums: dict[tuple, _Sum] = {}
	shown = {}
	for line in lines:
		total.add(line, across)
		# Two dishes of one name are two dishes.
		key = tuple((line["item_code"] if name == "item" else line[name]) or "" for name in dims)
		# A level with no name would be a total over nothing.
		shown[key] = {name: line[name] or _("None", context="RPOS report") for name in dims}
		for depth in range(1, len(dims) + 1):
			prefix = key[:depth]
			if prefix not in sums:
				sums[prefix] = _Sum()
			sums[prefix].add(line, across)

	if len(shown) > MOST_ROWS:
		frappe.throw(
			_("{0} rows are too many for one report. Choose a shorter period or fewer columns.").format(
				len(shown)
			)
		)
	columns = sorted(total.across, key=lambda value: value if across in IN_ORDER else -total.across[value])
	if len(columns) > MOST_ACROSS:
		frappe.throw(
			_("{0} columns are too many side by side. Choose a shorter period.").format(len(columns))
		)

	def place(key: tuple) -> list:
		return [
			(0.0 if name in IN_ORDER else -sums[key[: at + 1]].figures["total"], str(key[at]))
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
