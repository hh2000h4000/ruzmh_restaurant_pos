// Copyright (c) 2026, RPOS and contributors
// For license information, please see license.txt

// Every bill of the period — one line a bill, or one line an item (`D-273`).
frappe.query_reports["Invoice Sales"] = {
	// Past midnight with the day still open, the evening is under yesterday (`D-468`).
	onload: async (report) => {
		const on = await frappe.xcall("restaurant_pos.api.reports.business_today");
		if (on !== frappe.datetime.get_today()) await report.set_filter_value({ from_date: on, to_date: on });
	},
	filters: [
		{
			fieldname: "from_date",
			label: __("From Date"),
			fieldtype: "Date",
			default: frappe.datetime.get_today(),
			reqd: 1,
		},
		{
			fieldname: "to_date",
			label: __("To Date"),
			fieldtype: "Date",
			default: frappe.datetime.get_today(),
			reqd: 1,
		},
		{
			// `D-468` — opening to close, as the Z reads it; or cut at midnight, as the books do.
			fieldname: "count_day_by",
			label: __("Count the Day"),
			fieldtype: "Select",
			options: [
				{ value: "business_day", label: __("By Business Day") },
				{ value: "date", label: __("By Date") },
			],
			default: "business_day",
		},
		{
			fieldname: "branch",
			label: __("Branch"),
			fieldtype: "Link",
			options: "Branch",
		},
		{
			// `D-279` — which of the branch's tills rang it up.
			fieldname: "pos_profile",
			label: __("Cashier Device"),
			fieldtype: "Link",
			options: "POS Profile",
		},
		{
			fieldname: "order_type",
			label: __("Order Type"),
			fieldtype: "Link",
			options: "Restaurant Order Type",
		},
		{
			fieldname: "view",
			label: __("Show"),
			fieldtype: "Select",
			options: [
				{ value: "invoice", label: __("One line per invoice") },
				{ value: "item", label: __("One line per item") },
			],
			default: "invoice",
		},
		{
			fieldname: "discounted_only",
			label: __("Discounted bills only"),
			fieldtype: "Check",
			default: 0,
		},
	],
};
