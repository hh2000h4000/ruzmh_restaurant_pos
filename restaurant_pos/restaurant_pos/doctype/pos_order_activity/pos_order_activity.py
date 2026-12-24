# Copyright (c) 2026, RPOS and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document


class POSOrderActivity(Document):
	"""One thing that happened to a bill.

	Entries are written by `utils/activity.log` at the moment the action happens,
	and a history that could be edited or deleted afterwards would not be a
	history (`D-453`). Only the clean-up of old ones removes them (`activity.prune`).
	"""

	def before_save(self):
		if self.get_doc_before_save():
			frappe.throw(_("A bill's history cannot be modified."), frappe.PermissionError)

	def on_trash(self):
		frappe.throw(_("A bill's history cannot be deleted."), frappe.PermissionError)
