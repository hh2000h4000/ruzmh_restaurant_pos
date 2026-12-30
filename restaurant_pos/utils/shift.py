# Copyright (c) 2026, RPOS and contributors
# For license information, please see license.txt

"""The business day, and the tills that work inside it (FR-8.1..8.3, D-047).

**Two levels, because they answer two questions.**

* A **till session** is one cashier, one terminal, one drawer. It answers *who
  had the money and what is the difference*. Several in a day.
* A **business day** is the branch. It answers *what did we take today* — the
  revenue, the tax, the Z-report. One per branch per day.

Merging them fails in one direction or the other. Day only, and two cashiers
share a single count so a shortage cannot be pinned on anybody. Till only, and
three cashiers make three "days" with no boundary for the books.

**The till session is ERPNext's, not ours.** ``POS Opening Entry`` and
``POS Closing Entry`` are keyed on ``pos_profile`` + ``user``, and
``POS Closing Entry Detail`` is literally *mode of payment · opening · expected
· closing · difference*. That is a till session field for field, so there is
nothing to invent: our till session **is** the opening entry, with a link back
to the day it belongs to. The count then shows up in ERPNext's own POS reports.

ERPNext has no business-day document for POS — its day is a posting date — so
that level stays ``Restaurant Shift``.

**Credit never enters the count** (``D-029``, ``D-046``). A delivery platform
has already taken the customer's money; nothing of it is in the drawer. It is
reported and excluded from the reconciliation, or every close would show a
shortfall the size of the day's app orders and the variance figure would come
to mean nothing.

Refs: FR-8.1, FR-8.2, FR-8.3, BR-040..BR-045, D-029, D-046, D-047
"""

from itertools import chain

import frappe
from frappe import _
from frappe.utils import cint, flt, format_datetime, now_datetime, nowdate, nowtime

from restaurant_pos.utils import (
	availability,
	cash_movement,
	gift_card,
	printing,
	report_email,
	reporting,
	terminal_branch,
)
from restaurant_pos.utils.bulk import get_all_in
from restaurant_pos.utils.order import (
	branch_of_profile,
	discard_empty,
	is_blank,
	profiles_in,
	table_section_branch,
)
from restaurant_pos.utils.payment import is_cash, is_credit_method
from restaurant_pos.utils.permissions import (
	assert_permission,
	server_rights,
	validate_branch_access,
)
from restaurant_pos.utils.sale_doc import SALE, SALE_ITEM
from restaurant_pos.utils.totals import money

#: An order still on the floor. Closing over one strands a bill nobody can pay.
OPEN_ORDER_STATUSES = availability.OPEN

#: An order that has ended — paid or cancelled — and so counts where it ended.
ENDED_ORDER_STATUSES = ("closed", "cancelled")

#: What a report reads from each order.
REPORT_FIELDS = (
	"name",
	"order_type",
	"status",
	"total_amount",
	"discount_amount",
	"sales_invoice",
	"cashier",
)


# --------------------------------------------------------------------------- #
# What the screen asks first
# --------------------------------------------------------------------------- #


def shift_state(pos_profile: str) -> dict:
	"""Both levels in one answer, because the screen shows both at once."""
	profile = _profile(pos_profile)
	validate_branch_access(profile.branch)

	day = _open_day(profile)
	till = _open_till(profile)

	return {
		"branch": profile.branch,
		"shift_type": profile.branch_shift_type,
		"settlement_required": bool(profile.settlement_required),
		"day": _day_state(day),
		"till": _till_state(till),
	}


def _day_state(day) -> dict:
	if not day:
		return {"open": False}

	return {
		"open": True,
		"shift": day.name,
		"title": day.title,
		"opened_by": day.opened_by,
		"opened_by_name": frappe.db.get_value("User", day.opened_by, "full_name"),
		"opened_at": day.opened_at,
		"is_mine": day.opened_by == frappe.session.user,
	}


def _till_state(till) -> dict:
	if not till:
		return {"open": False}

	return {
		"open": True,
		"entry": till.name,
		"user": till.user,
		"user_name": frappe.db.get_value("User", till.user, "full_name"),
		"opened_at": till.period_start_date,
		"is_mine": till.user == frappe.session.user,
	}


# --------------------------------------------------------------------------- #
# The business day
# --------------------------------------------------------------------------- #


def open_day(*, pos_profile: str, title: str | None = None) -> dict:
	"""Start the branch's day (FR-8.1, BR-040).

	One per branch: a second would split the day's takings across two reports,
	neither of which balances. A terminal arriving later joins the open one.
	"""
	assert_permission("can_open_shift")

	profile = _profile(pos_profile)
	validate_branch_access(profile.branch)
	assert_enabled(profile)

	existing = _open_day(profile)
	if existing:
		_point_terminal_at(pos_profile, existing.name)
		return {"shift": existing.name, "joined": True}

	day = frappe.get_doc(
		{
			"doctype": "Restaurant Shift",
			"title": title or _("Day {0}").format(nowdate()),
			"branch": profile.branch,
			"shift_date": nowdate(),
			"shift_type": "full_day",
			"status": "open",
			"opened_by": frappe.session.user,
			"opened_at": now_datetime(),
		}
	)
	day.insert(ignore_permissions=True)

	_point_terminal_at(pos_profile, day.name)
	return {"shift": day.name, "joined": False}


