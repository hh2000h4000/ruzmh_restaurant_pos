// Copyright (c) 2026, RPOS and contributors
// For license information, please see license.txt

// The invoices ZATCA does not have, and sending them again (`D-442`).
frappe.provide("restaurant_pos");

// One after another, never together: ZATCA numbers a company's invoices in a chain.
restaurant_pos.send_to_zatca = async function (invoices) {
	const refused = [];
	try {
		for (const [index, invoice] of invoices.entries()) {
			frappe.show_progress(__("Sending to ZATCA"), index, invoices.length, invoice);
			const answer = await frappe.xcall("restaurant_pos.api.zatca.send_again", { invoice });
			if (!answer.accepted) {
				refused.push(`<b>${frappe.utils.escape_html(invoice)}</b>: ${frappe.utils.escape_html(answer.reason || answer.status)}`);
			}
		}
	} finally {
		frappe.hide_progress();
		frappe.query_report.refresh();
	}
	if (refused.length) {
		frappe.msgprint({ title: __("Still not accepted"), message: refused.join("<br>"), indicator: "red" });
	} else {
		frappe.show_alert({ message: __("ZATCA accepted {0} invoices", [invoices.length]), indicator: "green" });
	}
};

const may_send = () =>
	["Restaurant Admin", "Accounts Manager", "System Manager"].some((role) => frappe.user.has_role(role));

frappe.query_reports["Invoices ZATCA Refused"] = {
	filters: [{ fieldname: "branch", label: __("Branch"), fieldtype: "Link", options: "Branch" }],
	onload(report) {
		if (!may_send()) return;
		report.page.add_inner_button(__("Send all again"), () => {
			const invoices = (report.data || []).map((row) => row.invoice).filter(Boolean);
			if (invoices.length) restaurant_pos.send_to_zatca(invoices);
		});
	},
	formatter(value, row, column, data, default_formatter) {
		if (column.fieldname === "send" && data && data.invoice && may_send()) {
			const invoice = frappe.utils.escape_html(data.invoice);
			return `<button class="btn btn-xs btn-default" onclick="restaurant_pos.send_to_zatca(['${invoice}'])">${__("Send again")}</button>`;
		}
		return default_formatter(value, row, column, data);
	},
};
