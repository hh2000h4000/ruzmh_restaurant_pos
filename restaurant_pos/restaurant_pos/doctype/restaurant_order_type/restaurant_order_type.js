// Copyright (c) 2026, RPOS and contributors
// For license information, please see license.txt

// The additional-fields table shows each Select's stored value, and Frappe
// translates a table cell with no context — so "both" and "on_close" read in
// English. The cell reads the field's own words instead, as the modifier
// options table does (`D-284`, `D-433`).
const FIELD = "OT Additional Field";

frappe.ui.form.on("Restaurant Order Type", {
	onload(frm) {
		for (const fieldname of ["field_type", "show_at"]) {
			const df = frm.fields_dict.additional_fields.grid.get_docfield(fieldname);
			df.formatter = (value) => frappe.utils.escape_html(value ? __(value, null, FIELD) : "");
		}
	},
});
