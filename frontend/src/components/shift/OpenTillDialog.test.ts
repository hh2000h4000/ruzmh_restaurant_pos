// @vitest-environment jsdom

/**
 * Opening a drawer asks for the cash in it, and nothing else (`D-329`).
 *
 * It listed every payment method on the terminal: a float box for a gift card
 * and one for HungerStation, and a dialog one row taller for each method added.
 */
import { mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { ShiftState } from "@/api/shift";
import OpenTillDialog from "@/components/shift/OpenTillDialog.vue";
import { t } from "@/i18n";
import { useSessionStore } from "@/stores/session";
import { useShiftStore } from "@/stores/shift";
import type { PosSession } from "@/types/session";

function method(mode_of_payment: string, is_cash: 0 | 1, is_credit: 0 | 1 = 0) {
  return { mode_of_payment, is_cash, is_credit, default: 0 };
}

function dialog(methods: ReturnType<typeof method>[]) {
  useSessionStore().data = { pos_profile: { name: "T1" }, payment_methods: methods } as unknown as PosSession;
  return mount(OpenTillDialog, { props: { open: true }, global: { stubs: { teleport: true } } });
}

beforeEach(() => setActivePinia(createPinia()));

describe("what a drawer is asked when it opens", () => {
  it("lists no method when only one of them holds cash, however many there are", () => {
    const view = dialog([
      method("Cash", 1),
      method("Mada", 0),
      method("Gift Card", 0),
      method("HungerStation", 0, 1),
      method("Jahez", 0, 1),
    ]);

    expect(view.find("[data-methods]").exists()).toBe(false);
    expect(view.text()).not.toContain("HungerStation");
    expect(view.text()).not.toContain("Gift Card");
  });

  it("lists the cash methods, and only those, when there are two", () => {
    const view = dialog([method("Cash", 1), method("Cash USD", 1), method("Mada", 0)]);

    const listed = view.find("[data-methods]").text();
    expect(listed).toContain("Cash");
    expect(listed).toContain("Cash USD");
    expect(listed).not.toContain("Mada");
  });
});

describe("a day that began on an earlier date (`D-507`)", () => {
  function server(at: Date): string {
    const two = (value: number) => String(value).padStart(2, "0");
    return (
      [at.getFullYear(), two(at.getMonth() + 1), two(at.getDate())].join("-") +
      ` ${two(at.getHours())}:${two(at.getMinutes())}:00`
    );
  }

  function opening(openedAt: Date, permissions: Record<string, 0 | 1>, isMine = false) {
    useSessionStore().data = {
      pos_profile: { name: "T1" },
      payment_methods: [method("Cash", 1)],
      permissions,
    } as unknown as PosSession;
    const shift = useShiftStore();
    shift.refresh = vi.fn().mockResolvedValue(undefined);
    shift.state = {
      day: { open: true, shift: "S1", opened_at: server(openedAt), is_mine: isMine },
      till: { open: false },
    } as unknown as ShiftState;
    return mount(OpenTillDialog, { props: { open: true }, global: { stubs: { teleport: true } } });
  }

  const yesterday = new Date(Date.now() - 86_400_000);

  it("is asked about before the count, and carrying on goes to the count", async () => {
    const view = opening(yesterday, { can_close_shift: 1, can_close_others_shift: 1 });
    expect(view.text()).toContain(t("shift.closeEarlierDay"));
    expect(view.text()).not.toContain(t("action.done"));

    await view.findAll("button").find((b) => b.text() === t("shift.keepEarlierDay"))!.trigger("click");
    expect(view.text()).toContain(t("action.done"));
  });

  it("hands over to the day's close", async () => {
    const view = opening(yesterday, { can_close_shift: 1, can_close_others_shift: 0 }, true);
    await view.findAll("button").find((b) => b.text() === t("shift.closeEarlierDay"))!.trigger("click");
    expect(view.emitted("closeDay")).toHaveLength(1);
  });

  it("offers a cashier no close of somebody else's day", () => {
    const view = opening(yesterday, { can_close_shift: 1, can_close_others_shift: 0 });
    expect(view.text()).not.toContain(t("shift.closeEarlierDay"));
    expect(view.text()).toContain(t("shift.keepEarlierDay"));
  });

  it("says nothing about a day that began today", () => {
    const view = opening(new Date(), { can_close_shift: 1, can_close_others_shift: 1 });
    expect(view.text()).not.toContain(t("shift.keepEarlierDay"));
    expect(view.text()).toContain(t("action.done"));
  });
});
