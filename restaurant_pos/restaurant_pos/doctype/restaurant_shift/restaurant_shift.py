# Copyright (c) 2026, RPOS and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import get_datetime, now_datetime


class RestaurantShift(Document):
	def validate(self):
		self.validate_status()
		self.validate_closure()

	def validate_status(self):
		"""A day ends through `shift.close_day` and nowhere else (`D-488`).

		Changed on the form, it read closed with no Z, no totals and its stock and
		sales never posted — and a cashier's role may write this document.
		"""
		if self.is_new() or self.flags.rpos_closing_day or not self.has_value_changed("status"):
			return
		frappe.throw(
			_(
				"The day is closed from the till, with Close Day. That is what gives it a Z number and posts its sales and stock."
			)
		)

	def validate_closure(self):
		if self.status == "closed":
			if not self.closed_by:
				self.closed_by = frappe.session.user
			if not self.closed_at:
				self.closed_at = now_datetime()

		if self.closed_at and self.opened_at and get_datetime(self.closed_at) < get_datetime(self.opened_at):
			frappe.throw(_("Closed At cannot be earlier than Opened At."))