def close_day(
	*, shift_name: str, force: bool = False, pos_profile: str | None = None, automatic: bool = False
) -> dict:
	"""End of day (FR-8.2, BR-043, BR-045).

	Any till still open under it is closed first, at its expected figures. A day
	that ended while a drawer was open would leave a count nobody ever made, and
	the cashier who left is not coming back to make it.

	``automatic`` is the branch's own hour closing it (`D-469`), never a request.
	"""
	day = frappe.get_doc("Restaurant Shift", shift_name)
	validate_branch_access(day.branch)

	if day.status == "closed":
		frappe.throw(_("Day {0} is already closed.").format(shift_name))

	assert_permission("can_close_shift")
	# BR-045 — somebody else's day is not yours to end.
	if day.opened_by != frappe.session.user:
		assert_permission("can_close_others_shift")

	# **The branch decides** (`D-105`). A bill still open at closing time is an
	# ordinary evening in one restaurant and an incident in another: a table that
	# walked out, or a tab that genuinely runs past midnight. With the setting on
	# the day waits for them; with it off they carry over and stay fully
	# editable tomorrow.
	report = summarise(shift_name)
	still_open = report["orders"]["still_open"]

	if still_open and _must_finish_orders(day.branch):
		# **And the way past it is a right, not a tick box** (`D-156`). It was a
		# tick box: the screen drew "close the day anyway" beside the count for
		# whoever was standing there, and `can_close_shift` ships **on** for a
		# plain cashier — so the branch setting was a suggestion. A day closed
		# over bills nobody meant to carry cannot be undone.
		if not force:
			frappe.throw(
				_("{0} orders are still open on this day.").format(still_open),
				frappe.ValidationError,
			)

		assert_permission("can_close_day_with_open_orders")

	# **And a branch that carries them over is told the number, not refused it**
	# (`D-158`). A ceiling stood here for an hour and the user was right to
	# reject it: a pile of carried bills makes the till's list slow, and ending
	# the business day is an accounting act. Refusing one for the other stops a
	# manager closing their day at two in the morning over a list that is merely
	# long — a fault we would have caused, worse than the four seconds we would
	# have prevented.

	for blank in _blank_orders(shift_name):
		discard_empty(blank)

	closed_tills = []
	for entry in _tills_of(shift_name, status="Open"):
		closed_tills.append(close_till(opening_entry=entry, closing_the_day=True)["closing_entry"])

	# Re-read: closing the tills is what settled their counts.
	report = summarise(shift_name)

	day.status = "closed"
	day.closed_by = frappe.session.user
	day.closed_at = now_datetime()
	day.closed_automatically = cint(automatic)
	day.z_number = _next_z_number(day.branch)
	day.total_sales = report["sales"]
	day.total_orders = report["orders"]["closed"]
	day.total_voids = report["voids"]
	# `05` asks for it "calculated at close" and nothing wrote it: a day that
	# refunded money read 0.00 on its own record (found in the full-day run).
	day.total_returns = report["returns"]
	day.settlement_data = frappe.as_json({"report": report, "tills": closed_tills})
	day.flags.rpos_closing_day = True
	day.save(ignore_permissions=True)

	# Read before the loop below clears them: an audit row names the terminal an
	# action happened on, and by the time the sweep runs none of these still
	# points at the day.
	terminals = frappe.get_all("POS Profile", filters={"restaurant_shift": shift_name}, pluck="name")

	# The terminal stops selling the moment the day ends (BR-044).
	for profile in terminals:
		frappe.db.set_value("POS Profile", profile, "restaurant_shift", None, update_modified=False)

	# **And the people, like the drawers** (`D-178`). The paragraph above says a
	# day that ended over an open till leaves a count nobody made; a day that
	# ended over an open clock-in leaves hours nobody worked, running until
	# somebody notices. The manager closing the day is the only thing in the
	# building that knows the shift is over.
	from restaurant_pos.utils import attendance

	# The terminal it was closed from, when the caller knows it; otherwise one
	# of the day's own. An audit row requires a terminal, and a branch with one
	# till — which is most of them — loses nothing to the fallback.
	sent_home = attendance.clock_out_everyone(
		day.branch,
		at=day.closed_at,
		pos_profile=pos_profile or (terminals[0] if terminals else None),
	)

	# **And the bookings nobody came for** (`D-191`). The same moment and the
	# same reason as the clock-ins above: the evening is over, and only the
	# person closing the day knows it. Marked as the system's, not a host's.
	from restaurant_pos.utils import reservation

	no_shows = reservation.close_out(day.branch, at=day.closed_at)

	# **And what was "finished today" is on the menu again tomorrow** (`D-322`).
	availability.start_the_day_clean(day.branch)

	# **And its Z on paper** (`D-219`), from the terminal it was closed at. The
	# drawers swept up above print none of their own: nobody counted them, and the
	# day's page lists them with that said.
	closing_terminal = pos_profile or (terminals[0] if terminals else None)
	if closing_terminal:
		printing.queue_report(closing_terminal, shift=day.name)
	report_email.queue(day.branch, shift=day.name)

	# **And the day's sales go to the books** (`D-313`) — after this request has
	# committed, and in the background: the person closing the day goes home, and
	# a posting that fails is tried again and said in the bell, not on their screen.
	frappe.enqueue(
		"restaurant_pos.utils.posting.post_branch",
		queue="long",
		enqueue_after_commit=True,
		branch=day.branch,
		shift=day.name,
	)

	return {
		"shift": day.name,
		"report": report,
		"closed_tills": closed_tills,
		"clocked_out": sent_home,
		"no_shows": no_shows,
	}


# --------------------------------------------------------------------------- #
# The till session
# --------------------------------------------------------------------------- #


def open_till(*, pos_profile: str, opening_floats: dict | None = None) -> dict:
	"""Take the drawer (FR-8.1 step 3).

	Opens the day too if nobody has: the first cashier of the morning should
	press one button, not two, and the day is implied by there being a till.

	``Branch.shift_type`` decides whether a second drawer may be open at once —
	``multi`` gives every cashier their own, ``single`` shares one and the next
	cashier joins it (BR-041).
	"""
	assert_permission("can_open_shift")

	profile = _profile(pos_profile)
	validate_branch_access(profile.branch)
	assert_enabled(profile)

	day = _open_day(profile)
	if not day:
		opened = open_day(pos_profile=pos_profile)
		day = frappe.db.get_value(
			"Restaurant Shift", opened["shift"], ["name", "branch", "opened_by"], as_dict=True
		)
	else:
		_point_terminal_at(pos_profile, day.name)

	existing = _open_till(profile)
	if existing:
		if profile.branch_shift_type == "single" or existing.user == frappe.session.user:
			return {"entry": existing.name, "shift": day.name, "joined": True}

		frappe.throw(
			_("{0} still has the till open. Close it before taking over.").format(
				frappe.db.get_value("User", existing.user, "full_name") or existing.user
			)
		)

	# **One drawer to a person at a time** (`D-218`), as Odoo holds one session per
	# user. A cashier answerable for a drawer at the far end of the counter — or
	# at another branch, as the user found — cannot also answer for this one, and
	# the first stays open with nobody standing at it. Said by name, because the
	# drawer on this terminal is not the one in the way. A shared drawer too:
	# ERPNext refuses its opener a second one, and does not say where (`D-483`).
	for held in _drawers_of(frappe.session.user):
		if held.pos_profile != pos_profile:
			frappe.throw(
				_(
					"You have a drawer still open on {0} in {1}, since {2}. Close it there, then open one here."
				).format(held.pos_profile, terminal_branch.branch_of(held.pos_profile), till_opened_at(held))
			)

	entry = frappe.get_doc(
		{
			"doctype": "POS Opening Entry",
			"period_start_date": now_datetime(),
			"posting_date": nowdate(),
			"company": profile.company,
			"pos_profile": pos_profile,
			"user": frappe.session.user,
			"rpos_restaurant_shift": day.name,
			"balance_details": [
				{"mode_of_payment": method, "opening_amount": amount}
				for method, amount in _clean_floats(opening_floats).items()
			]
			# The child table is mandatory, so a shop that keeps no float still
			# says so rather than being unable to open a drawer at all.
			or [{"mode_of_payment": _default_method(pos_profile), "opening_amount": 0}],
		}
	)
	entry.insert(ignore_permissions=True)
	entry.submit()

	# The float has to go in, so the drawer has to open (`D-093`).
	printing.open_drawer(pos_profile, reason="shift opened")

	return {"entry": entry.name, "shift": day.name, "joined": False}


def close_till(
	*,
	opening_entry: str,
	counted: dict | None = None,
	variance_reason: str | None = None,
	closing_the_day: bool = False,
) -> dict:
	"""Hand the drawer back, and account for it (FR-8.2, BR-042, BR-043).

	``closing_the_day`` is the end-of-day sweep closing a drawer its cashier
	left open: it settles at the expected figures rather than demanding a count
	from somebody who is not there.
	"""
	entry = frappe.get_doc("POS Opening Entry", opening_entry)
	profile = _profile(entry.pos_profile)
	validate_branch_access(profile.branch)

	if entry.status != "Open":
		frappe.throw(_("This till session is already closed."))

	if not closing_the_day:
		assert_permission("can_close_shift")
		# BR-045 — a drawer that was not in your hands is not yours to count.
		if entry.user != frappe.session.user:
			assert_permission("can_close_others_shift")

	report = summarise_till(opening_entry)
	wants_count = bool(profile.settlement_required) and not closing_the_day
	settlement = _reconcile(report, counted, wants_count=wants_count)

	# **Any method, not the sum of them** (`D-449`): a cash bill closed as card
	# leaves the notes over and the slips short by the same figure.
	if any(row["variance"] for row in settlement["methods"]) and not (variance_reason or "").strip():
		frappe.throw(_("Enter a reason for the difference before closing."))

	closing = frappe.get_doc(
		{
			"doctype": "POS Closing Entry",
			"period_start_date": entry.period_start_date,
			"period_end_date": now_datetime(),
			"posting_date": nowdate(),
			"posting_time": nowtime(),
			"company": entry.company,
			"pos_profile": entry.pos_profile,
			"user": entry.user,
			"pos_opening_entry": entry.name,
			"rpos_not_counted": cint(not wants_count),
			"payment_reconciliation": [
				{
					"mode_of_payment": row["method"],
					"opening_amount": row["opening"],
					"expected_amount": row["expected"],
					"closing_amount": row["counted"] if row["counted"] is not None else row["expected"],
					"difference": row["variance"] or 0,
				}
				for row in settlement["methods"]
			],
			# Deliberately empty: our sales are Sales Invoices with `is_pos`, not
			# POS Invoices (D-022), so there is nothing for ERPNext to
			# consolidate — they are submitted and settled already. Verified that
			# ERPNext submits the entry without them.
			"pos_invoices": [],
			**_booked_totals(entry),
		}
	)
	closing.insert(ignore_permissions=True)

	# **The drawer could not be handed back by the person holding it** (`D-157`).
	# Submitting reaches ERPNext's `update_opening_entry`, which loads the
	# `POS Opening Entry` fresh and **saves it as whoever is standing there** —
	# and no POS role has desk rights on an accounting document, by design
	# (`08_Security.md` §1). So every real cashier died here on a bare
	# `PermissionError`, and with them every end of day, because closing the day
	# sweeps up the drawers first. Invisible to the suite: every test here ran as
	# Administrator, who passes every check on the first line.
	#
	# The entry above is inserted **before** the borrowing, so it still carries
	# the cashier's name. Same door as `D-144`, and the narrowest one that opens.
	with server_rights():
		closing.submit()

	if (variance_reason or "").strip():
		# Written after submit rather than before: ERPNext's closing entry has no
		# field of its own for it, so this is our custom field (BR-043).
		frappe.db.set_value(
			"POS Closing Entry",
			closing.name,
			"rpos_variance_reason",
			variance_reason.strip(),
			update_modified=False,
		)

	# **Its Z on paper** (`D-219`) — the count and its difference, printed at the
	# moment they were made. Not for a drawer the day's close sweeps up: nobody
	# counted it, and the day prints its own page.
	if not closing_the_day:
		printing.queue_report(entry.pos_profile, opening_entry=entry.name)
	report_email.queue(profile.branch, opening_entry=entry.name, swept=closing_the_day)

	return {
		"closing_entry": closing.name,
		"opening_entry": entry.name,
		"settlement": settlement,
		"report": report,
	}


