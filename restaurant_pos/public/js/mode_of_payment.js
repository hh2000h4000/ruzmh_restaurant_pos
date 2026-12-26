// Copyright (c) 2026, RPOS and contributors
// For license information, please see license.txt

// The gift card method names two accounts (D-264, D-265, D-474). What the
// restaurant owes the cards' holders is a liability, in its own column; the
// method's own account is a clearing account, and ERPNext 16 takes only Bank,
// Cash or Receivable there. This list offered liabilities for it, so every
// account it showed was refused on save. Cash is left out: a card spent is
// never cash in the box.
frappe.ui.form.on("Mode of Payment", {
	setup(frm) {
		const of_company = (row, ...rest) => ({
			filters: [...rest, ["Account", "is_group", "=", 0], ["Account", "company", "=", row.company]],
		});

		frm.set_query("default_account", "accounts", (doc, cdt, cdn) => {
			const types = doc.rpos_is_gift_card ? ["Bank"] : ["Bank", "Cash", "Receivable"];
			return of_company(locals[cdt][cdn], ["Account", "account_type", "in", types]);
		});
		frm.set_query("rpos_liability_account", "accounts", (doc, cdt, cdn) =>
			of_company(locals[cdt][cdn], ["Account", "root_type", "=", "Liability"]),
		);
	},
});
