// @vitest-environment jsdom

/** The guest's screen on a device of its own (`D-491`): both ends of the line. */
import { flushPromises, mount } from "@vue/test-utils";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { defineComponent, h, ref } from "vue";

import { ApiError } from "@/api/client";
import * as api from "@/api/customerDisplay";
import { IDLE, useCustomerDisplayPublisher, useCustomerDisplayReceiver } from "@/composables/useCustomerDisplay";
import { displayToken, rememberDisplay } from "@/device";

const LINE = { site: "s", port: null, channel: "c" };
const hangUp = vi.fn();
/** What the last `listen` was given, to play the other device with. */
let end: { event: string; heard: (message: never) => void; ask: () => void } | null = null;

vi.mock("@/api/customerDisplay");
vi.mock("@/composables/displayLine", () => ({
  listen: (_line: unknown, event: string, heard: never, ask: never) => {
    end = { event, heard, ask };
    return hangUp;
  },
}));

function inside<T>(use: () => T): { got: T; unmount: () => void } {
  let got!: T;
  const wrapper = mount(
    defineComponent({
      setup() {
        got = use();
        return () => h("i");
      },
    }),
  );
  return { got, unmount: () => wrapper.unmount() };
}

beforeEach(() => {
  vi.resetAllMocks();
  end = null;
  localStorage.clear();
  vi.mocked(api.displayStatus).mockResolvedValue({ paired: true, name: "Tablet", line: LINE });
  vi.mocked(api.showOnDisplay).mockResolvedValue({ paired: true });
  vi.mocked(api.takePhone).mockResolvedValue({ left: null });
});

describe("the till", () => {
  it("sends the server nothing while no other device is paired", async () => {
    const { got } = inside(() => useCustomerDisplayPublisher(vi.fn(), ref(false)));
    got.publish({ ...IDLE, house: "A" });
    await flushPromises();

    expect(api.showOnDisplay).not.toHaveBeenCalled();
    expect(api.displayStatus).not.toHaveBeenCalled();
  });

  it("sends the newest bill only, one at a time, and an unchanged one not at all", async () => {
    let arrive!: () => void;
    const { got } = inside(() => useCustomerDisplayPublisher(vi.fn(), ref(true)));
    await flushPromises();
    vi.mocked(api.showOnDisplay).mockClear();
    vi.mocked(api.showOnDisplay).mockImplementationOnce(
      () => new Promise((resolve) => (arrive = () => resolve({ paired: true }))),
    );

    for (const total of [1, 2, 3]) got.publish({ ...IDLE, total });
    expect(api.showOnDisplay).toHaveBeenCalledTimes(1);
    arrive();
    await flushPromises();
    expect(vi.mocked(api.showOnDisplay).mock.calls.map(([state]) => state.total)).toEqual([1, 3]);

    got.publish({ ...IDLE, total: 3 });
    await flushPromises();
    expect(api.showOnDisplay).toHaveBeenCalledTimes(2);
  });

  it("sends a bill that did not arrive once the line is back", async () => {
    const { got } = inside(() => useCustomerDisplayPublisher(vi.fn(), ref(true)));
    await flushPromises();
    vi.mocked(api.showOnDisplay).mockRejectedValueOnce(new ApiError("down", 0, ""));
    got.publish({ ...IDLE, total: 9 });
    await flushPromises();
    vi.mocked(api.showOnDisplay).mockClear();

    end!.ask();
    await flushPromises();

    expect(vi.mocked(api.showOnDisplay).mock.calls[0][0].total).toBe(9);
  });

  it("fetches the number when the screen rings", async () => {
    const onPhone = vi.fn();
    inside(() => useCustomerDisplayPublisher(onPhone, ref(true)));
    await flushPromises();
    vi.mocked(api.takePhone).mockResolvedValue({ left: { phone: "0551234567", bill: "b1" } });

    end!.heard({} as never);
    await flushPromises();

    expect(end!.event).toBe("rpos_display_phone");
    expect(onPhone).toHaveBeenCalledWith({ phone: "0551234567", bill: "b1" });
  });

  it("stops when the screen is gone", async () => {
    const paired = ref(true);
    const { got } = inside(() => useCustomerDisplayPublisher(vi.fn(), paired));
    await flushPromises();
    vi.mocked(api.showOnDisplay).mockResolvedValueOnce({ paired: false });

    got.publish({ ...IDLE, total: 4 });
    await flushPromises();

    expect(paired.value).toBe(false);
    expect(hangUp).toHaveBeenCalled();
  });
});

describe("the screen", () => {
  beforeEach(() => rememberDisplay("token"));

  it("shows the bill it finds, then every one pushed to it", async () => {
    vi.mocked(api.currentDisplay).mockResolvedValue({ state: { mode: "order", total: 5 }, line: LINE });
    const { got } = inside(useCustomerDisplayReceiver);
    await flushPromises();
    expect(got.linked.value).toBe(true);
    expect(got.state.value).toMatchObject({ mode: "order", total: 5, lines: [] });

    end!.heard({ state: { mode: "order", total: 7 } } as never);
    expect(got.state.value.total).toBe(7);
  });

  it("forgets the till when it is unpaired, told or found out", async () => {
    vi.mocked(api.currentDisplay).mockResolvedValue({ state: null, line: LINE });
    const { got } = inside(useCustomerDisplayReceiver);
    await flushPromises();
    end!.heard({ state: null } as never);
    expect(got.linked.value).toBe(false);
    expect(displayToken()).toBeNull();

    rememberDisplay("token");
    vi.mocked(api.currentDisplay).mockRejectedValue(new ApiError("no", 401, ""));
    inside(useCustomerDisplayReceiver);
    await flushPromises();
    expect(displayToken()).toBeNull();
  });
});