# --------------------------------------------------------------------------- #
# Reporting
# --------------------------------------------------------------------------- #


def summarise(shift_name: str) -> dict:
	"""The day's report (FR-8.3).

	Read-only, and the single source for the screen, the printed report and the
	closing comparison — three tellings of one day must not differ.
	"""
	day = frappe.get_doc("Restaurant Shift", shift_name)
	validate_branch_access(day.branch)
	return day_report(day)


def day_report(day) -> dict:
	"""The same figures behind a caller's own guard: the desk's `Business Days` (`D-468`)."""
	shift_name = day.name

	# **Money counts in the day it moved** (`D-217`). A bill counts where it was
	# paid or cancelled and a refund where it was made — not in the day that
	# opened the bill. Chosen by that day, a bill carried from yesterday and paid
	# today was in no report at all, and a refund on an old sale landed in a day
	# already closed while the cash left today's drawer.
	#
	# **The open ones stay the day's own**: they are what may hold its close.
	window = [day.opened_at, day.closed_at or now_datetime()]
	blank = {order.name for order in _blank_orders(shift_name)}
	still_on_floor = [
		row
		for row in frappe.get_all(
			"Restaurant Order",
			filters={"restaurant_shift": shift_name, "status": ("in", OPEN_ORDER_STATUSES)},
			fields=[*REPORT_FIELDS, "daily_number", "table"],
			order_by="creation",
		)
		if row.name not in blank
	]
	orders = _ended_in(window, branch=day.branch) + still_on_floor
	refunds = _refunds_in(window, pos_profile=("in", profiles_in(day.branch)))
	# **And what entered its drawers with no bill behind it** (`D-338`): a gift card
	# sold, cash put in or taken out. The drawer's own report counted them and the
	# day's did not, so a day that sold a 100 card for cash said 100 less than its
	# drawers held between them.
	tills = _tills_of(shift_name, status=("in", ("Open", "Closed")))
	report = _report(
		day,
		orders,
		opening={},
		refunds=refunds,
		moved=cash_movement.totals_of(*tills),
		cards_sold=gift_card.takings_of(*tills),
	)

	# What an open bill means here, so the screen can say the right thing about
	# it (`D-156`). A till that offers a way past a rule this branch does not
	# have — or hides the reason for one it does — is guessing on the cashier's
	# behalf. The screen only draws it; this decides it.
	still_open = report["orders"]["still_open"]

	# **Which ones**, or «1 still open» sends somebody looking for it (`D-498`).
	report["open_orders"] = [
		{
			"name": row.name,
			"daily_number": row.daily_number,
			"order_type": row.order_type,
			"title_ar": frappe.get_cached_value("Restaurant Order Type", row.order_type, "title_ar"),
			"table": row.table,
			"amount": money(row.total_amount),
		}
		for row in still_on_floor
	]
	report["must_finish_orders"] = _must_finish_orders(day.branch)
	report["blocked_by_open_orders"] = bool(still_open and report["must_finish_orders"])
	# **A warning, and never a refusal** (`D-158`). The day closes either way;
	# this only decides whether the screen mentions the pile it is carrying.
	report["carrying_too_many"] = _carrying_too_many(day.branch, still_open)
	report["carry_over_warning_at"] = _carry_over_warning_at(day.branch)

	# **Who is still on the clock, said before the day is closed** (`D-178`).
	# Closing it sends them home, and a manager should read that on the screen
	# they press the button on rather than discover it in a payroll report.
	from restaurant_pos.utils import attendance

	report["on_duty"] = len(attendance.on_duty_in(day.branch))
	report["tills"] = _counted_tills(_tills_of(shift_name, status="Closed"))
	# **And the drawers nobody has counted** (`D-356`). Closing the day closes
	# them at their expected figures, which is right — the cashier who went home
	# is not coming back to count — but the screen said nothing of it: a manager
	# at one till closed the other till's drawer uncounted, and a shortage in it
	# was never going to be seen. Named here, so the screen can say whose.
	report["open_tills"] = [
		{
			"pos_profile": entry.pos_profile,
			"user": frappe.db.get_value("User", entry.user, "full_name") or entry.user,
			"since": entry.period_start_date,
		}
		for entry in frappe.get_all(
			"POS Opening Entry",
			filters={"rpos_restaurant_shift": shift_name, "status": "Open", "docstatus": 1},
			fields=["pos_profile", "user", "period_start_date"],
			order_by="period_start_date",
		)
	]
	return report


def _blank_orders(shift_name: str) -> list:
	"""Bills of this day that were opened and never had anything on them (`D-498`).

	Not a sale to finish: they do not hold the day, and its close cancels them.
	"""
	names = frappe.get_all(
		"Restaurant Order",
		filters={"restaurant_shift": shift_name, "status": "draft", "total_amount": 0},
		pluck="name",
	)
	return [doc for name in names if is_blank(doc := frappe.get_doc("Restaurant Order", name))]


def _booked_totals(entry) -> dict:
	"""The drawer's sales as ERPNext's own closing adds them up (`D-473`).

	Sales and refunds together, net, VAT by account and quantity — read off the
	invoices, before any rounding, exactly as `make_closing_entry_from_opening`
	fills these fields.
	"""
	orders, refunds = settled_by(entry)
	names = [row.sales_invoice for row in orders if row.status == "closed" and row.sales_invoice] + refunds
	booked = {"grand_total": 0.0, "net_total": 0.0, "total_taxes_and_charges": 0.0, "total_quantity": 0.0}
	if not names:
		return booked

	submitted = {"docstatus": 1}
	for row in get_all_in(
		SALE,
		filters={"name": ("in", names), **submitted},
		fields=["grand_total", "net_total", "total_taxes_and_charges", "total_qty"],
	):
		booked["grand_total"] += flt(row.grand_total)
		booked["net_total"] += flt(row.net_total)
		booked["total_taxes_and_charges"] += flt(row.total_taxes_and_charges)
		booked["total_quantity"] += flt(row.total_qty)

	taxes: dict[str, float] = {}
	for row in get_all_in(
		"Sales Taxes and Charges",
		filters={"parent": ("in", names), "parenttype": SALE, **submitted},
		fields=["account_head", "tax_amount_after_discount_amount"],
	):
		taxes[row.account_head] = taxes.get(row.account_head, 0.0) + flt(row.tax_amount_after_discount_amount)

	return {
		**{field: money(value) for field, value in booked.items()},
		"taxes": [{"account_head": head, "amount": money(amount)} for head, amount in taxes.items()],
	}


