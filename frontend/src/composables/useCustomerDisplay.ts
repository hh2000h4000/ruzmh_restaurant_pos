import { onUnmounted, ref, watch, type Ref } from "vue";

import { ApiError, newQueueId } from "@/api/client";
import {
  currentDisplay,
  displayStatus,
  leavePhone as leavePhoneOnServer,
  showOnDisplay,
  takePhone,
} from "@/api/customerDisplay";
import { reductionsOn, type OrderDetail, type OrderLine } from "@/api/order";
import { listen } from "@/composables/displayLine";
import { displayToken, rememberDisplay } from "@/device";
import type { ThemeTokens } from "@/types/session";

/**
 * The screen the customer reads, and the channel that feeds it (`FR-13`).
 *
 * **Two windows of one browser on one machine**, which is what a customer
 * display is on a counter: the till on the cashier's monitor, this on the one
 * turned around. Lightspeed's desktop product is the same shape — a second
 * screen driven by software already running on that computer.
 *
 * ## Why not the WebSocket the spec named (`D-162`)
 *
 * `FR-13.3` said "via WebSocket channel per POS Profile". Three things against
 * it, and the third is the one that decides:
 *
 * 1. **There is no socket client in this app at all.** The server publishes
 *    (`publish_realtime` for tables and the kitchen) and nothing listens; every
 *    screen polls. A socket client is real infrastructure — the library, Frappe's
 *    realtime authentication — for a screen forty centimetres away.
 * 2. **It is a round trip to the same machine.** Slower and more fragile than
 *    handing the object across, for no gain.
 * 3. **The till sells offline** (`D-071`, `D-083`), and that is the whole point
 *    of this app on a bad line. A display fed by a socket goes blank exactly
 *    when the shop is under stress — the customer stops seeing their bill at
 *    the moment the cashier most needs them to.
 *
 * `BroadcastChannel` never leaves the browser, so it cannot be offline.
 *
 * ## And a screen that is another device (`D-491`)
 *
 * A tablet facing the guest is not this browser, so the same state goes to it
 * through the server, pushed the moment the bill changes. The screen does not
 * know the difference: one state object, whichever way it came.
 */

/** Same-origin, and named so a second app on the machine cannot collide. */
const CHANNEL = "rpos-customer-display";

/** What the customer's screen is showing right now. */
export type DisplayMode = "idle" | "order" | "thanks";

/**
 * One line, as the customer reads it.
 *
 * **Deliberately not `OrderLine`.** Nothing here identifies a cashier, a
 * document or a terminal: the screen faces the room, and what is not sent
 * cannot be shown by a bug on the other side.
 */
export interface DisplayLine {
  name: string;
  qty: number;
  amount: number;
  /** Modifier options in the customer's words — research: guests follow these. */
  options: string[];
  /** The dish's picture on the menu. */
  image: string | null;
}

/**
 * What the guest may do about their number on this bill (`D-491`).
 *
 * `linked` says that a customer is on the bill and never which: this screen
 * faces the room, and the answer is the same for a number met for the first time.
 */
export type Joining = "off" | "open" | "linked" | "failed";

/** A number typed at the guest's screen, for the bill that was on it. */
export interface GuestPhone {
  phone: string;
  bill: string;
}

/**
 * What the restaurant looks like to the room, sent rather than looked up.
 *
 * The display window loads no session — it asks the server for nothing, by
 * design — so its own stores are empty and reading the branch there showed a
 * blank header. The till has all three; the till sends them (`D-202`).
 */
export interface Brand {
  /** The restaurant's name. */
  house: string;
  /** `RPOS Theme.brand_logo`, or `null` when the restaurant has not set one. */
  logo: string | null;
  /** The sentence a manager wrote for the waiting screen (`FR-13.1`). */
  message: string;
  /** Designed banners, turning (`D-203`). Empty when the restaurant has none. */
  banners: string[];
  /** How long each banner holds the screen, in seconds. */
  seconds: number;
  /** The till's colours: this screen has no session to read them from. */
  theme: Partial<ThemeTokens> | null;
}

