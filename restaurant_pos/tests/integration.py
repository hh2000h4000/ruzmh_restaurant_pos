# Copyright (c) 2026, RPOS and contributors
# For license information, please see license.txt

"""The one base every database test here inherits (`docs/17` §3.3, break 7).

**Why not `IntegrationTestCase` directly.** Frappe 16 marks a class as set up
with a class attribute, and reads it back with ``getattr`` — which a subclass
inherits. So once a base that has tests of its own has run (`TestTheDrawers`,
`BuyTwoGetTheThirdFree`, `TestKitchenRouting`), every class built on it skips
Frappe's whole class set-up: no site init, and **no rollback registered at the
end**, so what that class wrote is committed by the next one. Frappe 15's
`FrappeTestCase` had no such flag; this restores its behaviour, one class at a
time, and touches nothing else.
"""

from frappe.tests import IntegrationTestCase


class RPOSTestCase(IntegrationTestCase):
	@classmethod
	def setUpClass(cls) -> None:
		# Read from this class's own namespace, not inherited from a parent
		# that ran first.
		if "_integration_test_case_class_setup_done" not in cls.__dict__:
			cls._integration_test_case_class_setup_done = False
		super().setUpClass()
