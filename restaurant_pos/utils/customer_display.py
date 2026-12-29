# Copyright (c) 2026, RPOS and contributors
# For license information, please see license.txt

"""The guest's screen on a device of its own (`D-491`, `FR-13.3`).

A screen on a cable is a window of the till's own browser, and the bill never
leaves the machine (`D-162`). A tablet facing the guest is another machine, and
no browser may listen for another one: the bill goes through the server.

**Pushed, never polled.** The till posts the bill when it changes and Frappe's
realtime service hands it to the screen. The room is a digest nobody can guess,
known to the paired screen and its till alone, so the screen needs no login.

**The guest's number is not pushed.** The screen leaves it here and the till is
only rung; it reads the number once, with a cashier's session.
"""

import json
import secrets

import frappe
from frappe import _

from restaurant_pos.utils import customer, device, pairing
from restaurant_pos.utils.audit import log_audit
from restaurant_pos.utils.permissions import validate_branch_access

#: To the screen: the bill, or `None` when the screen was unpaired.
BILL_EVENT = "rpos_display_bill"
#: To the till: a guest typed a number. The number itself is fetched.
PHONE_EVENT = "rpos_display_phone"

#: A bill is a few kilobytes. More than this is not one.
MAX_STATE_BYTES = 200_000
#: Longer than any shift, so a screen switched on mid-bill finds it.
STATE_SECONDS = 24 * 60 * 60
#: A number the till did not fetch in this long belongs to a guest who has gone.
PHONE_SECONDS = 60


def of_till(pos_profile: str, device_token: str | None):
	"""The terminal, for the machine paired as it and a cashier of its branch."""
	from restaurant_pos.utils.order import branch_of_profile

	terminal = frappe.get_cached_doc("POS Profile", pos_profile)
	device.assert_this_device(terminal, device_token)
	validate_branch_access(branch_of_profile(pos_profile))
	return terminal


def of_screen(token: str | None) -> str:
	"""The channel this screen's token opens. Refused once it is unpaired."""
	channel = pairing.digest(token) if token else None
	if not channel or not frappe.db.exists("POS Profile", {"rpos_display_token_hash": channel}):
		frappe.throw(
			_("This customer display is not paired. Get a new code from the till."),
			frappe.AuthenticationError,
		)
	return channel


def channel_of(terminal) -> str | None:
	# `get`: a site not migrated yet has no such field, and its till must open.
	return terminal.get("rpos_display_token_hash") or None


# --------------------------------------------------------------------------- #
# Pairing
# --------------------------------------------------------------------------- #


def issue_code(terminal) -> dict:
	"""A one-time code, typed on the other device's setup screen (`pairing`)."""
	code = pairing.new_code()
	frappe.cache.set_value(
		_key("code", pairing.digest(code)), terminal.name, expires_in_sec=pairing.PAIRING_MINUTES * 60
	)
	return {"code": pairing.pretty(code), "minutes": pairing.PAIRING_MINUTES}


def spend_code(digits: str, device_name: str) -> dict | None:
	"""Make the machine that typed this code the terminal's screen, or `None`."""
	key = _key("code", pairing.digest(digits))
	name = frappe.cache.get_value(key)
	if not name:
		return None
	frappe.cache.delete_value(key)

	terminal = frappe.get_doc("POS Profile", name)
	_dismiss(channel_of(terminal))
	token = secrets.token_urlsafe(device.TOKEN_BYTES)
	terminal.db_set(
		{"rpos_display_token_hash": pairing.digest(token), "rpos_display_name": device_name},
		update_modified=False,
	)
	_log(terminal, "device_paired", device_name)
	return {"pos_profile": name, "display_token": token}


def unpair(terminal) -> None:
	channel = channel_of(terminal)
	if not channel:
		return
	name = terminal.get("rpos_display_name")
	frappe.get_doc("POS Profile", terminal.name).db_set(
		{"rpos_display_token_hash": None, "rpos_display_name": None}, update_modified=False
	)
	_dismiss(channel)
	_log(terminal, "device_unpaired", name)


def _dismiss(channel: str | None) -> None:
	"""The screen that was: told now, and refused if it was off."""
	if channel:
		frappe.cache.delete_value([_key("bill", channel), _key("phone", channel)])
		_push(channel, BILL_EVENT, {"state": None}, after_commit=True)


# --------------------------------------------------------------------------- #
# The bill out, the number in
# --------------------------------------------------------------------------- #


def show(terminal, state: dict) -> bool:
	"""Put this on the guest's screen. False when there is no screen any more."""
	channel = channel_of(terminal)
	if not channel:
		return False
	if len(json.dumps(state)) > MAX_STATE_BYTES:
		frappe.throw(_("This is too large for the customer display."))

	frappe.cache.set_value(_key("bill", channel), state, expires_in_sec=STATE_SECONDS)
	_push(channel, BILL_EVENT, {"state": state})
	return True


def current(channel: str) -> dict | None:
	"""What the screen should be showing: asked when it opens and when its line returns."""
	return frappe.cache.get_value(_key("bill", channel))


def leave_phone(channel: str, phone: str, bill: str) -> None:
	frappe.cache.set_value(
		_key("phone", channel),
		{"phone": customer.mobile_of(phone), "bill": bill},
		expires_in_sec=PHONE_SECONDS,
	)
	_push(channel, PHONE_EVENT, {})


def take_phone(terminal) -> dict | None:
	"""The number a guest left, once."""
	channel = channel_of(terminal)
	if not channel:
		return None
	key = _key("phone", channel)
	left = frappe.cache.get_value(key)
	if left:
		frappe.cache.delete_value(key)
	return left


def line(channel: str) -> dict:
	"""Where the realtime service is and which room to listen in, for either end."""
	return {
		"site": frappe.local.site,
		# In production the site's own address passes it on (`D-418`).
		"port": frappe.conf.socketio_port if getattr(frappe.local, "dev_server", False) else None,
		"channel": channel,
	}


def _key(kind: str, of: str) -> str:
	return f"rpos_display:{kind}:{of}"


def _push(channel: str, event: str, message: dict, after_commit: bool = False) -> None:
	# A task's room is the one Frappe lets a visitor with no login listen in.
	from frappe.realtime import get_task_progress_room

	frappe.publish_realtime(event, message, room=get_task_progress_room(channel), after_commit=after_commit)


def _log(terminal, action: str, name: str | None) -> None:
	from restaurant_pos.utils.terminal_branch import branch_of_doc

	log_audit(
		action,
		branch=branch_of_doc(terminal),
		pos_profile=terminal.name,
		details={"customer_display": name},
	)
