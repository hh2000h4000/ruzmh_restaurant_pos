// @vitest-environment jsdom
import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import * as api from "@/api/customerDisplay";
import CustomerDisplayDialog from "@/components/shift/CustomerDisplayDialog.vue";
import { useSessionStore } from "@/stores/session";

vi.mock("@/api/customerDisplay");

/** `D-491` — the server is asked who is paired only while a code waits to be typed. */
describe("pairing the guest's screen", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    vi.clearAllMocks();
    setActivePinia(createPinia());
    useSessionStore().data = { customer_display: { paired: false } } as never;
    vi.mocked(api.displayStatus).mockResolvedValue({ paired: false, name: null } as never);
    vi.mocked(api.issueDisplayCode).mockResolvedValue({ code: "1111-2222", minutes: 10 } as never);
    vi.mocked(api.unpairDisplay).mockResolvedValue(undefined as never);
  });
  afterEach(() => vi.useRealTimers());

  async function open() {
    const wrapper = mount(CustomerDisplayDialog, {
      props: { open: true },
      global: { stubs: { teleport: true } },
    });
    await flushPromises();
    return wrapper;
  }

  it("asks once when opened, then only until the other device is there", async () => {
    const wrapper = await open();
    await vi.advanceTimersByTimeAsync(30_000);
    expect(api.displayStatus).toHaveBeenCalledTimes(1);

    await wrapper.get("[data-display-issue]").trigger("click");
    await flushPromises();
    expect(wrapper.get("[data-display-code]").text()).toBe("1111-2222");

    vi.mocked(api.displayStatus).mockResolvedValue({ paired: true, name: "Tablet" } as never);
    await vi.advanceTimersByTimeAsync(3_000);
    expect(wrapper.get("[data-display-paired]").text()).toContain("Tablet");
    expect(useSessionStore().data?.customer_display.paired).toBe(true);

    await vi.advanceTimersByTimeAsync(30_000);
    expect(api.displayStatus).toHaveBeenCalledTimes(2);
  });

  it("stops asking when it is closed with the code still up", async () => {
    const wrapper = await open();
    await wrapper.get("[data-display-issue]").trigger("click");
    await flushPromises();
    await wrapper.setProps({ open: false });
    await vi.advanceTimersByTimeAsync(30_000);
    expect(api.displayStatus).toHaveBeenCalledTimes(1);
  });
});
