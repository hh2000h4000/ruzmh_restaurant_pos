# Copyright (c) 2026, RPOS and contributors
# For license information, please see license.txt

"""The day that closes itself, at the hour its branch chose (`D-469`).

A manager who goes home without closing leaves the sales out of the books and
two evenings in one Z. Foodics ends the day itself at an hour the owner picks,
Toast at a cutoff; Toast asks separately what happens to a bill still open.

**The same close a manager presses** — `shift.close_day`, which carries open
bills over, settles the drawers uncounted, prints the Z and posts the sales.
Only who asked is different, and the record says so.

**One try for each time the clock passes the hour.** A day refused for its open
drawer or bills at four must not close itself at eleven, mid-service, the moment the last
of them is paid. The office is told, and the next try is the next night.

Refs: FR-8.2, D-105, D-156, D-178, D-469
"""

from datetime import datetime, timedelta

import frappe
from frappe import _
from frappe.utils import get_datetime, now_datetime

from restaurant_pos.utils import bell, shift

#: Later than this — the server was off, or the hour was just set — a branch
#: that is selling is left to finish.
LATE = timedelta(hours=1)


def close_due() -> None:
	"""Every few minutes: close each open day whose branch's hour has passed."""
	now = now_datetime()
	for branch in frappe.get_all(
		"Branch",
		filters={"rpos_auto_close_day": 1},
		fields=[
			"name",
			"rpos_auto_close_at",
			"rpos_auto_close_drawers",
			"rpos_auto_close_over_orders",
		],
	):
		# Midnight is a time of its own; only an empty one is none.
		if branch.rpos_auto_close_at is None:
			continue
		hour = last_passed(branch.rpos_auto_close_at, now)
		for day in frappe.get_all(
			"Restaurant Shift",
			filters={"branch": branch.name, "status": "open", "opened_at": ("<", hour)},
			fields=["name", "auto_close_tried_at"],
		):
			if not day.auto_close_tried_at or get_datetime(day.auto_close_tried_at) < hour:
				_close(day.name, branch, hour, now)


def last_passed(time_of_day: timedelta, now: datetime) -> datetime:
	"""The latest moment the clock showed ``time_of_day``."""
	today = datetime.combine(now.date(), datetime.min.time()) + time_of_day
	return today if today <= now else today - timedelta(days=1)


def _close(day: str, branch, hour: datetime, now: datetime) -> None:
	"""One day, whole or not at all, and the office hears which."""
	try:
		# Somebody closing it by hand this very minute comes first.
		if frappe.db.get_value("Restaurant Shift", day, "status", for_update=True) != "open":
			return
		if now - hour > LATE and _sold_since(day, hour):
			frappe.throw(_("The branch was still selling after the closing hour."))
		# A count nobody made is the owner's to accept, not ours (`D-470`).
		drawers = shift._tills_of(day, status="Open")
		if drawers and not branch.rpos_auto_close_drawers:
			frappe.throw(_("{0} drawers are still open. Count and close them.").format(len(drawers)))
		done = shift.close_day(shift_name=day, force=bool(branch.rpos_auto_close_over_orders), automatic=True)
	except Exception as error:
		frappe.db.rollback()
		frappe.clear_messages()
		if not isinstance(error, frappe.ValidationError):
			frappe.log_error(
				title="RPOS automatic day close", reference_doctype="Restaurant Shift", reference_name=day
			)
		subject = _("The day of {0} was not closed automatically").format(branch.name)
		detail = str(error)
	else:
		subject = _("The day of {0} was closed automatically").format(branch.name)
		detail = _("Drawers closed without a count: {0}. Open orders carried over: {1}.").format(
			len(done["closed_tills"]), done["report"]["orders"]["still_open"]
		)

	frappe.db.set_value("Restaurant Shift", day, "auto_close_tried_at", now, update_modified=False)
	bell.ring_office("Restaurant Shift", day, subject, detail)
	# Each branch stands alone: the next one failing must not undo this close.
	frappe.db.commit()  # nosemgrep


def _sold_since(day: str, hour: datetime) -> bool:
	return bool(frappe.db.exists("Restaurant Order", {"restaurant_shift": day, "creation": (">", hour)}))