def summarise_till(opening_entry: str) -> dict:
	"""One drawer's takings (FR-8.3).

	**Attributed by cashier and time**, which is how ERPNext scopes a closing
	entry too: the orders this user settled on this terminal since the drawer was
	taken. An order carries no link to the session — it is created before anybody
	knows which drawer will settle it.

	A bill still open counts in no drawer, by design: it has taken no money, and
	it belongs to the floor until somebody settles it. The **day's** report is
	where an open bill is counted, and that is the report that refuses to close
	over one (`summarise`).
	"""
	entry = frappe.get_doc("POS Opening Entry", opening_entry)
	day = frappe.db.get_value(
		"Restaurant Shift",
		entry.get("rpos_restaurant_shift"),
		["name", "branch", "status", "opened_by", "opened_at", "closed_at"],
		as_dict=True,
	)

	# `summarise` above checks the branch and this did not, which let a cashier
	# restricted to one branch read another branch's takings by naming its
	# opening entry — and pop that branch's drawer, since `get_till_summary`
	# opens it as it answers (`D-093`). Taken from the profile rather than the
	# day, so it still holds when the entry predates the shift link.
	validate_branch_access(day.branch if day else _profile(entry.pos_profile).branch)

	orders, refunds = settled_by(entry)

	opening = {row.mode_of_payment: flt(row.opening_amount) for row in entry.balance_details}
	report = _report(
		day or frappe._dict(name=None, branch=None, status=None),
		orders,
		opening,
		refunds=refunds,
		moved=cash_movement.totals_of(entry.name),
		cards_sold=gift_card.takings_of(entry.name),
	)
	report["movements"] = _movements_of(entry.name)
	report["entry"] = entry.name
	report["user"] = entry.user
	report["opened_at"] = entry.period_start_date
	# Its count, once there is one — what its Z report prints (`D-219`).
	report["tills"] = _counted_tills([entry.name]) if entry.status == "Closed" else []
	return report


def settled_by(entry) -> tuple[list, list[str]]:
	"""The bills one drawer settled, and the refunds paid out of it."""
	# **What this drawer settled, not what was opened while it stood** (`D-188`).
	#
	# The docstring above has always said "settled" and the filter said
	# `opened_at`, which are the same thing only while one cashier opens and
	# closes every bill themselves. A bill opened at eleven and paid at three,
	# after the drawer changed hands, was **in no drawer's figures at all**: too
	# early for the one holding the notes, and its opener's drawer was counted
	# and closed hours before the money arrived.
	#
	# `cashier` is now whoever took the money, so the pair finally agree.
	#
	# **And whichever day opened the bill** (`D-217`). This also filtered on the
	# drawer's own day, so a bill carried from yesterday and paid into this drawer
	# was in no drawer's figures — the notes were in it, and the count came up
	# short by exactly that bill. Refunds likewise: the ones this cashier paid out
	# at this terminal while the drawer stood, against a sale of any age.
	#
	# **Unless the drawer is shared** (`BR-041`, `D-218`). In a `single` branch the
	# next cashier joins the drawer already open, so it holds what every one of
	# them took — and counting only the opener's name left the rest of the notes
	# in the drawer and out of what it was expected to hold.
	period = [entry.period_start_date, _period_end(entry)]
	shared = _profile(entry.pos_profile).branch_shift_type == "single"
	orders = _ended_in(period, pos_profile=entry.pos_profile, **({} if shared else {"cashier": entry.user}))
	refunds = _refunds_in(period, pos_profile=entry.pos_profile, **({} if shared else {"owner": entry.user}))
	return orders, refunds


def drawer_finder(first, last):
	"""`settled_by` asked the other way round: which drawer did this bill go through?

	Returns ``find(till, user, at)``. For a report that walks thousands of bills:
	the drawers standing between the two moments are read once.
	"""
	ends = {
		row.pos_opening_entry: row.period_end_date
		for row in frappe.get_all(
			"POS Closing Entry",
			filters={"docstatus": 1, "period_end_date": (">=", first)},
			fields=["pos_opening_entry", "period_end_date"],
		)
	}
	drawers: dict[str, list] = {}
	for entry in frappe.get_all(
		"POS Opening Entry",
		filters={"docstatus": 1, "period_start_date": ("<=", last)},
		or_filters={"status": "Open", "name": ("in", list(ends) or [""])},
		fields=["name", "user", "pos_profile", "period_start_date"],
		order_by="period_start_date asc",
	):
		entry.end = ends.get(entry.name) or now_datetime()
		drawers.setdefault(entry.pos_profile, []).append(entry)
	shared = {till: _profile(till).branch_shift_type == "single" for till in drawers}

	latest: dict[str, frappe._dict] = {}

	def find(till: str, user: str, at) -> str | None:
		# The bill before it was in the same drawer, nearly always.
		for entry in chain([latest[till]] if till in latest else [], drawers.get(till, ())):
			if entry.period_start_date <= at <= entry.end and (shared[till] or entry.user == user):
				latest[till] = entry
				return entry.name
		return None

	return find


def _movements_of(opening_entry: str) -> list[dict]:
	"""Every note that moved for something that was not a sale, so the Z says why.

	A difference the count can explain is not a difference; one it cannot is the
	whole reason this list is printed beside the figures (`D-245`).
	"""
	rows = frappe.get_all(
		"POS Cash Movement",
		filters={"pos_opening_entry": opening_entry},
		fields=["name", "direction", "amount", "reason", "mode_of_payment", "moved_at", "cashier"],
		order_by="moved_at asc",
	)
	for row in rows:
		row["amount"] = money(row["amount"])
		row["by"] = frappe.db.get_value("User", row["cashier"], "full_name") or row["cashier"]

	return rows


def _period_end(entry) -> object:
	"""When a drawer stopped taking money: its closing, or now while it stands.

	Bounded, because the window now reaches refunds as well as bills: a drawer
	counted this morning and read again tonight must not take in the refunds
	its cashier made this afternoon at a drawer of their next session.
	"""
	closing = entry.get("pos_closing_entry")
	end = frappe.db.get_value("POS Closing Entry", closing, "period_end_date") if closing else None
	return end or now_datetime()


def _ended_in(window: list, **filters) -> list:
	"""Bills that ended — paid or cancelled — inside the window, whichever day opened them (`D-217`)."""
	return frappe.get_all(
		"Restaurant Order",
		filters={**filters, "status": ("in", ENDED_ORDER_STATUSES), "closed_at": ("between", window)},
		fields=list(REPORT_FIELDS),
	)


def _refunds_in(window: list, **filters) -> list[str]:
	"""Credit notes made inside the window, against a sale of any age (`D-217`, `BR-055`)."""
	return frappe.get_all(
		SALE,
		filters={**filters, "is_return": 1, "docstatus": 1, "creation": ("between", window)},
		pluck="name",
	)


