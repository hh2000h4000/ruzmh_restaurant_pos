# Copyright (c) 2026, RPOS and contributors
# For license information, please see license.txt

"""What the office was already told is running out (`D-479`).

A memory, not a count: the figures are worked out each time from the shelf and
the sales. A row stops the same milk being announced every five minutes.

Written by `utils/low_stock` and nobody else.
"""

from frappe.model.document import Document


class POSLowStockAlert(Document):
	pass
