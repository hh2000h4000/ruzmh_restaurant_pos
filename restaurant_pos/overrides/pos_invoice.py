# Copyright (c) 2026, RPOS and contributors
# For license information, please see license.txt

"""ERPNext's `POS Invoice`, with two of its questions asked our way (`D-312`).

A till sale is a `POS Invoice` (`D-308`), and ERPNext's controller is still
what builds it: the taxes, the totals, the recipe rows, the document a ZATCA
integration signs. Two of its checks cannot stay as they are **on our
terminals**, and both are replaced here rather than worked around:

* **Is the drawer open?** ERPNext asks with `frappe.get_list`, which answers
  only somebody allowed to *read* `POS Opening Entry`. A cashier is not, and
  should not be: the first real cashier to take a payment was refused with a
  bare `PermissionError`. The fact is the same; it is asked without the reader.
* **Is there stock?** ERPNext adds up every POS invoice the warehouse has ever
  had and throws away the posted ones — 28 seconds over 200,000 of them on the
  rehearsal site, against 87 ms for today's alone — and it does the sum even
  for an item that may go negative (`docs/14` §5.5, §12.1). Stage 3 puts our
  own check here; until then a sale is not held up by the stock ledger.

A profile that is not one of our tills gets ERPNext's behaviour, untouched:
a restaurant may run ERPNext's own point of sale on another profile.

`override_doctype_class`, not a patch to ERPNext (`CLAUDE.md` §3). Checked
before choosing it: the ZATCA app reaches `POS Invoice` through `doc_events`,
and neither ERPNext nor HRMS overrides this class.
"""

import frappe
from erpnext.accounts.doctype.pos_closing_entry.pos_closing_entry import POSClosingEntry
from erpnext.accounts.doctype.pos_invoice.pos_invoice import POSInvoice
from frappe import _

from restaurant_pos.utils.order import branch_of_profile
from restaurant_pos.utils.sale_doc import SALE


class RPOSInvoice(POSInvoice):
	def is_a_till_sale(self) -> bool:
		"""One of our terminals — a profile with a restaurant section, hence a branch."""
		return bool(branch_of_profile(self.pos_profile))

	def validate(self):
		# **The recipe stays on the bill** (`docs/17` breaks 13 and 14). ERPNext
		# 16 unpacks a dish into `packed_items` only when `update_stock` is set,
		# and wipes them otherwise — and a POS Invoice starts at 0, copying the
		# terminal's 1 only outside validation. Without them the posting found
		# nothing to take from the shelf. Nothing moves here either way: a POS
		# Invoice writes no stock ledger (`D-308`); the posting does, once a day.
		if self.is_a_till_sale():
			self.update_stock = 1
		super().validate()

	def validate_pos_opening_entry(self):
		if not self.is_a_till_sale():
			return super().validate_pos_opening_entry()

		if not frappe.db.exists(
			"POS Opening Entry", {"pos_profile": self.pos_profile, "status": "Open", "docstatus": 1}
		):
			frappe.throw(
				_("No open POS Opening Entry found for POS Profile {0}.").format(
					frappe.bold(self.pos_profile)
				),
				title=_("POS Opening Entry Missing"),
			)

	def validate_stock_availablility(self):
		if not self.is_a_till_sale():
			return super().validate_stock_availablility()


class RPOSClosingEntry(POSClosingEntry):
	"""Our drawer's close: an empty invoice list, on purpose (`D-022`, `D-312`).

	ERPNext 16 refuses to submit a closing that leaves out any invoice of its
	session, and on submit merges what the list holds — and while tests run,
	**every** unmerged POS Invoice of the site when the list is empty. Our
	posting takes a terminal's sales to the books itself, a day at a time
	(`D-313`), so for our terminals both are skipped (`docs/17` break 11).
	Any other profile gets ERPNext's closing, untouched.
	"""

	def is_a_till_close(self) -> bool:
		return bool(branch_of_profile(self.pos_profile))

	def validate_session_invoices_are_included(self):
		if not self.is_a_till_close():
			return super().validate_session_invoices_are_included()

	def on_submit(self):
		if not self.is_a_till_close():
			return super().on_submit()

		# What ERPNext's merge does when it finishes, with nothing to merge: the
		# closing is submitted and its drawer marked closed.
		self.set_status(update=True, status="Submitted")
		self.update_opening_entry()
		frappe.publish_realtime(
			f"poe_{self.pos_opening_entry}",
			message={"operation": "Closed", "doc": self},
			docname=f"POS Opening Entry/{self.pos_opening_entry}",
		)
		self.update_sales_invoices_closing_entry()


def keep_sales_out_of_the_closing(doc, method=None) -> None:
	"""`POS Closing Entry.validate` — a drawer of ours closes without its invoices.

	Our drawer **is** ERPNext's `POS Opening Entry`, and counting it makes a `POS
	Closing Entry` — with an empty invoice list, on purpose (`D-022`). ERPNext
	consolidates whatever is on that list into Sales Invoices when the entry is
	submitted, and our own posting does that job (`D-308`): a closing made by
	hand at the desk, which fills the list by itself, would post every sale of
	the drawer a second time.
	"""
	if doc.get("pos_transactions") and branch_of_profile(doc.pos_profile):
		frappe.throw(
			_(
				"Close this drawer from the till. A closing entry that lists its invoices would post "
				"them twice: Restaurant POS posts a terminal's sales itself."
			),
			title=_("Not From Here"),
		)


def use_pos_invoices() -> None:
	"""On install: ERPNext 16 starts a new site in Sales Invoice mode, where every
	`POS Invoice` is refused (`docs/17` break 6). A site that upgraded was set
	by ERPNext's own patch; a new one was not. Written straight to the field,
	because there is nothing on a new site for the form's check to protect."""
	if frappe.db.get_single_value("POS Settings", "invoice_type") != SALE:
		frappe.db.set_single_value("POS Settings", "invoice_type", SALE)


def keep_pos_invoices(doc, method=None) -> None:
	"""`POS Settings.before_validate` — switching to Sales Invoice would stop every till.

	Only when a terminal of ours exists: a site with the app and no till yet
	has nothing to break, and ERPNext's own POS stays its business there."""
	if doc.invoice_type == SALE:
		return
	if frappe.db.exists("POS Profile", {"rpos_branch": ("is", "set")}):
		frappe.throw(
			_(
				"Restaurant POS tills sell POS Invoices and post them at day close. "
				"With Sales Invoice here, every till would refuse every sale."
			),
			title=_("Invoice Type"),
		)