export const NO_BRAND: Brand = {
  house: "",
  logo: null,
  message: "",
  banners: [],
  seconds: 8,
  theme: null,
};

export interface DisplayState extends Brand {
  mode: DisplayMode;
  /** Which bill this is, as a random mark: a document's number never leaves the till. */
  bill: string;
  joining: Joining;
  lines: DisplayLine[];
  /**
   * The offer that was applied and what it took off — `null` when none was.
   *
   * Named to the guest rather than folded into the discount (`D-163`): an offer
   * they came in for is the thing they are looking for on this screen, and a
   * bare "discount" line does not tell them it was honoured.
   */
  promotion: { title: string; amount: number } | null;
  /** The guest's own points, spent on this bill (`D-189`). */
  loyalty: { points: number; amount: number } | null;
  /** What a person decided to take off, which is not the same thing. */
  discount: number;
  tax: number;
  total: number;
  /**
   * The number called out when the food is ready (`FR-2.10`).
   *
   * Its right home. It came off the orders list because that list mixes days
   * and the number restarts daily, so two rows could read the same (`D-159`).
   * Here there is one bill and no list, so it cannot be ambiguous — and the
   * research on customer displays says the same: after paying, what the guest
   * needs is their number.
   */
  number: number | null;
}

export const IDLE: DisplayState = {
  mode: "idle",
  ...NO_BRAND,
  bill: "",
  joining: "off",
  lines: [],
  promotion: null,
  loyalty: null,
  discount: 0,
  tax: 0,
  total: 0,
  number: null,
};

/** A window opening mid-order asks what is on screen rather than waiting. */
type Message =
  | { type: "state"; state: DisplayState }
  | { type: "hello" }
  | ({ type: "phone" } & GuestPhone);

function channel(): BroadcastChannel | null {
  // Absent in jsdom without a polyfill, and in an old webview. The till must
  // sell whether or not a second screen exists, so this is never fatal.
  return typeof BroadcastChannel === "undefined" ? null : new BroadcastChannel(CHANNEL);
}

/** What the customer may see of a line — and nothing else. */
function toLine(line: OrderLine, imageOf: (item: string) => string | null): DisplayLine {
  return {
    name: line.item_name,
    qty: line.qty,
    amount: line.amount,
    options: (line.modifiers ?? []).map((modifier) => modifier.option_ar || modifier.option),
    image: imageOf(line.item),
  };
}

const marks = new Map<string, string>();

/** The mark this bill crosses under: the same one for as long as this page is open. */
export function markOf(orderName: string): string {
  if (!marks.has(orderName)) marks.set(orderName, newQueueId());
  return marks.get(orderName)!;
}

/**
 * The bill as the customer's screen should show it.
 *
 * Void lines are gone: a line taken off is not part of what is owed, and
 * leaving it visible is how a guest queries a total that is already right.
 */
export function toDisplayState(
  order: OrderDetail | null,
  lines: OrderLine[],
  brand: Brand = NO_BRAND,
  joining: Joining = "off",
  imageOf: (item: string) => string | null = () => null,
): DisplayState {
  if (!order) return { ...IDLE, ...brand };

  return {
    mode: "order",
    ...brand,
    bill: markOf(order.order_name),
    joining,
    lines: lines
      .filter((line) => line.status !== "void")
      .map((line) => toLine(line, imageOf)),
    // **The offer is named to the guest** (`D-163`). This is the one screen the
    // guest reads, and an offer they came in for is the thing they are checking
    // for — an unnamed "discount" line does not tell them it was applied. The
    // title is shop-facing text a manager wrote, and carries no cashier, no
    // document number and no terminal, so it does not widen what crosses the
    // channel (`D-162`).
    // The same subtraction the till and the payment screen make, made in the
    // same place so the three cannot disagree (§5.5).
    ...reductionsOn(order),
    tax: order.tax_amount,
    total: order.total_amount,
    number: order.daily_number || null,
  };
}

