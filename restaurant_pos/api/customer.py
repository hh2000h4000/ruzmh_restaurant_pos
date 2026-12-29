# Copyright (c) 2026, RPOS and contributors
# For license information, please see license.txt

"""Whitelisted customer endpoints.

Thin by design (``02_backend_rules.md``): parse, authorise, delegate to
``utils.customer``, return JSON.

Refs: 07_API_Design.md, FR-2.1 step 4, D-050
"""

import frappe

from restaurant_pos.utils import customer as service
from restaurant_pos.utils import idempotency
from restaurant_pos.utils.deadlock import retried
from restaurant_pos.utils.permissions import assert_pos_user

# Every endpoint here names no branch, so none passes `validate_branch_access`
# and each asks for a till role itself (`D-208`). Before, any signed-in account
# could read every customer's phone number and address. Asked **before** the
# replay check: a stored result is still a customer's details.


@frappe.whitelist()
def search(phone: str | None = None, name: str | None = None) -> list[dict]:
	"""Who this could be — by mobile first, by name only as a fallback."""
	assert_pos_user()
	return service.search(phone=phone, name=name)


@frappe.whitelist()
def get(customer: str) -> dict:
	"""One customer and their addresses."""
	assert_pos_user()
	return service.details(customer)


@frappe.whitelist()
@retried
def create(
	phone: str,
	customer_name: str,
	address: dict | str | None = None,
	queue_id: str | None = None,
) -> dict:
	"""Make a customer, with the number where ERPNext keeps it (D-050)."""
	assert_pos_user()
	replay = idempotency.previous_result(queue_id)
	if replay is not None:
		return replay

	result = service.create(
		phone=phone,
		customer_name=customer_name,
		address=frappe.parse_json(address) if isinstance(address, str) else address,
	)

	idempotency.remember(
		queue_id, "create_customer", result, reference_doctype="Customer", reference_name=result["name"]
	)
	return result


@frappe.whitelist(methods=["POST"])
@retried
def join(phone: str, queue_id: str | None = None) -> dict:
	"""Who a number typed on the guest's screen belongs to (`D-491`)."""
	assert_pos_user()
	replay = idempotency.previous_result(queue_id)
	if replay is not None:
		return replay

	result = {"customer": service.join(phone)["name"]}
	idempotency.remember(
		queue_id, "create_customer", result, reference_doctype="Customer", reference_name=result["customer"]
	)
	return result


@frappe.whitelist()
@retried
def add_address(customer: str, address: dict | str, queue_id: str | None = None) -> dict:
	"""Another address for a customer who has one already."""
	assert_pos_user()
	replay = idempotency.previous_result(queue_id)
	if replay is not None:
		return replay

	name = service.add_address(customer, frappe.parse_json(address) if isinstance(address, str) else address)
	result = {"address": name, "addresses": service.addresses_of(customer)}

	idempotency.remember(queue_id, "add_address", result, reference_doctype="Address", reference_name=name)
	return result
