// Copyright (c) 2026, RPOS and contributors
// For license information, please see license.txt

// D-473 — the lists whose link field is called `table`. Frappe asks for a link's
// title as `table.table_number`, and its query builder takes the leading "tab"
// for the prefix of a database table: "DocType le not found", and no list at
// all. The title is left out of the request and read here instead.
for (const doctype of ["Restaurant Order", "Kitchen Order Ticket", "Restaurant Reservation"]) {
	const settings = (frappe.listview_settings[doctype] = frappe.listview_settings[doctype] || {});
	const numbers = {};

	settings.onload = (listview) => {
		const get_fields = listview.get_fields.bind(listview);
		listview.get_fields = () => get_fields().filter((field) => !String(field).startsWith("table."));

		// Somebody who may read orders and not tables keeps the table's own name.
		if (!frappe.model.can_read("Restaurant Table")) return;
		frappe.db
			.get_list("Restaurant Table", { fields: ["name", "table_number"], limit: 0 })
			.then((rows) => {
				for (const row of rows) numbers[row.name] = row.table_number;
				// Drawn again, not fetched: the rows may have arrived before the numbers,
				// and `refresh` skips a request it has just made.
				if (listview.data?.length) listview.render();
			});
	};

	settings.formatters = {
		...settings.formatters,
		table: (value) => frappe.utils.escape_html(numbers[value] || value || ""),
	};
}