/**
 * A plain copy of the state, safe to hand to another window.
 *
 * **The browser refuses to clone a `Proxy`**, and everything held in a store is
 * one. The bill's own fields were built fresh each time and cloned fine — until
 * `banners` began travelling straight out of the session store (`D-203`), and
 * from that moment **every** `postMessage` threw: the guest's screen received
 * nothing at all, not the banners, not the bill, not even the restaurant's
 * name. Found with the user, by posting a plain state by hand on the same
 * channel and watching it arrive.
 *
 * Done here, at the one place everything leaves by, rather than asking each
 * caller to remember what a reactive value is (`CLAUDE.md` §5.5). The payload
 * is one bill, so the copy costs nothing worth measuring.
 */
export function sendable(state: DisplayState): DisplayState {
  return JSON.parse(JSON.stringify(state)) as DisplayState;
}

/**
 * The till's end: push what the customer should be seeing.
 *
 * `paired` — there is a screen on another device. While it is false nothing here
 * reaches the server.
 */
export function useCustomerDisplayPublisher(
  onPhone: (left: GuestPhone) => void,
  paired: Ref<boolean>,
) {
  const bus = channel();

  // A display opened after the bill was started would otherwise sit idle until
  // the next tap. It asks; this answers.
  let latest: DisplayState = IDLE;

  if (bus) {
    bus.onmessage = (event: MessageEvent<Message>) => {
      const message = event.data;
      if (message?.type === "hello") bus.postMessage({ type: "state", state: latest });
      if (message?.type === "phone") onPhone({ phone: message.phone, bill: message.bill });
    };
  }

  const other = otherDevice(onPhone, () => (paired.value = false));
  watch(
    paired,
    (is) => {
      if (is) other.open(latest);
      else other.close();
    },
    { immediate: true },
  );

  function publish(state: DisplayState): void {
    latest = sendable(state);
    bus?.postMessage({ type: "state", state: latest });
    if (paired.value) other.send(latest);
  }

  onUnmounted(() => {
    bus?.close();
    other.close();
  });

  return { publish };
}

/**
 * The till's line to a screen on another device (`D-491`).
 *
 * One bill on the way at a time and the newest wins: five taps while the first
 * is travelling are two calls, not six. One that did not arrive is sent again
 * when the line comes back, or with the next change to the bill.
 */
function otherDevice(onPhone: (left: GuestPhone) => void, gone: () => void) {
  let waiting: DisplayState | null = null;
  let shown = "";
  let sending = false;
  let opened = 0;
  let stop: (() => void) | null = null;

  async function flush(): Promise<void> {
    if (sending || !waiting) return;
    const state = waiting;
    const as = JSON.stringify(state);
    if (as === shown) {
      waiting = null;
      return;
    }

    sending = true;
    try {
      const { paired } = await showOnDisplay(state);
      shown = as;
      if (waiting === state) waiting = null;
      if (!paired) gone();
    } catch {
      return;
    } finally {
      sending = false;
    }
    void flush();
  }

  function send(state: DisplayState): void {
    waiting = state;
    void flush();
  }

  async function collect(): Promise<void> {
    void flush();
    try {
      const { left } = await takePhone();
      if (left) onPhone(left);
    } catch {
      // Still there for the next ask, or gone with the guest.
    }
  }

  async function open(state: DisplayState): Promise<void> {
    const mine = ++opened;
    shown = "";
    send(state);
    try {
      const { line } = await displayStatus();
      if (line && mine === opened) stop = listen(line, "rpos_display_phone", collect, collect);
    } catch {
      // The bill still goes out on every change; only the guest's number needs the line.
    }
  }

  function close(): void {
    opened += 1;
    waiting = null;
    stop?.();
    stop = null;
  }

  return { open, send, close };
}

/**
 * What arrived, filled out to a whole state.
 *
 * **The two windows are not updated at the same instant.** A till still running
 * yesterday's code sends yesterday's shape, and the screen reading it reached
 * for a field that was not there — `state.banners.length` threw, the render
 * failed, and **the guest's bill disappeared with it** (found by the user, on a
 * till not yet refreshed after `D-203`).
 *
 * So the channel's edge is where the shape is settled: anything missing takes
 * its idle value, and the screen downstream can trust every field.
 */
