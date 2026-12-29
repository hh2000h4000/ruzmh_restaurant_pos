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

from restaurant_pos.utils import low_stock, report_email, reporting

#: Three missed checks: the scheduler has stopped, and so has the bell.
LATE_SECONDS = 3 * 60 * 60


def execute(filters=None):
	filters = frappe._dict(filters or {})
	branches = reporting.branches(filters)
	if filters.show == "gaps":
		return _columns(gaps=True), low_stock.gaps(branches), _notes(branches)

	rows = low_stock.watched(branches) if filters.show == "all" else low_stock.low(branches)
	words = {
		low_stock.OUT: _("Out", context="RPOS report"),
		low_stock.LOW: _("Low", context="RPOS report"),
		None: _("Enough", context="RPOS report"),
	}
	return (
		_columns(),
		[{**row, "problem": words[row.state]} for row in rows],
		_notes(branches, blind=len(low_stock.gaps(branches))),
	)


def _notes(branches: list[str] | None, blind: int = 0) -> str:
	"""When it was last worked out, what it cannot say, and what else writes requests."""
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

	if blind:
		notes.append(
			_(
				"<b>{0} items cannot be watched</b>: they have no level, or are sold without a recipe. "
				"Choose «What Cannot Be Watched Yet» to see them."
			).format(blind)
		)

	for row in frappe.get_all(
		"Branch",
		filters={} if branches is None else {"name": ("in", branches)},
		fields=["name", "rpos_report_emails", report_email.LOW_STOCK],
	):
		why = report_email.missing(row)
		if why:
			notes.append(
				_("<b>The low stock email of {0} reaches nobody</b>. {1}").format(
					frappe.utils.escape_html(row.name), why
				)
			)

	if cint(frappe.db.get_single_value("Stock Settings", "auto_indent")):
		notes.append(
			_(
				"ERPNext also writes a Material Request by itself, once a day, for what reaches its level. "
				"To stop it, turn off «Raise Material Request when stock reaches re-order level» in Stock Settings."
			)
		)
	return "<br>".join(notes)


def _columns(*, gaps: bool = False) -> list[dict]:
	def column(fieldname, label, fieldtype, width, **more):
		return {"fieldname": fieldname, "label": label, "fieldtype": fieldtype, "width": width, **more}

	def qty(fieldname, label):
		return column(fieldname, label, "Float", 90)

	# What to buy and how much comes first: a phone shows only the first few.
	return [
		column("item_name", _("Item Name", context="RPOS report"), "Data", 150),
		column("problem", _("Status", context="RPOS report"), "Data", 130 if gaps else 90),
		*(
			[]
			if gaps
			else [
				qty("left", _("Left (Estimated)", context="RPOS report")),
				qty("buy", _("To Buy", context="RPOS report")),
			]
		),
		column("uom", _("Unit", context="RPOS report"), "Link", 70, options="UOM"),
		*(
			[]
			if gaps
			else [
				qty("level", _("Re-order Level", context="RPOS report")),
				qty("ordered", _("On the Way", context="RPOS report")),
				qty("requested", _("Requested", context="RPOS report")),
			]
		),
		column("warehouse", _("Warehouse", context="RPOS report"), "Link", 140, options="Warehouse"),
		column("item", _("Item", context="RPOS report"), "Link", 130, options="Item"),
	]