def _report(
	day,
	orders: list,
	opening: dict,
	*,
	refunds: list[str],
	moved: dict | None = None,
	cards_sold: dict | None = None,
) -> dict:
	closed = [row for row in orders if row.status == "closed"]
	still_open = [row for row in orders if row.status in OPEN_ORDER_STATUSES]
	sold = [row.sales_invoice for row in closed if row.sales_invoice]
	methods = _by_method(sold, refunds, opening, moved or {}, cards_sold or {})
	refund_rows = (
		get_all_in(SALE, filters={"name": ("in", refunds)}, fields=["owner", "rounded_total", "grand_total"])
		if refunds
		else []
	)
	# What was handed back, not the figure before rounding (`D-449`): the sales
	# beside it are what was taken, and the methods below add up to both.
	for row in refund_rows:
		row.paid_back = abs(flt(row.rounded_total or row.grand_total))
	returned = sum(row.paid_back for row in refund_rows)
	sales = sum(flt(row.total_amount) for row in closed)
	discounts = sum(flt(row.discount_amount) for row in closed)
	cancelled = [row.name for row in orders if row.status == "cancelled"]
	# One put down with nothing ever on it is not a cancelled sale (`D-477`).
	with_lines = set(
		get_all_in(
			"Restaurant Order Item",
			filters={"parent": ("in", cancelled), "parenttype": "Restaurant Order"},
			pluck="parent",
		)
		if cancelled
		else []
	)
	taxes = _by_tax_rate(sold + refunds)
	voids, void_amount = _voids([row.name for row in closed], cancelled)
	till_expected = sum(row["expected"] for row in methods if row["kind"] == "till")
	cash_expected = sum(row["expected"] for row in methods if row["cash"])
	removals, removal_amount = _removed_before_kitchen([row.name for row in orders])

	return {
		"shift": day.name,
		"branch": day.branch,
		"status": day.status,
		# D-253 — zero until the day closes, which is exactly what an X report is:
		# a figure taken while the day is still running has no Z number yet.
		"z_number": cint(day.z_number),
		"orders": {
			"total": len(orders),
			"closed": len(closed),
			"cancelled": len(with_lines),
			"still_open": len(still_open),
		},
		"by_order_type": _by_order_type(closed),
		# FR-8.3 — the last figure that requirement asked for and the page lacked.
		"top_items": _top_items([row.name for row in closed], refunds),
		"by_method": methods,
		# D-497 — the methods add up to the net sales, and the page says so.
		"methods_total": money(sum(row["sales"] for row in methods)),
		"voids": voids,
		# D-219 — by amount as well as count: one plate at two hundred is not five
		# at ten, and a count alone reads them the same.
		"void_amount": money(void_amount),
		# D-253 — its own pair, never added to the voids above: nothing was cooked
		# and no money moved, so summing them would report a loss that never was.
		"removals": removals,
		"removal_amount": money(removal_amount),
		"sales": money(sales),
		# D-219 — before the discounts came off, so the page shows how the takings
		# were reached rather than only where they ended.
		"gross_sales": money(sales + discounts),
		# FR-8.3 — its own line, not netted off the takings: a shift that sold
		# 1000 and refunded 200 is a different day from one that sold 800.
		"returns": money(returned),
		# D-493 — a return is counted, and never among the bills: two sold and one
		# given back is two bills and one return, as Square and Foodics write it.
		"returns_count": len(refund_rows),
		"net_sales": money(sales - returned),
		"by_cashier": _by_cashier(closed, refund_rows),
		"taxes": taxes,
		"tax_amount": money(sum(row["tax"] for row in taxes)),
		"open_amount": money(sum(flt(row.total_amount) for row in still_open)),
		"discounts": money(discounts),
		# D-029 — what the drawer should hold, credit deliberately absent.
		"till_expected": money(till_expected),
		# **Notes apart from slips** (`D-473`): the two were one figure called «in
		# the till», and a card sale never put anything in it.
		"cash_expected": money(cash_expected),
		"non_cash_expected": money(till_expected - cash_expected),
		# **And how it got there**, so the screen can say it. «Expected 499» under
		# «takings 399» read as a wrong figure to the user: the float and the cash
		# taken out were on the printed report and nowhere on the screen.
		"drawer": {
			figure: money(sum(row[figure] for row in methods if row["cash"]))
			for figure in ("opening", "taken", "refunded", "moved_in", "moved_out", "cards_sold")
		},
		"credit_total": money(sum(row["sales"] for row in methods if row["kind"] == "credit")),
	}


def _by_cashier(closed: list, refund_rows: list) -> list[dict]:
	"""What each person took and gave back (FR-8.3, `D-218`).

	A shared drawer is counted once for everybody on it (`BR-041`), which is what
	makes a difference hard to pin on anyone — so this is where the money is still
	traced to a name, as Vitec's shift report does. Takings by whoever was paid
	(`D-188`), refunds by whoever paid them out.
	"""
	tally: dict[str, dict] = {}

	def person(user: str | None) -> dict:
		return tally.setdefault(user or "", {"user": user or "", "count": 0, "sales": 0.0, "returns": 0.0})

	for row in closed:
		entry = person(row.cashier)
		entry["count"] += 1
		entry["sales"] += flt(row.total_amount)

	for row in refund_rows:
		person(row.owner)["returns"] += row.paid_back

	for entry in tally.values():
		entry["name"] = frappe.db.get_value("User", entry["user"], "full_name") or entry["user"]
		entry["sales"] = money(entry["sales"])
		entry["returns"] = money(entry["returns"])

	return sorted(tally.values(), key=lambda entry: -entry["sales"])


def _by_order_type(closed: list) -> list[dict]:
	"""FR-8.3 — how the takings split between dine in, takeaway and the platforms."""
	tally: dict[str, dict] = {}
	for row in closed:
		entry = tally.setdefault(row.order_type, {"order_type": row.order_type, "count": 0, "sales": 0.0})
		entry["count"] += 1
		entry["sales"] += flt(row.total_amount)

	for entry in tally.values():
		entry["sales"] = money(entry["sales"])
		entry["title_ar"] = frappe.db.get_value("Restaurant Order Type", entry["order_type"], "title_ar")

	return sorted(tally.values(), key=lambda entry: -entry["sales"])


def _kind_of(method: str) -> str:
	"""Whether this method's money is in the drawer, owed, or already taken.

	Three answers, not two (`D-257`). `till` is notes and card slips to count;
	`credit` is money a platform or a company still owes; and `gift` is money the
	restaurant **already has** — it came in when the card was sold and was
	counted into that drawer then. Only `till` is expected at the close, and the
	Z report lists the other two apart so the figures explain themselves.
	"""
	if gift_card.is_gift_card_method(method):
		return "gift"

	return "credit" if is_credit_method(method) else "till"


