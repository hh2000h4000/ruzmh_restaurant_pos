# Copyright (c) 2026, RPOS and contributors
# For license information, please see license.txt

"""What was sold stays sold, whatever happens to its card afterwards (`D-508`).

A dish comes off the menu by disabling its item, and that is done at any hour:
with a bill for it still open, or the day it was sold on not posted yet. ERPNext
takes no document that names a disabled item, or one past its end of life, so
the day's sales stayed out of the accounts until somebody enabled it again. The
demo tried one batch sixty times.

ERPNext asks the item's own row, in two places and with no flag to say
otherwise. So the row is opened for the length of the call and put back: the
same transaction, seen by nobody else, and a day with no such item writes
nothing. Selling it again is refused where it is ordered (`utils/order`).

Refs: D-313, D-508
"""

from contextlib import contextmanager

import frappe
from frappe.utils import getdate

from restaurant_pos.utils.bulk import get_all_in

FIELDS = ["disabled", "end_of_life"]


@contextmanager
def still_accepted(items):
	"""Let ERPNext take a document that names ``items``, which were sold already."""
	withdrawn = [
		row
		for row in get_all_in("Item", filters={"name": ("in", sorted(set(items)))}, fields=["name", *FIELDS])
		if row.disabled or (row.end_of_life and getdate(row.end_of_life) <= getdate())
	]
	for row in withdrawn:
		_set(row.name, {"disabled": 0, "end_of_life": None})
	try:
		yield
	finally:
		for row in withdrawn:
			_set(row.name, {field: row[field] for field in FIELDS})


def _set(item: str, values: dict) -> None:
	frappe.db.set_value("Item", item, values, update_modified=False)
