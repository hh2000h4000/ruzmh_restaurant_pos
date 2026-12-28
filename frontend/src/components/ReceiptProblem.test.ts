// @vitest-environment jsdom

/** The receipt that did not come out: said, printed again on a tap, never by itself (`D-486`). */
import { flushPromises, mount } from "@vue/test-utils";
import { beforeEach, describe, expect, it, vi } from "vitest";

import * as printing from "@/api/printing";
import ReceiptProblem from "@/components/ReceiptProblem.vue";
import { receiptProblem } from "@/printing/direct";

beforeEach(() => {
  receiptProblem.value = { invoice: "INV-7", printer: { name: "P", title: "Counter" }, unsure: false };
});

describe("a receipt that did not print", () => {
  it("names the receipt and the printer, and goes once it is sent again", async () => {
    const again = vi.spyOn(printing, "reprintReceipt").mockResolvedValue({ invoice: "INV-7", order_name: "O", queued: true });
    const view = mount(ReceiptProblem);
    expect(view.text()).toContain("INV-7");
    expect(view.text()).toContain("Counter");
    expect(again).not.toHaveBeenCalled();

    await view.findAll("button")[0].trigger("click");
    await flushPromises();

    expect(again).toHaveBeenCalledWith("INV-7");
    expect(view.find("[role=alert]").exists()).toBe(false);
  });

  it("keeps the message, with the reason, when the server refuses", async () => {
    vi.spyOn(printing, "reprintReceipt").mockRejectedValue(new Error("not allowed"));
    const view = mount(ReceiptProblem);

    await view.findAll("button")[0].trigger("click");
    await flushPromises();

    expect(view.text()).toContain("not allowed");
    expect(receiptProblem.value).not.toBeNull();
  });
});
