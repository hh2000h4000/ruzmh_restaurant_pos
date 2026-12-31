// Copyright (c) 2026, RPOS and contributors
// For license information, please see license.txt

// Chosen by buttons in Ruzmh; here by name, comma between them (`D-503`).
frappe.query_reports["Sales Analysis"] = {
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
		{
			fieldname: "item_group",
			label: __("Item Group"),
			fieldtype: "Link",
			options: "Item Group",
		},
		{
			fieldname: "group_by",
			label: __("Group By"),
			fieldtype: "Data",
			default: "day,shift,invoice,item",
			description: "day, hour, time, shift, invoice, item_group, item, payment, order_type, cashier, customer, branch, till, table, offer, coupon",
		},
		{
			fieldname: "figures",
			label: __("Figures"),
			fieldtype: "Data",
			default: "qty,price,sales,total,cost,profit",
			description: "bills, qty, price, discount, offer_amount, manual_discount, loyalty, sales, tax, rounding, total, cost, profit, margin",
		},
		{
			fieldname: "across",
			label: __("Spread the Amount Over"),
			fieldtype: "Select",
			options: ["", "payment", "shift", "order_type", "cashier", "branch", "till", "day"],
		},
		{
			fieldname: "levels",
			label: __("Total of Each Level"),
			fieldtype: "Check",
			default: 1,
		},
	],
};