export function received(state: Partial<DisplayState> | null | undefined): DisplayState {
  return { ...IDLE, ...(state ?? {}) };
}

/** How often the screen asks again, until the till has answered once. */
export const HELLO_EVERY_MS = 2000;

/**
 * Ask the till what is on the bill, and keep asking until it answers.
 *
 * **One `hello` was not enough.** The screen asked once, when it opened; if the
 * till was reloading at that moment — or its window was frozen in the
 * background, as a browser does to a tab nobody is looking at — the question
 * was lost, and the till sends nothing else until the bill changes. A guest
 * then watched a welcome screen while the cashier rang up their order.
 *
 * Asking again costs one tiny message every two seconds, and stops the moment
 * an answer arrives.
 */
export function linkUp(
  bus: Pick<BroadcastChannel, "postMessage"> & { onmessage: ((event: MessageEvent<Message>) => void) | null },
  apply: (state: DisplayState) => void,
  every: number = HELLO_EVERY_MS,
): () => void {
  const asking = window.setInterval(() => bus.postMessage({ type: "hello" }), every);
  const stop = () => window.clearInterval(asking);

  bus.onmessage = (event: MessageEvent<Message>) => {
    if (event.data?.type !== "state") return;

    apply(received(event.data.state));
    stop();
  };

  bus.postMessage({ type: "hello" });

  return stop;
}

/** The customer screen's end: whatever the till last said. */
export function useCustomerDisplayReceiver() {
  const state = ref<DisplayState>(IDLE);
  /**
   * Whether the till has ever answered.
   *
   * **A screen that has heard nothing looks exactly like a screen waiting for
   * the next guest** — a quiet welcome and a clock, which is what the user was
   * looking at while the till beside it held an open bill. The channel does not
   * cross browsers or origins (`localhost` is not `rpos.localhost`), so this is
   * the one failure this window can have, and it was invisible.
   */
  const linked = ref(false);

  function apply(answer: DisplayState): void {
    state.value = answer;
    linked.value = true;
  }

  function unpaired(): void {
    rememberDisplay(null);
    state.value = IDLE;
    linked.value = false;
  }

  const end = displayToken() ? overTheNetwork(apply, unpaired) : inThisBrowser(apply);
  onUnmounted(end.stop);

  return { state, linked, leavePhone: end.leavePhone };
}

/** A window of the till's own browser (`D-162`). */
function inThisBrowser(apply: (state: DisplayState) => void) {
  const bus = channel();
  const stopAsking = bus ? linkUp(bus, apply) : undefined;

  return {
    stop(): void {
      stopAsking?.();
      bus?.close();
    },
    async leavePhone(left: GuestPhone): Promise<void> {
      bus?.postMessage({ type: "phone", ...left });
    },
  };
}

/** A device of its own, paired with one till (`D-491`). */
function overTheNetwork(apply: (state: DisplayState) => void, unpaired: () => void) {
  let stopped = false;
  let hangUp: (() => void) | null = null;
  let retry: number | undefined;

  function stop(): void {
    stopped = true;
    window.clearTimeout(retry);
    hangUp?.();
  }

  function dismissed(): void {
    stop();
    unpaired();
  }

  function heard({ state }: { state: Partial<DisplayState> | null }): void {
    if (state) apply(received(state));
    else dismissed();
  }

  async function ask(): Promise<void> {
    try {
      const { state, line } = await currentDisplay();
      if (stopped) return;
      apply(received(state));
      hangUp ??= listen(line, "rpos_display_bill", heard, ask);
    } catch (cause) {
      if (stopped) return;
      if (cause instanceof ApiError && cause.status === 401) dismissed();
      // Switched on before the router was: there is no line yet to do the asking.
      else if (!hangUp) retry = window.setTimeout(ask, HELLO_EVERY_MS);
    }
  }

  void ask();

  return {
    stop,
    async leavePhone(left: GuestPhone): Promise<void> {
      await leavePhoneOnServer(left);
    },
  };
}
