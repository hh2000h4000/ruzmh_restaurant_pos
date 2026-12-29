// @vitest-environment jsdom

/** A guest putting their own number on the bill (`D-491`). */
import { mount } from "@vue/test-utils";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import JoinCard from "@/components/display/JoinCard.vue";
import type { Joining } from "@/composables/useCustomerDisplay";

const leave = vi.fn();

function card(joining: Joining = "open") {
  return mount(JoinCard, {
    props: { joining, bill: "b1", leave },
    global: { stubs: { teleport: true } },
  });
}

async function type(wrapper: ReturnType<typeof card>, digits: string): Promise<void> {
  await wrapper.get("[data-display-join]").trigger("click");
  for (const digit of digits) {
    await wrapper.findAll(".rpos-pad-key").find((key) => key.text() === digit)!.trigger("click");
  }
}

describe("the guest's number", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    leave.mockReset().mockResolvedValue(undefined);
  });
  afterEach(() => vi.useRealTimers());

  it("is sent whole, for the bill that is on the screen", async () => {
    const wrapper = card();
    await type(wrapper, "055123456");
    expect(wrapper.get(".rpos-pad-done").attributes("disabled")).toBeDefined();

    await wrapper.findAll(".rpos-pad-key").find((key) => key.text() === "7")!.trigger("click");
    await wrapper.get(".rpos-pad-done").trigger("click");

    expect(leave).toHaveBeenCalledWith({ phone: "0551234567", bill: "b1" });
    expect(wrapper.text()).not.toContain("0551234567");
  });

  it("says it was taken once the till says so, and nothing about who it is", async () => {
    const wrapper = card();
    await wrapper.setProps({ joining: "linked" });

    expect(wrapper.find("[data-display-joined]").exists()).toBe(true);
    expect(wrapper.find("[data-display-join]").exists()).toBe(false);
  });

  it("sends the guest to the cashier when no answer comes, and can be tried again", async () => {
    const wrapper = card();
    await type(wrapper, "0551234567");
    await wrapper.get(".rpos-pad-done").trigger("click");
    expect(wrapper.get("[data-display-join]").attributes("disabled")).toBeDefined();

    await vi.advanceTimersByTimeAsync(8000);

    expect(wrapper.get("[data-display-join]").attributes("disabled")).toBeUndefined();
    expect(wrapper.text()).toContain("أعطِ رقمك للكاشير");
  });

  it("leaves nothing of one guest's number for the next", async () => {
    const wrapper = card();
    await type(wrapper, "0551");
    await wrapper.setProps({ bill: "b2" });
    await wrapper.get("[data-display-join]").trigger("click");

    expect(wrapper.get(".rpos-pad-display").text()).toBe("05");
  });

  it("is not offered on an order that decides its own customer", () => {
    expect(card("off").find("button").exists()).toBe(false);
  });
});
