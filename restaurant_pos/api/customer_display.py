# Copyright (c) 2026, RPOS and contributors
# For license information, please see license.txt

"""The guest's screen on a device of its own (`D-491`).

Two callers. The **till** names its terminal and proves its machine, like every
till call. The **screen** has nobody signed in and never will: its token is what
the pairing code bought it, and it opens one terminal's bill and nothing else.
"""

import frappe
from frappe.rate_limiter import rate_limit

from restaurant_pos.utils import customer_display as service

# --------------------------------------------------------------------------- #
# The till
# --------------------------------------------------------------------------- #


@frappe.whitelist(methods=["POST"])
def issue_code(pos_profile: str, device_token: str) -> dict:
	"""A code for the device that is about to face the guest."""
	return service.issue_code(service.of_till(pos_profile, device_token))


@frappe.whitelist()
def status(pos_profile: str, device_token: str) -> dict:
	"""Is there a screen, what is it called, and where the till listens for it."""
	terminal = service.of_till(pos_profile, device_token)
	channel = service.channel_of(terminal)
	return {
		"paired": bool(channel),
		"name": terminal.get("rpos_display_name"),
		"line": service.line(channel) if channel else None,
	}


@frappe.whitelist(methods=["POST"])
def unpair(pos_profile: str, device_token: str) -> dict:
	service.unpair(service.of_till(pos_profile, device_token))
	return {"paired": False}


@frappe.whitelist(methods=["POST"])
def show(pos_profile: str, device_token: str, state: dict | str) -> dict:
	"""The bill as the guest should see it now."""
	terminal = service.of_till(pos_profile, device_token)
	return {"paired": service.show(terminal, frappe.parse_json(state))}


@frappe.whitelist(methods=["POST"])
def take_phone(pos_profile: str, device_token: str) -> dict:
	"""The number a guest typed, handed over once."""
	return {"left": service.take_phone(service.of_till(pos_profile, device_token))}


# --------------------------------------------------------------------------- #
# The screen
# --------------------------------------------------------------------------- #


@frappe.whitelist(allow_guest=True, methods=["POST"])
def current(token: str) -> dict:
	"""What to show, and where to listen for the next change."""
	channel = service.of_screen(token)
	return {"state": service.current(channel), "line": service.line(channel)}


@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit(key="token", limit=30, seconds=60)
def leave_phone(token: str, phone: str, bill: str) -> dict:
	"""The guest's own mobile number, for the bill in front of them."""
	service.leave_phone(service.of_screen(token), phone, bill)
	return {"ok": True}