def _by_method(
	invoices: list[str], refunds: list[str], opening: dict, moved: dict, cards_sold: dict
) -> list[dict]:
	"""FR-8.3 — takings per payment method, and what each one means.

	Read from the **Sales Invoice**, which is where a payment is recorded: the
	order carries no payment rows of its own (D-022). One query for the whole
	period rather than one per order — a busy day is three hundred invoices.

	``kind`` is the point: ``till`` is money to count, ``credit`` is money owed
	by a platform or a company. Listing both and totalling them apart is what
	keeps the variance figure honest (D-029).

	**Only submitted invoices count** (D-062). Cancelling an invoice from the
	ERPNext desk reverses the ledger but leaves its payment rows in the table
	with the parent's `docstatus = 2` — so the drawer was still being told to
	expect money the books had already given back. Measured, not assumed: the
	expected figure did not move when a paid invoice was cancelled.
	"""
	live = (
		get_all_in(SALE, filters={"name": ("in", invoices), "docstatus": 1}, pluck="name") if invoices else []
	)

	# FR-9 — and the refunds made in the same period (D-064), **against a sale of
	# any age** (`D-217`) — they were the credit notes against *these* sales, so a
	# refund on last week's bill came out of no drawer. A refund carries negative
	# payment rows, so counting them alongside the sales is what takes the money
	# back out of the expected drawer. Without this the till would still be asked
	# for cash the cashier handed to a customer.
	live += refunds

	rows = (
		get_all_in(
			"Sales Invoice Payment",
			filters={"parent": ("in", live), "parenttype": SALE},
			fields=["parent", "mode_of_payment", "amount"],
		)
		if live
		else []
	)

	tally: dict[str, dict] = {}
	# A bill paid by two methods is counted under each, so these do not add up to
	# the bills sold and nothing sums them (`D-497`).
	bills: dict[str, set] = {}

	def line(method: str) -> dict:
		# **Built once per method, not once per payment** (`D-366`). This was
		# `tally.setdefault(method, {...})`, and the dict — with `_kind_of` and
		# its two queries inside it — was built for every row before setdefault
		# threw it away: 5,030 queries for two payment methods on a day of 2,370
		# bills, 85% of the day's summary, which the close reads three times.
		if method in tally:
			return tally[method]
		return tally.setdefault(
			method,
			{
				"method": method,
				"kind": _kind_of(method),
				"cash": _kind_of(method) == "till" and is_cash(method),
				"sales": 0.0,
				"taken": 0.0,
				"refunded": 0.0,
				"opening": 0.0,
				"moved_in": 0.0,
				"moved_out": 0.0,
				"cards_sold": 0.0,
			},
		)

	for row in rows:
		entry = line(row.mode_of_payment)
		entry["sales"] += flt(row.amount)
		# **Taken and given back, apart** (`D-219`). `sales` is the two netted — what
		# the drawer should hold — and a Z report that shows only that cannot tell a
		# quiet evening from a busy one with a large refund in it.
		entry["taken" if flt(row.amount) >= 0 else "refunded"] += abs(flt(row.amount))
		if flt(row.amount) > 0:
			bills.setdefault(row.mode_of_payment, set()).add(row.parent)

	# A float went into a drawer even if nothing was sold through that method.
	for method, amount in opening.items():
		line(method)["opening"] = flt(amount)

	# **And what moved for something that was not a sale** (`D-245`): change
	# fetched from the safe, a bag of ice paid for out of the till. The notes
	# left the box, so the box is expected to hold that much less.
	for method, movement in moved.items():
		entry = line(method)
		entry["moved_in"] = flt(movement.get("in"))
		entry["moved_out"] = flt(movement.get("out"))

	# **And what selling a gift card put in** (`D-256`). A card is not a sale and
	# deliberately has no invoice, so it reaches none of the rows above — while
	# the notes are very much in the box. Without this line the cashier counts
	# more than the screen ever asked for, every time somebody buys one.
	for method, amount in cards_sold.items():
		line(method)["cards_sold"] = flt(amount)

	for entry in tally.values():
		entry["bills"] = len(bills.get(entry["method"], ()))
		for figure in ("sales", "taken", "refunded", "opening", "moved_in", "moved_out", "cards_sold"):
			entry[figure] = money(entry[figure])
		# **Only a till method is counted.** Credit was never in the drawer, and a
		# gift card's money arrived the day the card was sold and was counted
		# then (`D-257`) — asking for it again shows a drawer holding notes
		# nobody put there.
		entry["expected"] = (
			money(
				entry["opening"]
				+ entry["sales"]
				+ entry["moved_in"]
				+ entry["cards_sold"]
				- entry["moved_out"]
			)
			if entry["kind"] == "till"
			else 0.0
		)

	return sorted(tally.values(), key=lambda entry: (entry["kind"] != "till", entry["kind"], -entry["sales"]))


#: How many dishes the report names. Five is what `FR-8.3` asks for and what the
#: professional tills print: enough to see the evening's shape, short enough that
#: it stays a glance rather than a second product-mix report on 80mm paper.
TOP_ITEMS = 5


def _top_items(order_names: list[str], refunds: list[str], limit: int = TOP_ITEMS) -> list[dict]:
	"""The dishes that took the most money, biggest first (`FR-8.3`, `D-254`).

	**Ranked by money, not by count**, the same way `Item Sales` ranks (`D-243`) —
	two reports that answer *what sold best* and disagree about the order are two
	reports somebody has to reconcile. The quantity is printed beside it, because
	twenty at five is a different evening from one at a hundred.

	**Read from the order lines, like every other figure on this page**, rather
	than from the invoices the way `Item Sales` does. The page's own sales figure
	is the orders' total, so a column drawn from a different basis would not add
	up against the lines beside it. It is a glance at one shift; the weekly
	product mix is where the ex-VAT, cost-aware numbers live.

	Voided lines are not sales and are counted above, on their own line. **What
	came back is taken off** (`D-493`): a dish sold ten times and returned nine
	was at the top of the page.
	"""
	if not order_names:
		return []

	rows = get_all_in(
		"Restaurant Order Item",
		filters={
			"parent": ("in", order_names),
			"parenttype": "Restaurant Order",
			"status": ("!=", "void"),
		},
		fields=["item", "item_name", "qty", "amount"],
	) + _given_back(refunds)

	tally: dict[str, dict] = {}
	for row in rows:
		dish = tally.setdefault(
			row.item, {"item": row.item, "item_name": row.item_name, "qty": 0.0, "amount": 0.0}
		)
		dish["qty"] += flt(row.qty)
		dish["amount"] += flt(row.amount)

	ranked = sorted(
		(dish for dish in tally.values() if dish["qty"] > 0), key=lambda dish: dish["amount"], reverse=True
	)[:limit]
	for dish in ranked:
		dish["amount"] = money(dish["amount"])
	return ranked


def _given_back(refunds: list[str]) -> list[frappe._dict]:
	"""The order lines these credit notes reverse, each less by the share that came back.

	By share and not by the credit's own lines: a combo is one line on the order
	and several on the invoice, and add-ons are lines of their own there.
	"""
	if not refunds:
		return []

	back: dict[str, float] = {}
	for row in get_all_in(
		SALE_ITEM,
		filters={"parent": ("in", refunds), "rpos_order_item": ("is", "set")},
		fields=["rpos_order_item", "qty"],
	):
		back[row.rpos_order_item] = back.get(row.rpos_order_item, 0.0) + abs(flt(row.qty))

	sold: dict[str, float] = {}
	sales = get_all_in(SALE, filters={"name": ("in", refunds)}, pluck="return_against")
	for row in get_all_in(
		SALE_ITEM,
		filters={"parent": ("in", sales), "rpos_order_item": ("in", list(back))},
		fields=["rpos_order_item", "qty"],
	):
		sold[row.rpos_order_item] = sold.get(row.rpos_order_item, 0.0) + flt(row.qty)

	lines = get_all_in(
		"Restaurant Order Item",
		filters={"name": ("in", list(sold))},
		fields=["name", "item", "item_name", "qty", "amount"],
	)
	for line in lines:
		share = back[line.name] / sold[line.name]
		line.qty, line.amount = -flt(line.qty) * share, -flt(line.amount) * share
	return lines


def _next_z_number(branch: str) -> int:
	"""The next number in this branch's Z run — no gaps, no repeats (`D-253`).

	**A Z number is what an auditor counts with.** Its whole job is that the
	closes form an unbroken run: a missing number is a day somebody may have
	removed, and a repeated one is two days that cannot be told apart. Every till
	that is taken seriously prints one, and ours did not.

	**Counted per branch**, because that is the ledger a branch's paperwork is
	filed in; two restaurants sharing one run would each read the other's gaps.

	**Not a naming series.** A series increments outside the transaction, so a
	close that fails afterwards burns its number and leaves exactly the gap this
	is for. Reading the last number back under a lock ties the number to the
	close: they commit together or neither happens.

	The lock is on the branch row, which serialises the closes of one branch and
	nothing else. Without it two managers closing two days in the same second
	both read the same last number and both write the next one.
	"""
	frappe.db.get_value("Branch", branch, "name", for_update=True)

	last = frappe.db.get_value(
		"Restaurant Shift",
		{"branch": branch, "z_number": (">", 0)},
		"z_number",
		order_by="z_number desc",
	)
	return cint(last) + 1


def _removed_before_kitchen(order_names: list[str]) -> tuple[int, float]:
	"""Lines taken off a bill the kitchen never saw: how many, and what they were worth.

	**Not voids, and not counted with them** (`D-253`). Removing a line before the
	ticket prints asks for no reason and no permission, on purpose — until the
	kitchen has it, a mis-tap is composing an order, not withdrawing one
	(`utils/order.remove_item`). Nothing was cooked and no money moved.

	It is still worth a line on the report, which is why every professional till
	prints it: the figure is not a loss, it is a **pattern**. A cashier who builds
	and wipes twenty bills a day is either being trained or is being watched.

	**Every order of the day, not only the settled ones**, unlike the voids above.
	A removal leaves no mark on any invoice, so counting only bills that ended in
	money would hide precisely the behaviour this line exists to show.

	Rows written before this was recorded carry no amount and count as zero — the
	count is still right, and inventing a figure for them would be worse.
	"""
	if not order_names:
		return 0, 0.0

	rows = get_all_in(
		"POS Order Activity",
		filters={"restaurant_order": ("in", order_names), "action": "item_removed"},
		fields=["details"],
	)

	total = 0.0
	for row in rows:
		details = frappe.parse_json(row.details) or {}
		total += flt(details.get("amount"))

	return len(rows), total


