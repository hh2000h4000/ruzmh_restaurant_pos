// @vitest-environment jsdom

/**
 * The waiting screen the room reads (`FR-13.1`, `D-202`).
 *
 * The logo and the message are the only things on this screen a restaurant
 * writes itself, and both are optional. So the claims are about what happens
 * when they are **absent**: no broken image, and no rule drawn across the
 * screen above nothing — an empty divider reads as a restaurant that forgot
 * something, in front of the guest.
 */
import { mount } from "@vue/test-utils";
import { createPinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ref } from "vue";

import { IDLE, type DisplayState } from "@/composables/useCustomerDisplay";
import CustomerDisplayView from "@/views/CustomerDisplayView.vue";

let showing: DisplayState = { ...IDLE };
/** Whether the till has ever answered this screen. */
let linked = true;

// The real receiver needs `BroadcastChannel`, which jsdom does not have; the
// channel itself is covered in `useCustomerDisplay.test.ts`.
vi.mock("@/composables/useCustomerDisplay", async (importActual) => ({
  ...(await importActual<typeof import("@/composables/useCustomerDisplay")>()),
  useCustomerDisplayReceiver: () => ({ state: ref(showing), linked: ref(linked), leavePhone: vi.fn() }),
}));

function screen(state: Partial<DisplayState> = {}, heard = true) {
  showing = { ...IDLE, ...state };
  linked = heard;
  return mount(CustomerDisplayView, {
    global: { plugins: [createPinia()], stubs: { RouterLink: true, teleport: true } },
  });
}

beforeEach(() => localStorage.clear());

describe("the bill on the guest's screen (`D-491`)", () => {
  const LINES = [
    { name: "شاي", qty: 2, amount: 10, options: [], image: "/files/tea.png" },
    { name: "قهوة", qty: 1, amount: 8, options: [], image: null },
  ];

  it("is a card for each dish with its picture and how many, and their count above", () => {
    const wrapper = screen({ mode: "order", lines: LINES, total: 18 });

    expect(wrapper.findAll("li")).toHaveLength(2);
    expect(wrapper.get("li img").attributes("src")).toBe("/files/tea.png");
    expect(wrapper.get("[data-display-qty]").text()).toBe("2x");
    expect(wrapper.get("[data-display-count]").text()).toBe("صنفان");
  });

  it("changes its language without changing the till's", async () => {
    const wrapper = screen({ mode: "order", lines: LINES });
    await wrapper.get("[data-display-language]").trigger("click");

    expect(wrapper.text()).toContain("Your order");
    expect(localStorage.getItem("rpos.locale")).toBeNull();
    await wrapper.get("[data-display-language]").trigger("click");
  });

  it("remembers dark colours on this screen, over the shop's own", async () => {
    const wrapper = screen({ mode: "order", lines: LINES, theme: { surface: "#FFFFFF", text: "#000000" } });
    await wrapper.get("[data-display-night]").trigger("click");

    expect(document.documentElement.style.getPropertyValue("--rpos-surface")).toBe("29 34 38");
    expect(localStorage.getItem("rpos.display_night")).toBe("1");
  });
});

describe("the screen while it waits", () => {
  it("shows the restaurant's logo and its message", () => {
    const wrapper = screen({
      house: "مطعم الزيتون",
      logo: "/files/logo.png",
      message: "وجبة الغداء ٤٩ ريالاً",
    });

    const logo = wrapper.get("img");
    expect(logo.attributes("src")).toBe("/files/logo.png");
    // A picture that fails to load leaves the name, not a broken icon.
    expect(logo.attributes("alt")).toBe("مطعم الزيتون");
    expect(wrapper.get("[data-display-message]").text()).toBe("وجبة الغداء ٤٩ ريالاً");
  });

  it("draws neither when the restaurant has written neither", () => {
    const wrapper = screen({ house: "مطعم الزيتون" });

    expect(wrapper.find("img").exists()).toBe(false);
    expect(wrapper.find("[data-display-message]").exists()).toBe(false);
    expect(wrapper.text()).toContain("مطعم الزيتون");
  });

  it("keeps the message off the screen once a bill is on it", () => {
    const wrapper = screen({ mode: "order", message: "وجبة الغداء ٤٩ ريالاً", lines: [] });

    expect(wrapper.find("[data-display-message]").exists()).toBe(false);
  });
});

/**
 * The failure this window can actually have, made visible.
 *
 * The channel does not cross browsers or hostnames, and a screen that has heard
 * nothing looks exactly like one waiting for the next guest — which is what the
 * user was reading while the till beside it held an open bill.
 */
describe("a screen the till has never answered", () => {
  it("says so, rather than looking like an empty shop", () => {
    const wrapper = screen({}, false);

    expect(wrapper.get("[data-display-unlinked]").text()).toBeTruthy();
  });

  it("says nothing of the sort once the till has answered", () => {
    const wrapper = screen({ house: "مطعم الزيتون" }, true);

    expect(wrapper.find("[data-display-unlinked]").exists()).toBe(false);
  });
});

/**
 * `D-203` — what a restaurant's marketing actually is: a designed image, and
 * usually several. The layout claims are made on the classes, because jsdom
 * lays nothing out and applies no media query (as in `D-193`).
 */
describe("the banners", () => {
  const BANNERS = ["/files/offer-1.png", "/files/offer-2.png"];

  it("fill the screen while the till is idle, with the name and clock beneath", () => {
    const wrapper = screen({ house: "مطعم الزيتون", banners: BANNERS, seconds: 8 });

    expect(wrapper.find("[data-banner] img").attributes("src")).toBe(BANNERS[0]);
    expect(wrapper.text()).toContain("مطعم الزيتون");
  });

  it("fill the space beside the bill, and give way on a small screen", () => {
    const wrapper = screen({ mode: "order", banners: BANNERS, seconds: 8, lines: [] });

    const pane = wrapper.get("aside [data-banner-pane]");
    expect(pane.element.parentElement!.className).toContain("max-md:hidden");
  });

  it("are absent entirely for a restaurant that has none", () => {
    const idle = screen({ house: "مطعم الزيتون" });
    expect(idle.find("[data-banner]").exists()).toBe(false);

    const ordering = screen({ mode: "order", lines: [] });
    expect(ordering.find("[data-banner-pane]").exists()).toBe(false);
  });
});
