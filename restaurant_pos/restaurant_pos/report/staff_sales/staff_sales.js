// Copyright (c) 2026, RPOS and contributors
// For license information, please see license.txt

// What each person took over a period (`D-247`). The drawer's own report answers
// this for one day; this is the month.
frappe.query_reports["Staff Sales"] = {
	filters: [
		{
			fieldname: "from_date",
			label: __("From Date"),
			fieldtype: "Date",
			default: frappe.datetime.month_start(),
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
	],
};