def _voids(closed: list[str], cancelled: list[str]) -> tuple[int, float]:
	"""Lines withdrawn after the kitchen had them (`BR-013`): how many, and what they were worth.

	**A bill cancelled whole counts here too** (`D-473`). Its lines keep the
	status the kitchen left them in, so reading only the voided lines of paid
	bills showed a cancelled order as a number with no money beside it.
	"""
	rows = []
	for names, statuses in ((closed, ("void",)), (cancelled, ("void", "sent", "served"))):
		if names:
			rows += get_all_in(
				"Restaurant Order Item",
				filters={
					"parent": ("in", names),
					"parenttype": "Restaurant Order",
					"status": ("in", statuses),
				},
				fields=["amount"],
			)
	return len(rows), sum(flt(row.amount) for row in rows)


def _by_tax_rate(invoices: list[str]) -> list[dict]:
	"""Net, VAT and gross per rate (FR-8.3, `D-219`) — the table a Z report hands the accountant.

	**Sales and the period's refunds together.** A credit note carries negative
	figures, so the sum is the tax the period actually owes — the way a VAT return
	reads it — rather than the tax on sales with the refunds' tax nowhere.

	Read from the invoices, never recomputed: the rate is whatever ERPNext's tax
	template charged (`CLAUDE.md` §5.1), and a figure worked out again here could
	disagree with the books by a halala.
	"""
	docs = (
		get_all_in(
			SALE,
			filters={"name": ("in", invoices), "docstatus": 1},
			fields=["name", "net_total", "total_taxes_and_charges", "grand_total", "rounded_total"],
		)
		if invoices
		else []
	)
	if not docs:
		return []

	rates: dict[str, float] = {}
	for row in get_all_in(
		"Sales Taxes and Charges",
		filters={"parent": ("in", [doc.name for doc in docs]), "parenttype": SALE},
		fields=["parent", "rate"],
		order_by="idx",
	):
		rates.setdefault(row.parent, flt(row.rate))

	tally: dict[float, dict] = {}
	for doc in docs:
		rate = rates.get(doc.name, 0.0)
		entry = tally.setdefault(rate, {"rate": rate, "net": 0.0, "tax": 0.0, "gross": 0.0})
		entry["net"] += flt(doc.net_total)
		entry["tax"] += flt(doc.total_taxes_and_charges)
		entry["gross"] += reporting.billed(doc)

	for entry in tally.values():
		for figure in ("net", "tax", "gross"):
			entry[figure] = money(entry[figure])
		# The gross is what was paid, so it is the net sales above it (`D-496`).
		entry["rounding"] = money(entry["gross"] - entry["net"] - entry["tax"])

	return sorted(tally.values(), key=lambda entry: -entry["rate"])


def _counted_tills(closed: list[str]) -> list[dict]:
	"""Drawers as they were counted (FR-8.3, `D-219`).

	A day's figures cannot say what was counted — a day has no drawer — so this
	is where a manager reads, per cashier, what each drawer was expected to hold,
	what was in it, and the difference, from the closing entries ERPNext filed
	(`D-047`). The same answer for one drawer, which is what its Z report prints.
	"""
	if not closed:
		return []

	tills = []
	for closing in frappe.get_all(
		"POS Closing Entry",
		filters={"pos_opening_entry": ("in", closed), "docstatus": 1},
		fields=[
			"name",
			"user",
			"pos_profile",
			"period_start_date",
			"period_end_date",
			"rpos_not_counted",
			"rpos_variance_reason",
		],
		order_by="period_end_date asc",
	):
		rows = frappe.get_all(
			"POS Closing Entry Detail",
			filters={"parent": closing.name, "parenttype": "POS Closing Entry"},
			fields=["mode_of_payment", "opening_amount", "expected_amount", "closing_amount", "difference"],
		)
		tills.append(
			{
				"user": closing.user,
				"name": frappe.db.get_value("User", closing.user, "full_name") or closing.user,
				"pos_profile": closing.pos_profile,
				"opened_at": closing.period_start_date,
				"closed_at": closing.period_end_date,
				"opening": money(sum(flt(row.opening_amount) for row in rows)),
				"expected": money(sum(flt(row.expected_amount) for row in rows)),
				"counted": money(sum(flt(row.closing_amount) for row in rows)),
				"difference": money(sum(flt(row.difference) for row in rows)),
				"not_counted": bool(closing.rpos_not_counted),
				"reason": closing.rpos_variance_reason,
				# By method (`D-497`): cash and card in one figure told nobody what to
				# count, and two can be out and add up to nothing (`D-449`).
				"methods": [
					{
						"method": row.mode_of_payment,
						"expected": money(row.expected_amount),
						"counted": money(row.closing_amount),
						"difference": money(row.difference),
					}
					for row in rows
					if flt(row.expected_amount) or flt(row.closing_amount)
				],
			}
		)
	return tills


def _reconcile(report: dict, counted: dict | None, *, wants_count: bool) -> dict:
	"""Expected against counted, for the drawer only (BR-042, D-029).

	When the branch does not ask for a count, the expected figure stands as the
	counted one and the variance is zero — a shop that does not count has no
	difference to explain, and inventing one would put a mandatory reason box in
	front of a cashier for a number nobody measured.
	"""
	counted = counted or {}

	lines = []
	total_expected = 0.0
	total_counted = 0.0

	for row in report["by_method"]:
		if row["kind"] == "credit":
			# Reported, never reconciled: the money was never in the drawer.
			lines.append({**row, "counted": None, "variance": None})
			continue

		expected = flt(row["expected"])
		actual = money(counted.get(row["method"], expected)) if wants_count else expected
		total_expected += expected
		total_counted += actual
		lines.append({**row, "counted": actual, "variance": money(actual - expected)})

	return {
		"settlement_required": wants_count,
		"methods": lines,
		"expected": money(total_expected),
		"counted": money(total_counted),
		"variance": money(total_counted - total_expected),
		"credit_total": report["credit_total"],
	}


# --------------------------------------------------------------------------- #
# Internals
# --------------------------------------------------------------------------- #


def _clean_floats(opening_floats: dict | None) -> dict:
	"""Only real methods, only real amounts.

	A float typed against a credit method would inflate an expected drawer that
	holds nothing.
	"""
	cleaned = {}
	for method, amount in (opening_floats or {}).items():
		if not frappe.db.exists("Mode of Payment", method):
			frappe.throw(_("Payment method {0} does not exist.").format(method))
		if is_credit_method(method):
			continue
		if flt(amount):
			cleaned[method] = money(amount)

	return cleaned


def _default_method(pos_profile: str) -> str:
	row = frappe.get_all(
		"POS Payment Method",
		filters={"parent": pos_profile, "parenttype": "POS Profile"},
		fields=["mode_of_payment"],
		order_by="default desc, idx asc",
		limit=1,
	)
	if row:
		return row[0].mode_of_payment

	frappe.throw(_("POS Profile {0} has no payment method configured.").format(pos_profile))


def _point_terminal_at(pos_profile: str, shift: str) -> None:
	frappe.db.set_value("POS Profile", pos_profile, "restaurant_shift", shift, update_modified=False)


def _profile(pos_profile: str) -> frappe._dict:
	profile = frappe.db.get_value(
		"POS Profile",
		pos_profile,
		["name", "restaurant_section", "restaurant_shift", "company", "disabled"],
		as_dict=True,
	)
	if not profile:
		frappe.throw(_("POS Profile {0} does not exist.").format(pos_profile))

	profile.branch = terminal_branch.required(pos_profile)

	branch = frappe.db.get_value(
		"Branch", profile.branch, ["shift_type", "settlement_required"], as_dict=True
	)
	profile.branch_shift_type = (branch or {}).get("shift_type") or "single"
	profile.settlement_required = cint((branch or {}).get("settlement_required"))
	return profile


