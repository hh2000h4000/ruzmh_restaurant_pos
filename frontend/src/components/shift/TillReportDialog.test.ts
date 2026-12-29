// @vitest-environment jsdom

/**
 * Reading the X report costs no paper (`D-237`).
 *
 * The figures were printable and nothing else, so checking what the drawer
 * should hold meant a receipt — and the user's customers print it twice around
 * every break to compare. This screen shows them, and keeps printing as a
 * button beside the figures rather than instead of them.
 */
import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { ShiftReport } from "@/api/shift";
import TillReportDialog from "@/components/shift/TillReportDialog.vue";
import { useShiftStore } from "@/stores/shift";

const REPORT = {
  shift: "SHF-0001",
  branch: "Riyadh",
  status: "open",
  orders: { total: 9, closed: 8, cancelled: 1, still_open: 0 },
  by_order_type: [{ order_type: "OT-007", title_ar: "محلي", count: 8, sales: 420 }],
  by_cashier: [{ user: "a@b.c", name: "نورة", count: 8, sales: 420, returns: 0 }],
  by_method: [
    { method: "Cash", kind: "till", bills: 5, sales: 300, taken: 325, refunded: 25, opening: 500, expected: 800 },
    { method: "HungerStation", kind: "credit", bills: 1, sales: 95, taken: 95, refunded: 0, opening: 0, expected: 0 },
  ],
  methods_total: 395,
  taxes: [{ rate: 15, net: 343.49, tax: 51.52, rounding: -0.01, gross: 395 }],
  drawer: { opening: 500, taken: 325, refunded: 25, moved_in: 0, moved_out: 0, cards_sold: 0 },
  voids: 2,
  removals: 3,
  removal_amount: 45,
  top_items: [
    { item: "BURGER", item_name: "برغر", qty: 12, amount: 300 },
    { item: "SOUP", item_name: "شوربة", qty: 4, amount: 28 },
  ],
  sales: 420,
  returns_count: 1,
  returns: 25,
  net_sales: 395,
  tax_amount: 54.78,
  discounts: 15,
  void_amount: 53,
  till_expected: 420,
  cash_expected: 800,
  non_cash_expected: 120.5,
  credit_total: 120,
} as unknown as ShiftReport;

function dialog() {
  return mount(TillReportDialog, {
    props: { open: true },
    global: { stubs: { AppIcon: true, teleport: true } },
  });
}

describe("the X report on screen", () => {
  beforeEach(() => {
    setActivePinia(createPinia());
  });

  it("counts the return beside its amount, and writes the net", async () => {
    useShiftStore().tillSummary = vi.fn().mockResolvedValue(REPORT);
    const wrapper = dialog();
    await flushPromises();

    const lines = wrapper.find("dl").text().replace(/\s+/g, " ");
    expect(lines).toMatch(/1 · \D?-25\.00/);
    expect(lines).toContain("395.00");
  });

  it("shows the drawer's figures without touching the cash drawer", async () => {
    const shift = useShiftStore();
    const summary = vi.spyOn(shift, "tillSummary").mockResolvedValue(REPORT);

    const view = dialog();
    await flushPromises();

    // `false`: only the closing screen, where somebody is counting, pops it.
    expect(summary).toHaveBeenCalledWith();
    expect(view.text()).toContain("300");
    expect(view.text()).toContain("نقد");
    expect(view.text()).toContain("محلي");
  });

  it("adds up in every block: the drawer, the methods and the VAT (D-497)", async () => {
    vi.spyOn(useShiftStore(), "tillSummary").mockResolvedValue(REPORT);

    const view = dialog();
    await flushPromises();

    // The float is in the drawer's figure, and written among what makes it up.
    expect(view.text()).toMatch(/رصيد الافتتاح\s*500\.00/);
    expect(view.text()).toMatch(/الكاش في الدرج\s*800\.00/);
    // The methods and the VAT both end at the net sales.
    const methods = view.find("[data-methods]").text();
    expect(methods).toMatch(/المجموع\s*395\.00/);
    expect(methods).toContain("ما يدخل الدرج");
    expect(methods).not.toContain("800");
    expect(view.find("[data-tax]").text()).toMatch(/الإجمالي مع الضريبة\s*395\.00/);
    expect(view.text()).toMatch(/أصناف ملغاة\s*2 · 53/);
  });

  it("still draws a report that predates the best-seller list", async () => {
    // The gate caught this as two red tests and a dialog frozen on "loading":
    // reading `.length` off a field an older payload does not carry throws
    // during render and takes the whole screen with it, leaving no figures and
    // no error (`CLAUDE.md` §5.5). A shift report is worth reading even when
    // part of it is missing.
    const shift = useShiftStore();
    const { top_items, ...older } = REPORT as unknown as Record<string, unknown>;
    void top_items;
    vi.spyOn(shift, "tillSummary").mockResolvedValue(older as never);

    const view = dialog();
    await flushPromises();

    expect(view.text()).toContain("300");
  });

  it("prints the same report on demand", async () => {
    const shift = useShiftStore();
    vi.spyOn(shift, "tillSummary").mockResolvedValue(REPORT);
    const print = vi.spyOn(shift, "printTillReport").mockResolvedValue(true);

    const view = dialog();
    await flushPromises();
    await view.findAll("button").at(-1)?.trigger("click");
    await flushPromises();

    expect(print).toHaveBeenCalled();
  });
});
