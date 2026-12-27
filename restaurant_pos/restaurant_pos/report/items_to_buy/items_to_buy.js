// Copyright (c) 2026, RPOS and contributors
// For license information, please see license.txt

// What to buy, from what is left after today's sales (`D-479`).
frappe.query_reports["Items to Buy"] = {
	filters: [
		{
			fieldname: "branch",
			label: __("Branch"),
			fieldtype: "Link",
			options: "Branch",
		},
		{
			fieldname: "show",
			label: __("Show"),
			fieldtype: "Select",
			options: [
				{ value: "low", label: __("What Is Running Out") },
				{ value: "all", label: __("Everything With a Level") },
				{ value: "gaps", label: __("What Cannot Be Watched Yet") },
			],
			default: "low",
		},
	],
};