def _open_day(profile) -> frappe._dict | None:
	"""The day this terminal sells under.

	Its own if it still points at an open one **of its branch** (`D-476`);
	otherwise the branch's, which is what lets a second terminal join the
	morning's day without opening a rival.
	"""
	if profile.restaurant_shift:
		current = frappe.db.get_value(
			"Restaurant Shift",
			profile.restaurant_shift,
			["name", "title", "status", "opened_by", "opened_at", "branch"],
			as_dict=True,
		)
		if current and current.status == "open" and current.branch == profile.branch:
			return current

	return frappe.db.get_value(
		"Restaurant Shift",
		{"branch": profile.branch, "status": "open"},
		["name", "title", "status", "opened_by", "opened_at", "branch"],
		as_dict=True,
	)


#: What the screen and the selling gate both need to know about a drawer.
TILL_FIELDS = ["name", "user", "period_start_date"]


def _my_till(profile) -> frappe._dict | None:
	return frappe.db.get_value(
		"POS Opening Entry",
		{"pos_profile": profile.name, "user": frappe.session.user, "status": "Open", "docstatus": 1},
		TILL_FIELDS,
		as_dict=True,
	)


def held_till(user: str) -> str | None:
	"""The drawer this person still has open, on **any** terminal (`D-177`).

	Deliberately not scoped to a POS Profile, unlike `_my_till`. That one answers
	"may this terminal sell"; this one answers "may this person go home", and a
	drawer left open on the till at the other end of the counter is still theirs
	to count. Scoping it would let a cashier clock out by walking to a different
	screen.

	**A personal drawer only** (`D-218`). In a `single` branch the drawer belongs
	to the terminal and the next cashier joins it (`BR-041`), so the one who
	happened to open it may go home and leave it to them — it is counted by
	whoever closes it. Holding them there would keep somebody at work for a
	drawer three colleagues are still ringing into.
	"""
	for entry in _drawers_of(user):
		if _profile(entry.pos_profile).branch_shift_type != "single":
			return entry
	return None


def _drawers_of(user: str) -> list[frappe._dict]:
	"""Every drawer this person opened and nobody has closed, oldest first."""
	return frappe.get_all(
		"POS Opening Entry",
		filters={"user": user, "status": "Open", "docstatus": 1},
		fields=["name", "pos_profile", "period_start_date"],
		order_by="period_start_date asc",
	)


def _any_till(profile) -> frappe._dict | None:
	return frappe.db.get_value(
		"POS Opening Entry",
		{"pos_profile": profile.name, "status": "Open", "docstatus": 1},
		TILL_FIELDS,
		as_dict=True,
	)


def till_opened_at(entry) -> str:
	"""When a drawer was opened, as a refusal that names it says it (`D-218`)."""
	return format_datetime(entry.period_start_date, "dd/MM/yyyy HH:mm")


def _open_till(profile) -> frappe._dict | None:
	"""The drawer open on this terminal — this user's first, then anyone's.

	A ``single`` branch shares one drawer, so the second cashier finds the one
	already open rather than a locked screen.
	"""
	return _my_till(profile) or _any_till(profile)


def selling_till(pos_profile: str) -> frappe._dict | None:
	"""The drawer this cashier's sales would land in, if there is one (BR-044).

	**A day is not enough.** Closing a till hands the drawer back and counts it;
	the day stays open for whoever comes next. A sale rung up after that count
	belongs to no drawer at all — it shows in the day's takings and in nobody's
	close, which is the one place a shortage is meant to be traceable to a
	person.

	``single`` shares one drawer, so whichever is open on the terminal is the
	answer. ``multi`` gives each cashier their own, and selling into somebody
	else's is how a difference lands on the wrong name.
	"""
	profile = _profile(pos_profile)
	return _open_till(profile) if profile.branch_shift_type == "single" else _my_till(profile)


def may_sell(pos_profile: str) -> bool:
	"""BR-044 — may this terminal ring money **right now** (D-054, D-055).

	Both halves: the branch's day, and a drawer this cashier's takings land in.

	This is the whole rule, in one place, asked by everything that moves money —
	the endpoints, and the session payload the screens gate on. A second copy of
	it anywhere is a copy that will disagree with the endpoint that refuses.
	"""
	profile = _profile(pos_profile)

	# `D-302` — a terminal the manager disabled takes no money, whatever is open on it.
	if profile.disabled:
		return False

	day = profile.restaurant_shift
	if not (day and frappe.db.get_value("Restaurant Shift", day, "status") == "open"):
		return False

	return bool(_open_till(profile) if profile.branch_shift_type == "single" else _my_till(profile))


def assert_may_sell(pos_profile: str) -> None:
	"""Refuse anything that moves money while no shift is open (BR-044).

	Selling, paying, refunding — a closed drawer means the takings have been
	counted and handed over, so anything after it lands in no count at all.
	"""
	if not may_sell(pos_profile):
		assert_enabled(_profile(pos_profile))
		frappe.throw(_("Open a shift before taking orders."))


def assert_enabled(profile) -> None:
	"""Refuse a terminal the manager disabled, saying so (`D-302`).

	ERPNext's own **Disabled** tick on the POS Profile, which RPOS never read: a
	manager ticked it believing the terminal was stopped, and it went on selling.
	It now stops selling, opening a drawer and pairing a machine — and **only
	that**: a drawer already open on it can still be counted and closed, or the
	notes in it would belong to no count at all.
	"""
	if profile.disabled:
		frappe.throw(_("This terminal is disabled. Ask a manager."))


def _must_finish_orders(branch: str) -> bool:
	"""Whether this branch ends its day with nothing left open (`D-105`).

	Defaults to on for a branch created before the setting existed: refusing to
	close is recoverable in one step, and a day closed over bills nobody meant
	to carry is not.
	"""
	setting = frappe.db.get_value("Branch", branch, "close_open_orders_with_day")
	return True if setting is None else bool(setting)


#: When to mention the pile, for a branch that has not said (`D-158`). Chosen
#: from the measurement, not from taste: a till reading 1,155 open bills draws
#: its list in 0.6s and one reading 3,155 takes 4.3s — and it redraws on every
#: order in the branch. A hundred is comfortably inside the flat part of that
#: curve, so the warning arrives long before anybody feels it.
DEFAULT_CARRY_OVER_WARNING = 100


def _carry_over_warning_at(branch: str) -> int:
	"""How many carried bills this branch wants to hear about. ``0`` is never."""
	setting = frappe.db.get_value("Branch", branch, "carried_orders_warning_at")
	return DEFAULT_CARRY_OVER_WARNING if setting is None else cint(setting)


def _carrying_too_many(branch: str, still_open: int) -> bool:
	"""Whether the pile this branch is carrying is worth saying out loud.

	**A number to watch, not a door to lock** (`D-158`). *"Carry over"* was
	written to mean *"a tab may run past midnight"* (`D-105`), and with nothing
	else forcing a bill closed it comes to mean *"for ever"*: three bills
	abandoned a night is a thousand in a year, and the floor is deliberately
	unbounded by date (`D-146`) so the till reads every one of them on every
	refresh.

	A ceiling stood here for an hour, refusing to close the day above it, and it
	was the wrong shape: **ending the business day is an accounting act, and a
	long list is a technical complaint.** Stopping the first for the second would
	strand a manager at two in the morning over something recoverable at any
	time — our fault, and worse than the four seconds it would have saved.

	So the till says the number, every close, and the person who can act on it is
	the person who reads it.
	"""
	if _must_finish_orders(branch):
		return False

	warn_at = _carry_over_warning_at(branch)
	return bool(warn_at) and still_open > warn_at


def _tills_of(shift_name: str, *, status) -> list[str]:
	return frappe.get_all(
		"POS Opening Entry",
		filters={"rpos_restaurant_shift": shift_name, "status": status, "docstatus": 1},
		pluck="name",
	)
