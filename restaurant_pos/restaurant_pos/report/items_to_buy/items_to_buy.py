# Copyright (c) 2026, RPOS and contributors
# For license information, please see license.txt

"""What to buy, from what is left after today's sales (`D-479`).

The same rows the bell and the mail are made of (`utils/low_stock`), so the list
a manager shops from cannot disagree with the message that sent them to it.

Refs: FR-11.2, D-479
"""

import frappe
from frappe import _
from frappe.utils import cint, get_datetime, now_datetime, pretty_date, time_diff_in_seconds

from restaurant_pos.utils import low_stock

#: Three missed checks: the scheduler has stopped, and so has the bell.
LATE_SECONDS = 20 * 60


def execute(filters=None):
	filters = frappe._dict(filters or {})
	if filters.show == "gaps":
		return _columns(gaps=True), low_stock.gaps(filters.branch), _notes()

	rows = low_stock.watched(filters.branch) if filters.show == "all" else low_stock.low(filters.branch)
	words = {
		low_stock.OUT: _("Out", context="RPOS report"),
		low_stock.LOW: _("Low", context="RPOS report"),
		None: _("Enough", context="RPOS report"),
	}
	return _columns(), [{**row, "problem": words[row.state]} for row in rows], _notes()


def _notes() -> str:
	"""When it was last worked out, and what else may be writing requests."""
	checked = low_stock.last_checked()
	if not checked or time_diff_in_seconds(now_datetime(), get_datetime(checked)) > LATE_SECONDS:
		notes = [
			_(
				"<b>The automatic check is not running</b>, so the bell and the email say nothing. "
				"The figures here are right now's. Check that the scheduler is on."
			)
		]
	else:
		notes = [_("Last automatic check: {0}.").format(pretty_date(checked))]

	if cint(frappe.db.get_single_value("Stock Settings", "auto_indent")):
		notes.append(
			_(
				"ERPNext also writes a Material Request by itself, once a day, for what reaches its level. "
				"To stop it, turn off «Raise Material Request when stock reaches re-order level» in Stock Settings."
			)
		)
	return "<br>".join(notes)


def _columns(*, gaps: bool = False) -> list[dict]:
	def qty(fieldname, label, width=110):
		return {"fieldname": fieldname, "label": label, "fieldtype": "Float", "width": width}

	return [
		{
			"fieldname": "item",
			"label": _("Item", context="RPOS report"),
			"fieldtype": "Link",
			"options": "Item",
			"width": 200,
		},
		{
			"fieldname": "item_name",
			"label": _("Item Name", context="RPOS report"),
			"fieldtype": "Data",
			"width": 180,
		},
		{
			"fieldname": "problem",
			"label": _("Status", context="RPOS report"),
			"fieldtype": "Data",
			"width": 150,
		},
		*(
			[]
			if gaps
			else [
				qty("left", _("Left (Estimated)", context="RPOS report"), 130),
				qty("level", _("Re-order Level", context="RPOS report")),
				qty("ordered", _("On the Way", context="RPOS report")),
				qty("requested", _("Requested", context="RPOS report")),
				qty("buy", _("To Buy", context="RPOS report")),
			]
		),
		{
			"fieldname": "uom",
			"label": _("Unit", context="RPOS report"),
			"fieldtype": "Link",
			"options": "UOM",
			"width": 80,
		},
		{
			"fieldname": "warehouse",
			"label": _("Warehouse", context="RPOS report"),
			"fieldtype": "Link",
			"options": "Warehouse",
			"width": 180,
		},
	]
