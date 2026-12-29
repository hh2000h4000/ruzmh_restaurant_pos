<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from "vue";

import { reductionsOn } from "@/api/order";
import type { LoyaltyReward } from "@/api/order";
import { ApiError } from "@/api/client";
import * as paymentApi from "@/api/payment";
import type {
  PaymentLine,
  PaymentMethodOption,
  PaymentSummary,
  TotalsPreview,
} from "@/api/payment";
import AppIcon from "@/components/AppIcon.vue";
import BackButton from "@/components/BackButton.vue";
import ManagerPinDialog from "@/components/ManagerPinDialog.vue";
import ToneIcon from "@/components/ToneIcon.vue";
import type { ToneIconName } from "@/components/ToneIcon.vue";
import CouponDialog from "@/components/order/CouponDialog.vue";
import CouponWaiting from "@/components/order/CouponWaiting.vue";
import DiscountDialog from "@/components/order/DiscountDialog.vue";
import type { DiscountKind } from "@/components/order/DiscountDialog.vue";
import GiftCardPayDialog from "@/components/order/GiftCardPayDialog.vue";
import TenderSheet from "@/components/order/TenderSheet.vue";
import { formatNumber, methodName, pick, t } from "@/i18n";
import { useNoticeStore } from "@/stores/notice";
import { useOrderStore } from "@/stores/order";
import { useSessionStore } from "@/stores/session";
import { useTypeFieldsStore } from "@/stores/typeFields";

/**
 * Screen 6 — payment, **inside the order screen** (`D-386`).
 *
 * It was a page of its own: Pay put the bill away and drew a «summary» of it
 * with no dishes on it. Now it is the working column, the way the orders list
 * and the floor are, and the bill stays where it was — as on Foodics.
 *
 * **The bill, then a column for each question** (`D-457`): how it is paid,
 * beside the bill and widest because every sale taps it; the discount; the
 * offers and cards; and the guest's points with the split, furthest away. What
 * is due, received and to hand back stands under them all. Every figure's one
 * button, Confirm, is at the foot of the bill, where Pay was pressed (`D-456`).
 *
 * On a narrower till the points and the offers share a column, and on a phone
 * the columns stand under each other. Where the bill is folded away (`D-193`)
 * its foot is drawn here.
 *
 * A card or an app takes what is owed on one tap; cash asks how much was
 * handed over; Confirm is the second tap, and a mistaken tender comes off
 * with its ✕.
 *
 * Every figure comes from the server: the discount is previewed by
 * `preview_totals` before the customer is quoted, and the final amount is the
 * one the invoice carries (D-018).
 */
//: Party sizes a table actually asks to split between. Beyond six the guests
//: are usually paying by item, which is a different feature.
const SPLIT_WAYS = [2, 3, 4, 5, 6];

const QUICK_DISCOUNTS = [10, 20, 30, 50];

const props = defineProps<{ orderName: string }>();

const emit = defineEmits<{
  /** Back to the menu, the bill unchanged. */
  back: [];
  /** Paid — straight into the next order. */
  next: [];
  /** Paid — to the list of orders instead. */
  list: [];
}>();

const session = useSessionStore();
const orders = useOrderStore();
const typeFields = useTypeFieldsStore();

const orderName = props.orderName;

const summary = ref<PaymentSummary | null>(null);
const enteringCoupon = ref(false);
const preview = ref<TotalsPreview | null>(null);
const lines = ref<PaymentLine[]>([]);

//: The shares of an even split, and how many have been handed over. Computed
//: on the server (`CLAUDE.md` §5.1) — the last five halalas of 100.00 between
//: three are the whole difficulty.
const shares = ref<number[]>([]);
const settled = ref(0);
const discountType = ref<DiscountKind | null>(null);
const discountValue = ref(0);

/**
 * The promotion the cashier picked, and what there is to pick from (`D-165`).
 *
 * A promotion with `is_auto_apply` off is **offered**, not taken — and the
 * engine shipped with nothing to offer it on: it could be configured, saved and
 * listed as active while no screen showed it and nothing applied it.
 *
 * `mayChoosePromotion` comes from the server with the list, so the choice can be
 * greyed rather than refused after the customer has been told a price (`D-125`).
 * The server checks it again regardless (§5.4).
 */
const chosenPromotion = ref<string | null>(null);
const offers = ref<paymentApi.PromotionOffer[]>([]);
const mayChoosePromotion = ref(false);

/**
 * Points the customer is spending on this bill (`FR-10.5`, `D-189`).
 *
 * The third way to reduce a bill, and it takes the same road as the other two:
 * previewed by `preview_totals`, sent with the payment, checked again by the
 * server against the balance under a lock. The offer — balance, minimum, the
 * most this bill can take — comes from the server with the figures, so the
 * button offers exactly what will be accepted (`D-125`).
 */
const loyaltyPoints = ref(0);
const overrideToken = ref<string | null>(null);
const busy = ref(false);
/**
 * What is on the screen is not yet the price of what is chosen: a preview is on
 * its way, or it failed. Confirm waits — it would send the new discount beside
 * a tender taken against the old total.
 */
const unpriced = ref(false);
/** Why the new figure did not come. Its own line, with the way out on it (`D-445`). */
const pricingFailure = ref<string | null>(null);
const failure = ref<string | null>(null);
/**
 * The screen could not be shown at all — no bill, no methods, nothing to fix.
 *
 * Kept apart from `failure` because the two want opposite things. A bill that
 * would not load has nothing to render, so it takes the screen. A refused
 * payment is the cashier's next move: showing it *instead of* the screen threw
 * away the amounts they had just typed and left them a red sentence and a back
 * button (`D-123`).
 */
const loadFailure = ref<string | null>(null);
/**
 * BR-044 — set when the cashier presses Confirm with no shift open, never
 * standing (D-058).
 *
 * The order screen refuses the Pay button first, so reaching here without a
 * shift means a deep link or a shift that closed while this screen was open.
 * Shown above the columns rather than replacing them: the figures stay
 * readable, which is what the cashier is looking at.
 */
const shiftNotice = ref<string | null>(null);
const done = ref<paymentApi.PaymentResult | null>(null);

// Manager approval (FR-10.4, Screen 9)
const askingPin = ref(false);

const due = computed(() => preview.value?.total_amount ?? summary.value?.total_amount ?? 0);
const paid = computed(() => lines.value.reduce((total, line) => total + (line.amount || 0), 0));
const remaining = computed(() => round(due.value - paid.value));
const tendered = computed(() =>
  lines.value.reduce((total, line) => total + (line.tendered ?? line.amount ?? 0), 0),
);
const change = computed(() => (remaining.value <= 0 ? round(tendered.value - due.value) : 0));

/** True while a share is still waiting to be handed over. */
const splitting = computed(() => settled.value < shares.value.length);

/**
 * `BR-023` — the methods an order type *forces*, when it forces any.
 *
 * An app order is settled by the app, and taking cash for one puts money in the
 * till that the platform also pays out. The server has always refused it; it
 * refused it at Confirm, while this screen showed a sentence above a list of
 * live buttons — so a cashier could tap Cash on a delivery order, count out the
 * change, and only then be told (`D-125`). A rule about which buttons may be
 * used belongs on the buttons.
 *
 * A list rather than the first row, matching `_validate_methods` exactly: a
 * type that forces two methods accepts either, and disabling the second here
 * would forbid what the shop allows.
 */
const forcedMethods = computed(() =>
  (summary.value?.payment_methods ?? [])
    .filter((method) => method.is_forced)
    .map((method) => method.payment_method),
);

function isForbidden(method: PaymentMethodOption): boolean {
  return forcedMethods.value.length > 0 && !forcedMethods.value.includes(method.payment_method);
}

/** Whether a tender on this method is already on the bill — drawn chosen. */
function taken(method: PaymentMethodOption): boolean {
  return lines.value.some((line) => line.method === method.payment_method);
}

/** What the method is, drawn beside its name. */
function icon(method: PaymentMethodOption): ToneIconName {
  if (method.is_cash) return "cash";
  if (method.is_gift_card) return "gift";
  return method.is_credit ? "account" : "card";
}

/**
 * The methods this bill may be paid with, **and only those** (`D-386`): a
 * HungerStation order shows HungerStation's, not ten buttons eight of which
 * are grey. A method the settlement rule closes stays, greyed, because it
 * opens again when the tender that closed it comes off.
 */
const shownMethods = computed(() =>
  (summary.value?.payment_methods ?? []).filter((method) => !isForbidden(method)),
);

/** A gift card is a tender, but the cashier looks for it with the coupon (`D-457`). */
const giftMethods = computed(() => shownMethods.value.filter((method) => method.is_gift_card));
const mainMethods = computed(() => shownMethods.value.filter((method) => !method.is_gift_card));

/**
 * The tenders worth sending. A row of zero is not a payment (`D-123`).
 *
 * A cashier who taps a second method after the first took the whole bill gets a
 * row worth nothing, and the old screen let them carry it all the way to
 * Confirm before the server said "a payment amount must be greater than zero" —
 * by which time the message is about a row nobody is looking at any more.
 * Adding one is prevented below; typing one into an existing row is simply
 * ignored, because an empty tender is nothing and refusing the sale over it
 * would be pedantry at a till with a queue.
 */
const payable = computed(() => lines.value.filter((line) => (line.amount || 0) > 0));

/**
 * Whether tapping a method would do anything at all.
 *
 * Nothing left to pay means a new row would be worth zero. Square and Toast do
 * not let an empty tender be created; the button goes quiet instead, and the
 * cashier edits an amount above to free some of the bill up.
 */
const canTakeMore = computed(() => splitting.value || remaining.value > 0.005);

/**
 * Which way this bill is being settled once the first tender is taken.
 *
 * `D-029` — an order is **settled at the till or billed to an account, never
 * both**: half to a delivery platform and half in cash leaves a
 * partly-outstanding invoice inside a cash-drawer reconciliation. The server
 * has always refused the mix; it refused it at Confirm, after two tenders had
 * been taken and the customer had been told a total. It is a rule about which
 * *buttons* are available, so it belongs on the buttons (`D-125`).
 */
const settlementKind = computed<"credit" | "till" | null>(() => {
  const first = lines.value[0];
  if (!first) return null;

  const method = summary.value?.payment_methods.find(
    (row) => row.payment_method === first.method,
  );
  return method?.is_credit ? "credit" : "till";
});

function mixesSettlement(method: PaymentMethodOption): boolean {
  if (!settlementKind.value) return false;
  return (method.is_credit ? "credit" : "till") !== settlementKind.value;
}

/**
 * A setup fault that stops the sale before it starts (`D-125`).
 *
 * The server reports it when the screen opens instead of throwing it out of the
 * Sales Invoice at Confirm. There is nothing the cashier can do about it at the
 * till, so the methods go quiet and the sentence names the document a manager
 * has to fix.
 */
const blocker = computed(() => summary.value?.blocker ?? null);

/**
 * Nothing can be tendered on this bill at all — a setup fault, or an order that
 * already has an invoice (`BR-016`).
 *
 * The already-paid case put its sentence on the screen and then left every
 * button live, so a cashier could compose a whole second payment on a bill that
 * was settled and be refused at the end of it. A message the buttons contradict
 * is a message nobody reads (`D-125`).
 */
const blocked = computed(() => Boolean(blocker.value) || Boolean(summary.value?.already_paid));

/**
 * A bill an offer took to zero — a free coffee and nothing else — closes with no
 * tender at all. It used to need a payment row, and none could be added to a
 * bill with nothing left on it, so the cashier was stuck. The server posts it
 * as a zero invoice (`_assert_tendered`). Read only once the bill has loaded:
 * a zero `due` before then is "not known yet", not "free".
 */
const nothingToPay = computed(() => Boolean(summary.value) && due.value <= 0.005);

const canConfirm = computed(
  () =>
    !busy.value &&
    !unpriced.value &&
    !blocked.value &&
    (payable.value.length > 0 || nothingToPay.value) &&
    remaining.value <= 0.005 &&
    !done.value,
);
const needsApproval = computed(() => Boolean(preview.value?.requires_override));

/**
 * The two reductions, told apart (`D-163`) — one subtraction, in `api/order`.
 *
 * The preview is the live figure while a discount is being typed and the stored
 * summary is what the bill already holds, so both sources are read the same way
 * here as everywhere else on this screen.
 *
 * **The manager approving a discount must be shown the discount**, not the
 * discount plus an offer that was applied before anybody asked. Reading one
 * folded figure is how an approval that was never needed gets requested, and how
 * one that was needed does not.
 */
const reductions = computed(() =>
  reductionsOn(
    preview.value ?? (summary.value ? { ...summary.value } : null),
  ),
);

/**
 * What this customer's points can do on the bill as it now stands, or `null`
 * when the bill is outside the scheme — and then the column says nothing.
 *
 * The preview's when there is one, because the most a bill can take is a share
 * of what is left after the discount and the offer the cashier is choosing.
 */
const loyalty = computed(() => (preview.value ?? summary.value)?.loyalty ?? null);

function round(value: number): number {
  return Math.round(value * 100) / 100;
}

function money(value: number): string {
  return formatNumber(value, 2);
}

/**
 * A bill this device composed while the line was down (09 §5, D-073).
 *
 * There is no summary to fetch — the order only exists here — so the figures
 * come from the store, which built them with the same arithmetic the server
 * uses (`D-071`). Everything else on this screen is the same.
 */
const offline = computed(() => orders.offline !== null);

/**
 * The offline bill as this screen reads one.
 */
function onDevice(bill: NonNullable<typeof orders.order>): PaymentSummary {
  return {
    order_name: bill.order_name,
    subtotal: bill.subtotal,
    discount_amount: bill.discount_amount,
    // **No promotion offline** — the engine reads the promotion table and the
    // clock on the server (`D-163`). Carried through as none rather than left
    // out, so this screen shows the same bill the till showed.
    promotion_amount: bill.promotion_amount,
    promotion_title: bill.promotion_title,
    promotion_title_ar: bill.promotion_title_ar,
    tax_amount: bill.tax_amount,
    total_amount: bill.total_amount,
    already_paid: false,
    sales_invoice: null,
    // Offline the invoice is not written here, so there is nothing to block
    // yet; the replay asks the same question when it reaches the server.
    blocker: null,
    // The terminal's own methods. Which ones an order *type* forbids
    // (`BR-023`) is on the server, so the replay is what enforces it — a
    // device that guessed would refuse a method the shop allows.
    payment_methods: (session.data?.payment_methods ?? []).map((row) => ({
      payment_method: row.mode_of_payment,
      is_forced: 0 as const,
      is_default: row.default,
      is_cash: row.is_cash,
      is_credit: row.is_credit,
      asks_amount: row.asks_amount,
    })),
  };
}

onMounted(async () => {
  if (offline.value) {
    const bill = orders.order;
    // The bill is only in memory, so a reload or a fresh tab arrives here with
    // nothing to pay. Said out loud: this screen used to render its header and
    // then nothing at all, which reads as a broken app rather than a lost bill.
    if (!bill) {
      loadFailure.value = t("offline.billGone");
      return;
    }

    summary.value = onDevice(bill);
    return;
  }

  await refresh();
});

watch(
  () => orders.order?.total_amount,
  (now, before) => {
    if (done.value || now === before || before === undefined) return;
    if (offline.value) {
      // Edited beside this screen: a tender against the old figure would be
      // queued with it, and refused when it reached the server.
      if (orders.order) summary.value = onDevice(orders.order);
      return;
    }
    clearTenders();
    void refresh();
  },
);

/**
 * Read the bill and what it is offered, from the server.
 *
 * Split out of `onMounted` so a coupon can re-run it (`D-248`): a code both
 * changes the figures and can bring an offer into the list, so refetching one
 * without the other would leave the screen half true.
 */
async function refresh(): Promise<void> {
  // `orderName` is the route's, set at the top of this file. Reading it off the
  // store instead shadowed it with a value that is null until the bill loads,
  // and the screen sat on "loading" for ever.
  if (offline.value) return;

  try {
    summary.value = await paymentApi.getPaymentSummary(orderName);
    if (summary.value.already_paid) {
      failure.value = t("pay.alreadyPaid", { invoice: summary.value.sales_invoice ?? "" });
    }
  } catch (cause) {
    loadFailure.value = cause instanceof Error ? cause.message : String(cause);
  }

  // **Asked separately, and it must not be able to stop a payment.** What is on
  // offer is worth showing and taking the money is worth more: an offers call
  // that failed inside the block above would leave the screen with no bill at
  // all over a list nobody has to use (`D-165`).
  try {
    const available = await paymentApi.promotionOffers(orderName);
    offers.value = available.offers;
    mayChoosePromotion.value = available.may_choose;
    chosenPromotion.value = available.offers.find((offer) => offer.is_chosen)?.name ?? null;
  } catch {
    // No list, and the automatic promotions still apply themselves.
    offers.value = [];
  }

  // The bill moved under whatever was already chosen on this screen, so the
  // figure for the two together is asked for again.
  await reprice();
}

/** Which preview was asked for last; an answer to an earlier one is dropped. */
let latestPreview = 0;

/**
 * What the bill comes to with whatever has been chosen (FR-10.4, `D-165`).
 *
 * One call for both, because they are one question — *reduce this bill* — and
 * the server folds them into one figure anyway. Two calls would let the screen
 * show a total neither of them produced.
 */
async function reprice(): Promise<void> {
  const mine = ++latestPreview;
  pricingFailure.value = null;
  if (
    !discountType.value &&
    !discountValue.value &&
    !chosenPromotion.value &&
    !loyaltyPoints.value
  ) {
    preview.value = null;
    unpriced.value = false;
    return;
  }

  unpriced.value = true;
  try {
    const answer = await paymentApi.previewTotals(
      orderName,
      discountType.value,
      discountValue.value,
      chosenPromotion.value,
      loyaltyPoints.value,
    );
    if (mine !== latestPreview) return;
    preview.value = answer;
    unpriced.value = false;
  } catch (cause) {
    if (mine !== latestPreview) return;
    pricingFailure.value = cause instanceof Error ? cause.message : String(cause);
  }
}

// **The approval belongs to the discount, so only the discount drops it.** A
// token is bound to a percentage a manager approved; picking a promotion does
// not change that percentage, and dropping it there would send the cashier back
// to the manager for a figure already approved.
watch([discountType, discountValue], () => {
  overrideToken.value = null;
  void reprice();
});

/**
 * A tender is money against a figure. When a discount, an offer or points move
 * the figure, what was taken no longer pays it, and is taken again.
 */
watch(due, () => {
  if (done.value) return;
  clearTenders();
});

/** Said out loud: a cashier who had typed the cash is looking at the bill, not at the rows (`D-477`). */
function clearTenders(): void {
  if (lines.value.length) useNoticeStore().info(t("pay.tendersCleared"));
  lines.value = [];
  clearSplit();
}

watch(chosenPromotion, () => void reprice());
watch(loyaltyPoints, () => void reprice());

/**
 * A bigger discount leaves less for the points to pay, so the most the bill can
 * take may drop under what was already chosen. Brought down to it rather than
 * left to be refused at Confirm (`D-125`).
 */
watch(
  () => loyalty.value?.max_points,
  (most) => {
    if (loyaltyPoints.value > (most ?? 0)) loyaltyPoints.value = most ?? 0;
  },
);

/** Spend as much as the bill can take, or tap again to spend nothing. */
function toggleLoyalty(): void {
  loyaltyPoints.value = loyaltyPoints.value ? 0 : (loyalty.value?.max_points ?? 0);
  if (loyaltyPoints.value && rewards.value.some((row) => row.name === chosenPromotion.value)) {
    chosenPromotion.value = null;
  }
}

const rewards = computed(() => loyalty.value?.rewards ?? []);

/** A button only for a reward this bill can take now; the rest are a line of text. */
const readyRewards = computed(() => rewards.value.filter((row) => row.missing <= 0 && row.benefit > 0));
const laterRewards = computed(() => rewards.value.filter((row) => row.missing > 0 || row.benefit <= 0));

/** A reward is the points' other use, so choosing one leaves none for money (`D-454`). */
function chooseReward(name: string): void {
  choosePromotion(name);
  if (chosenPromotion.value) loyaltyPoints.value = 0;
}

function whyNotYet(reward: LoyaltyReward): string {
  return reward.missing > 0
    ? t("pay.rewardMissing", { points: formatNumber(reward.missing, 0) })
    : t("pay.rewardNotOrdered");
}

/**
 * Pick an offer, or tap the chosen one again to drop it.
 *
 * Dropping hands the bill back to the automatic pick rather than to nothing:
 * a promotion the shop advertised and applies by itself is not something a
 * cashier removes by changing their mind about a different one.
 */
function choosePromotion(name: string): void {
  chosenPromotion.value = chosenPromotion.value === name ? null : name;
}

/** Chosen or not, drawn one way in every column. */
function choiceClass(on: boolean): string {
  return on ? "border-primary bg-primary text-primary-contrast" : "border-line bg-surface hover:bg-background";
}

function setDiscount(kind: DiscountKind | null, value: number): void {
  discountType.value = kind;
  discountValue.value = value;
}

/** A ready percentage, or the chosen one again to drop it. */
function quickDiscount(percentage: number): void {
  if (isQuick(percentage)) setDiscount(null, 0);
  else setDiscount("percentage", percentage);
}

function isQuick(percentage: number): boolean {
  return discountType.value === "percentage" && discountValue.value === percentage;
}

/** The keyed discount's popup; the ready percentages need none. */
const discounting = ref(false);

const keyedDiscount = computed(
  () => discountValue.value > 0 && !QUICK_DISCOUNTS.some((percentage) => isQuick(percentage)),
);

/** A keyed discount is said on its button, so it is seen without opening it. */
const discountLabel = computed(() => {
  if (!keyedDiscount.value) return t("pay.discountOther");
  return discountType.value === "percentage"
    ? `−${formatNumber(discountValue.value, Number.isInteger(discountValue.value) ? 0 : 2)}%`
    : `−${money(discountValue.value)}`;
});

/** Whether the bill stands beside this column, and its foot can hold the end of the sale. */
const beside = window.matchMedia?.("(min-width: 1024px)");
const billBeside = ref(beside?.matches ?? true);
const onResize = (event: MediaQueryListEvent) => (billBeside.value = event.matches);
beside?.addEventListener("change", onResize);
onUnmounted(() => beside?.removeEventListener("change", onResize));

/** The method whose amount is being chosen, or `null` while the sheet is shut. */
const tendering = ref<PaymentMethodOption | null>(null);

/**
 * `D-256` — the card a gift-card tender will come off, and the method waiting
 * for it. A card is the one method whose limit the cashier cannot see, so it is
 * looked up before the amount is taken rather than refused afterwards.
 */
const askingForCard = ref<PaymentMethodOption | null>(null);
const heldCard = ref<{ number: string; balance: number } | null>(null);

/** What this tender may be, which for a card is capped by what is on it. */
const tenderCeiling = computed(() =>
  heldCard.value ? Math.min(nextDue.value, heldCard.value.balance) : nextDue.value,
);

function chooseMethod(method: PaymentMethodOption): void {
  if (method.is_gift_card) {
    askingForCard.value = method;
    return;
  }

  tendering.value = method;
  // `D-461` — every method asks how much, for a guest may put five on the card
  // and the rest in cash. A manager who wants the one tap of `D-386` turns the
  // question off on the method; cash always asks, or there is no change to give.
  if (method.asks_amount === 0 && !method.is_cash) takeTender(nextDue.value);
}

function cardChosen(card: { number: string; balance: number }): void {
  heldCard.value = card;
  tendering.value = askingForCard.value;
  askingForCard.value = null;
}

/** What the sheet offers first: this person's share, or the whole balance. */
const nextDue = computed(() =>
  splitting.value ? shares.value[settled.value] : Math.max(remaining.value, 0),
);

/**
 * FR-10.2 — take a tender on the method the cashier chose.
 *
 * `amount` is what goes onto the bill and can never exceed what is owed;
 * `tendered` is what was handed over, which for cash may be more and is where
 * the change comes from. A card is never handed more than the bill, so the two
 * are the same figure there.
 */
function takeTender(chosen: number): void {
  const method = tendering.value;
  if (!method) return;

  const amount = round(Math.min(chosen, tenderCeiling.value));
  const tendered = method.is_cash ? chosen : amount;

  const card = heldCard.value;
  // **Two cards on one bill are two lines.** Every other method merges — four
  // people paying cash are one cash line — but a gift-card line names the card
  // it comes off, and merging them would spend one number for both.
  const existing = card
    ? undefined
    : lines.value.find((line) => line.method === method.payment_method);
  if (existing) {
    // Four people paying cash are one cash line: the invoice records what the
    // drawer holds, not who handed over which note. Without this a split would
    // need the same method four times, and the till would reconcile against
    // rows that mean nothing.
    existing.amount = round(existing.amount + amount);
    existing.tendered = round((existing.tendered ?? existing.amount) + tendered);
  } else {
    lines.value.push({
      method: method.payment_method,
      amount,
      tendered,
      ...(card ? { gift_card: card.number } : {}),
    });
  }

  heldCard.value = null;

  if (splitting.value) settled.value += 1;
  tendering.value = null;
}

function removeMethod(index: number): void {
  lines.value.splice(index, 1);
  // The shares no longer describe what has been taken, and a progress line
  // that lies is worse than none.
  clearSplit();
}

function splitInto(ways: number): void {
  if (!summary.value || unpriced.value) return;

  const asOf = due.value;
  void paymentApi
    .splitEvenly(orderName, ways, {
      discount_type: discountType.value,
      discount_value: discountValue.value,
      promotion: chosenPromotion.value,
      loyalty_points: loyaltyPoints.value,
    })
    .then((split) => {
      // The bill moved while the shares were being worked out.
      if (due.value !== asOf) return;
      shares.value = split.shares;
      settled.value = 0;
      lines.value = [];
    })
    .catch((cause) => {
      failure.value = cause instanceof Error ? cause.message : String(cause);
    });
}

function chooseSplit(ways: number): void {
  if (ways === shares.value.length) clearSplit();
  else splitInto(ways);
}

function clearSplit(): void {
  shares.value = [];
  settled.value = 0;
}

/**
 * Exchange the manager's PIN for a token (FR-10.4, BR-031).
 *
 * The sheet that collects it is `ManagerPinDialog`, shared with the return
 * screen (`D-147`); what is particular to a discount is this call — the
 * approver's own ceiling has to cover the figure, which a plain yes/no
 * override does not ask.
 */
async function approveDiscount(pin: string, reason: string): Promise<string> {
  const approval = await paymentApi.validateDiscountOverride({
    pin,
    percentage: preview.value?.discount_percentage ?? 0,
    reason,
    branch: session.branch ?? "",
    pos_profile: session.profile?.name ?? "",
    order_name: orderName,
  });

  return approval.override_token;
}

function onApproved(token: string): void {
  overrideToken.value = token;
  askingPin.value = false;
  void confirm();
}

/**
 * What the cashier typed at the close, kept for a second press: a payment the
 * server refuses for another reason must not make them type it all again.
 */
const closeAnswers = ref<Record<string, string>>({});

/** The order type's "on close" questions, filled with what is known (`D-433`). */
async function askAtClose(): Promise<Record<string, string> | null> {
  const bill = orders.order?.order_name === orderName ? orders.order : null;
  const type = session.orderTypes.find((row) => row.name === bill?.order_type);
  if (!bill || !type) return {};

  const answers = await typeFields.ask(type, "on_close", { ...bill.order_type_data, ...closeAnswers.value });
  if (answers) closeAnswers.value = answers;
  return answers;
}

async function confirm(): Promise<void> {
  if (!canConfirm.value) return;

  // BR-044 — a drawer that has been counted takes no more money (D-055). Said
  // on the press, not before it, so the screen carries no standing warning.
  if (!session.canSell) {
    shiftNotice.value = session.disabled ? t("home.terminalDisabledHint") : t("home.shiftRequired");
    return;
  }

  if (needsApproval.value && !overrideToken.value) {
    askingPin.value = true;
    return;
  }

  // `D-433` — the type's questions for the close, before any money is taken.
  // Online only: offline selling is frozen (`D-083`) and its queue entry does
  // not carry them.
  let asked: Record<string, string> = {};
  if (!offline.value) {
    const answers = await askAtClose();
    if (!answers) return;
    asked = answers;
  }

  busy.value = true;
  failure.value = null;

  try {
    // D-073 — offline the whole bill goes into the queue as one entry and
    // lands, once, when the connection returns. Nothing is sent now, so there
    // is no invoice number to show; the amount and the change are real.
    if (offline.value) {
      const total = due.value;
      const change = Math.max(round(tendered.value - total), 0);

      if (await orders.payOffline(payable.value.map((line) => ({ ...line })))) {
        done.value = {
          order_name: orderName,
          sales_invoice: "",
          total_amount: total,
          change_amount: change,
        } as paymentApi.PaymentResult;
      } else {
        failure.value = orders.error;
      }
      return;
    }

    done.value = await paymentApi.processPayment({
      order_name: orderName,
      payments: payable.value,
      discount_type: discountType.value,
      discount_value: discountValue.value,
      promotion: chosenPromotion.value,
      manager_override_token: overrideToken.value,
      loyalty_points_redeemed: loyaltyPoints.value,
      order_type_data: asked,
    });
    // The bill beside this pane is paid too: until it says so, the guest's screen
    // keeps their order up in place of thanking them (`D-491`).
    if (orders.order?.order_name === orderName) {
      orders.order.status = "closed";
      orders.order.total_amount = done.value.total_amount;
    }
  } catch (cause) {
    failure.value = cause instanceof Error ? cause.message : String(cause);
    if (!(cause instanceof ApiError && cause.isOffline)) await askAgain();
  } finally {
    busy.value = false;
  }
}

/**
 * The server refused: price the bill again, so the next try is not the same one
 * (`D-444`). An offer may have begun or ended since this screen opened.
 *
 * What the cashier chose stays chosen, and a failure here leaves the refusal on
 * the screen — it is the sentence that matters.
 */
async function askAgain(): Promise<void> {
  try {
    summary.value = await paymentApi.getPaymentSummary(orderName);
  } catch {
    return;
  }
  await reprice();
}
</script>

<template>
  <!-- Stops growing (`D-458`): past this a wide screen stretched every button.
       It stays against the bill, and what is left over is empty. On a low screen
       the figures close up, so the ways to pay keep the room (`D-475`). -->
  <section class="ms-auto flex min-h-0 w-full max-w-[60rem] flex-col gap-4 [@media(max-height:640px)]:gap-2">
    <header class="flex shrink-0 items-center gap-3">
      <BackButton
        class="[@media(max-height:640px)]:h-11"
        @click="emit('back')"
      />
      <h1 class="text-xl font-semibold leading-tight">
        {{ t("pay.title") }}
      </h1>
    </header>

    <p
      v-if="shiftNotice && !done"
      role="alert"
      class="rounded-[10px] bg-status-reserved/10 p-3 text-sm text-status-reserved"
    >
      {{ shiftNotice }}
    </p>

    <!-- Paid: the change, read across the counter, and straight on. -->
    <section
      v-if="done"
      class="m-auto w-full max-w-sm rounded-xl border border-line bg-surface p-8 text-center"
    >
      <p class="mb-2 text-lg font-semibold text-status-available">
        {{ t("pay.paid") }}
      </p>
      <p class="rpos-numeric mb-1 text-3xl font-semibold">
        {{ money(done.total_amount) }}
      </p>
      <p
        v-if="done.change_amount > 0"
        class="rpos-numeric mb-4 rounded-[10px] bg-status-available/10 p-3 text-2xl font-semibold text-status-available"
      >
        {{ t("pay.change") }}: {{ money(done.change_amount) }}
      </p>
      <!-- What the bill earned, said while the guest is still at the counter
           — the moment a loyalty scheme is actually noticed (`D-189`). -->
      <p
        v-if="done.loyalty_points_earned"
        class="mb-4 text-sm text-secondary"
      >
        {{
          t("pay.loyaltyEarned", {
            points: formatNumber(done.loyalty_points_earned, 0),
            balance: formatNumber(done.loyalty_balance ?? 0, 0),
          })
        }}
      </p>
      <!-- Offline there is no invoice number yet, and saying so is the point:
           the money is taken, the document is not written (D-073). -->
      <p
        v-if="done.sales_invoice"
        class="rpos-numeric mb-6 text-sm text-muted"
      >
        {{ done.sales_invoice }}
      </p>
      <p
        v-else
        class="mb-6 text-sm text-status-cleaning"
      >
        {{ t("offline.paid") }}
      </p>

      <div class="flex flex-col gap-2">
        <button
          type="button"
          class="min-h-14 w-full rounded-[10px] bg-primary px-4 font-semibold text-primary-contrast"
          @click="emit('next')"
        >
          {{ t("pay.newOrder") }}
        </button>
        <button
          type="button"
          class="min-h-tap w-full rounded-[10px] px-4 font-medium text-subtle"
          @click="emit('list')"
        >
          {{ t("nav.orders") }}
        </button>
      </div>
    </section>

    <p
      v-else-if="loadFailure"
      role="alert"
      class="rounded-[10px] bg-danger/10 p-4 text-danger"
    >
      {{ loadFailure }}
    </p>

    <template v-else-if="summary">
      <!-- Something the cashier can fix, said **above** the cards and not
           instead of them (`D-123`). -->
      <p
        v-if="failure"
        role="alert"
        class="shrink-0 rounded-[10px] bg-danger/10 px-4 py-3 text-sm text-danger"
      >
        {{ failure }}
      </p>
      <!-- Confirm waits for the figure, so the way to ask again is here. -->
      <div
        v-if="pricingFailure"
        role="alert"
        class="flex shrink-0 items-center justify-between gap-3 rounded-[10px] bg-danger/10 px-4 py-2 text-sm text-danger"
      >
        <span>{{ t("pay.notPriced") }} {{ pricingFailure }}</span>
        <button
          type="button"
          class="min-h-tap shrink-0 rounded-[10px] border border-danger px-4 font-semibold"
          @click="reprice"
        >
          {{ t("pay.priceAgain") }}
        </button>
      </div>
      <p
        v-if="blocker"
        role="alert"
        class="shrink-0 rounded-[10px] bg-danger/10 px-3 py-2 text-sm text-danger"
      >
        {{ blocker }}
      </p>

      <!-- The columns scroll if they must; the figures under them never do (`D-124`). -->
      <div
        class="grid min-h-0 flex-1 content-start gap-3.5 overflow-y-auto sm:content-stretch sm:grid-cols-[minmax(0,1.25fr)_minmax(0,1fr)_minmax(0,1.6fr)] xl:grid-cols-[minmax(0,1.2fr)_minmax(0,1.05fr)_minmax(0,1fr)_minmax(0,1.75fr)]"
        :inert="busy"
      >
        <!-- First here and last across: beside the bill, and first on a phone. -->
        <section
          data-column="methods"
          class="rpos-pay-column sm:order-last"
        >
          <h2 class="flex min-h-5 items-center gap-2 text-sm font-medium text-subtle xl:min-h-7">
            <ToneIcon
              name="wallet"
              class="h-5 w-5 xl:h-7 xl:w-7"
            />
            {{ t("pay.methods") }}
          </h2>
          <button
            v-for="method in mainMethods"
            :key="method.payment_method"
            type="button"
            class="flex min-h-[5.25rem] items-center gap-4 rounded-[10px] border px-4 text-start transition duration-100 ease-rpos"
            :class="
              taken(method)
                ? 'border-primary bg-primary text-primary-contrast'
                : 'border-line bg-surface hover:bg-background disabled:opacity-40'
            "
            :disabled="blocked || !canTakeMore || mixesSettlement(method)"
            @click="chooseMethod(method)"
          >
            <ToneIcon
              :name="icon(method)"
              class="h-12 w-12"
            />
            <span
              data-method-label
              class="line-clamp-2 min-w-0 text-lg font-medium"
            >{{ methodName(method.payment_method) }}</span>
          </button>
          <!-- Why half the list went quiet (`D-029`). -->
          <p
            v-if="canTakeMore && settlementKind && shownMethods.some(mixesSettlement)"
            class="text-sm text-subtle"
          >
            {{ settlementKind === "credit" ? t("pay.creditOnly") : t("pay.tillOnly") }}
          </p>
        </section>

        <section
          data-column="discount"
          class="rpos-pay-column sm:order-3"
        >
          <h2 class="flex min-h-5 items-center gap-2 text-sm font-medium text-subtle xl:min-h-7">
            <ToneIcon
              name="discount"
              class="h-5 w-5 xl:h-7 xl:w-7"
            />
            {{ t("pay.discount") }}
          </h2>
          <div class="grid grid-cols-4 gap-2.5 sm:grid-cols-1">
            <button
              v-for="percentage in QUICK_DISCOUNTS"
              :key="percentage"
              type="button"
              class="rpos-numeric min-h-14 rounded-[10px] border text-lg font-medium"
              :class="[choiceClass(isQuick(percentage)), isQuick(percentage) ? '' : 'text-primary']"
              :aria-pressed="isQuick(percentage)"
              @click="quickDiscount(percentage)"
            >
              {{ percentage }}%
            </button>
          </div>
          <button
            type="button"
            data-discount-other
            class="min-h-14 rounded-[10px] border px-2 text-[15px]"
            :class="[choiceClass(keyedDiscount), keyedDiscount ? 'rpos-numeric' : '']"
            @click="discounting = true"
          >
            {{ discountLabel }}
          </button>
        </section>

        <!-- One column on a narrower till, two where there is room. -->
        <div class="flex min-w-0 flex-col gap-3.5 sm:order-1 xl:contents">
          <section
            data-column="guest"
            class="rpos-pay-column xl:order-1"
          >
            <!-- **The customer's own points** (`FR-10.5`, `D-189`): a free
                 coffee nobody sees is one nobody is told about (`D-454`). -->
            <template v-if="loyalty">
              <h2 class="flex min-h-5 items-center gap-2 text-sm font-medium text-subtle xl:min-h-7">
                <ToneIcon
                  name="points"
                  class="h-5 w-5 xl:h-7 xl:w-7"
                />
                {{ t("pay.loyalty") }} · {{ t("pay.loyaltyPoints", { points: formatNumber(loyalty.balance, 0) }) }}
              </h2>
              <button
                v-for="reward in readyRewards"
                :key="reward.name"
                type="button"
                data-reward
                class="flex min-h-12 items-center gap-3 rounded-[10px] border px-3 py-1.5 text-start xl:min-h-14"
                :class="choiceClass(chosenPromotion === reward.name)"
                :aria-pressed="chosenPromotion === reward.name"
                @click="chooseReward(reward.name)"
              >
                <ToneIcon
                  name="reward"
                  class="h-9 w-9"
                />
                <span class="min-w-0 flex-1">
                  <span class="line-clamp-2 text-[15px] leading-snug">{{ pick(reward.title_ar, reward.title) }}</span>
                  <span class="flex justify-between gap-2 text-xs">
                    <span class="opacity-70">{{ t("pay.loyaltyPoints", { points: formatNumber(reward.points, 0) }) }}</span>
                    <span class="rpos-numeric">−{{ money(reward.benefit) }}</span>
                  </span>
                </span>
              </button>
              <p
                v-for="reward in laterRewards"
                :key="reward.name"
                data-reward-later
                class="text-xs text-subtle"
              >
                {{ pick(reward.title_ar, reward.title) }}: {{ whyNotYet(reward) }}
              </p>
              <button
                v-if="loyalty.max_points > 0"
                type="button"
                data-loyalty
                class="flex min-h-12 items-center gap-3 rounded-[10px] border px-3 py-1.5 text-start xl:min-h-14"
                :class="choiceClass(loyaltyPoints > 0)"
                :aria-pressed="loyaltyPoints > 0"
                @click="toggleLoyalty"
              >
                <ToneIcon
                  name="points"
                  class="h-9 w-9"
                />
                <span class="min-w-0 flex-1">
                  <span class="block text-[15px] leading-snug">
                    {{ t("pay.loyaltyUse", { points: formatNumber(loyaltyPoints || loyalty.max_points, 0) }) }}
                  </span>
                  <span class="rpos-numeric block text-end text-xs">−{{
                    money(loyaltyPoints ? (preview?.loyalty_amount ?? loyalty.max_amount) : loyalty.max_amount)
                  }}</span>
                </span>
              </button>
              <p
                v-else-if="loyalty.as_money !== 0"
                class="text-xs text-subtle"
              >
                {{
                  loyalty.balance < loyalty.min_points
                    ? t("pay.loyaltyBelowMinimum", { points: formatNumber(loyalty.min_points, 0) })
                    : t("pay.loyaltyNothingFits")
                }}
              </p>
            </template>

            <!-- An even split between the table (`FR-10.3`). -->
            <h2
              class="flex min-h-5 items-center gap-2 text-sm font-medium text-subtle xl:min-h-7"
              :class="loyalty ? 'mt-2.5' : ''"
            >
              <ToneIcon
                name="split"
                class="h-5 w-5 xl:h-7 xl:w-7"
              />
              {{ t("pay.split") }}
            </h2>
            <div class="grid grid-cols-5 gap-2.5 sm:grid-cols-3">
              <button
                v-for="ways in SPLIT_WAYS"
                :key="ways"
                type="button"
                data-split
                class="rpos-numeric min-h-12 rounded-[10px] border text-lg xl:min-h-14"
                :class="choiceClass(shares.length === ways)"
                :aria-pressed="shares.length === ways"
                @click="chooseSplit(ways)"
              >
                {{ ways }}
              </button>
            </div>
          </section>

          <section
            data-column="offers"
            class="rpos-pay-column grow xl:order-2"
          >
            <h2 class="flex min-h-5 items-center gap-2 text-sm font-medium text-subtle xl:min-h-7">
              <ToneIcon
                name="offer"
                class="h-5 w-5 xl:h-7 xl:w-7"
              />
              {{ t("pay.offersCards") }}
            </h2>
            <button
              v-for="offer in offers"
              :key="offer.name"
              type="button"
              data-offer
              :disabled="!mayChoosePromotion"
              class="flex min-h-12 items-center gap-3 rounded-[10px] border px-3 py-1.5 text-start xl:min-h-14 disabled:cursor-not-allowed disabled:opacity-50"
              :class="choiceClass(chosenPromotion === offer.name)"
              :aria-pressed="chosenPromotion === offer.name"
              @click="choosePromotion(offer.name)"
            >
              <ToneIcon
                name="offer"
                class="h-9 w-9"
              />
              <span class="min-w-0 flex-1">
                <span class="line-clamp-2 text-[15px] leading-snug">{{ pick(offer.title_ar, offer.title) }}</span>
                <span class="rpos-numeric block text-end text-xs">−{{ money(offer.benefit) }}</span>
              </span>
            </button>
            <p
              v-if="offers.length && !mayChoosePromotion"
              class="text-xs text-subtle"
            >
              {{ t("pay.promotionNeedsRight") }}
            </p>
            <button
              type="button"
              data-coupon
              class="flex min-h-12 items-center gap-3 rounded-[10px] border px-3 text-start xl:min-h-14"
              :class="choiceClass(Boolean(summary.coupon))"
              @click="enteringCoupon = true"
            >
              <ToneIcon
                name="coupon"
                class="h-9 w-9"
              />
              <span class="min-w-0 truncate text-[15px]">{{ summary.coupon?.code ?? t("pay.coupon") }}</span>
            </button>
            <button
              v-for="method in giftMethods"
              :key="method.payment_method"
              type="button"
              class="flex min-h-12 items-center gap-3 rounded-[10px] border px-3 text-start xl:min-h-14 disabled:opacity-40"
              :class="choiceClass(taken(method))"
              :disabled="blocked || !canTakeMore || mixesSettlement(method)"
              @click="chooseMethod(method)"
            >
              <ToneIcon
                :name="icon(method)"
                class="h-9 w-9"
              />
              <span
                data-method-label
                class="line-clamp-2 min-w-0 text-[15px] leading-snug"
              >{{ methodName(method.payment_method) }}</span>
            </button>
          </section>
        </div>
      </div>

      <!-- What is due, what came in, and what goes back. It grows upwards, so a
           tender appearing here moves no button. -->
      <section
        data-taken
        class="shrink-0 overflow-hidden rounded-xl border border-line bg-surface"
        :inert="busy"
      >
        <!-- Each tender, with its own way out (`D-123`). -->
        <div
          v-if="lines.length"
          class="flex max-h-32 flex-wrap gap-2 overflow-y-auto border-b border-line p-2.5"
        >
          <div
            v-for="(line, index) in lines"
            :key="line.method + index"
            class="flex items-center gap-2.5 rounded-[10px] bg-background ps-4"
          >
            <span>{{ methodName(line.method) }}</span>
            <span class="rpos-numeric font-medium">{{ money(line.tendered ?? line.amount) }}</span>
            <button
              type="button"
              class="grid h-12 w-12 place-items-center text-muted hover:text-danger"
              :aria-label="t('action.remove')"
              @click="removeMethod(index)"
            >
              <AppIcon
                name="close"
                :size="18"
              />
            </button>
          </div>
        </div>

        <p
          v-if="shares.length"
          class="border-b border-line px-5 py-2.5 text-sm text-subtle"
        >
          {{
            splitting
              ? t("pay.splitProgress", {
                done: settled,
                ways: shares.length,
                amount: money(shares[settled]),
              })
              : t("pay.splitSettled", { ways: shares.length })
          }}
        </p>

        <div class="grid min-h-24 grid-cols-[1fr_1fr_1.3fr] [@media(max-height:640px)]:min-h-14 [@media(max-height:640px)]:[&>*]:flex [@media(max-height:640px)]:[&>*]:flex-wrap [@media(max-height:640px)]:[&>*]:items-center [@media(max-height:640px)]:[&>*]:justify-center [@media(max-height:640px)]:[&>*]:gap-x-3 [@media(max-height:640px)]:[&>*]:py-1 divide-x divide-line text-center rtl:divide-x-reverse">
          <div class="grid content-center gap-1 px-1 py-3">
            <span class="text-sm text-muted">{{ t("pay.due") }}</span>
            <span class="rpos-numeric text-xl font-semibold sm:text-3xl">{{ money(due) }}</span>
          </div>
          <div class="grid content-center gap-1 px-1 py-3">
            <span class="text-sm text-muted">{{ t("pay.received") }}</span>
            <span class="rpos-numeric text-xl font-semibold sm:text-3xl">{{ money(tendered) }}</span>
          </div>
          <div
            v-if="change > 0"
            data-pay-change
            class="grid content-center gap-1 bg-status-available/10 px-1 py-3 text-status-available"
          >
            <span class="text-sm">{{ t("pay.change") }}</span>
            <span class="rpos-numeric text-3xl font-semibold leading-none sm:text-[2.75rem]">{{ money(change) }}</span>
          </div>
          <div
            v-else
            class="grid content-center gap-1 px-1 py-3"
          >
            <span class="text-sm text-muted">{{ t("pay.remaining") }}</span>
            <span
              class="rpos-numeric text-xl font-semibold sm:text-3xl"
              :class="remaining > 0 ? 'text-accent-gold' : ''"
            >{{ money(Math.max(remaining, 0)) }}</span>
          </div>
        </div>
      </section>
    </template>

    <!-- `D-074` — never a blank column while the bill is on its way. -->
    <p
      v-else
      class="m-4 text-center text-muted"
    >
      {{ t("common.loading") }}
    </p>

    <!-- The foot of the bill (`D-456`): what came off it, what it comes to, and
         the one button that ends the sale — where Pay was pressed. -->
    <Teleport
      v-if="summary && !loadFailure"
      defer
      to="[data-pay-foot]"
      :disabled="!billBeside"
    >
      <div
        class="shrink-0"
        :class="billBeside ? '' : 'mt-auto overflow-hidden rounded-xl border border-line bg-surface'"
      >
        <!-- First, so that a line appearing here pushes the bill up and never
             moves a button from under the finger. -->
        <dl class="space-y-1.5 border-t border-line px-[22px] py-3 text-sm [@media(max-height:640px)]:py-1.5">
          <CouponWaiting :coupon="summary.coupon" />
          <!-- What brought it down, each named (`BR-032`, `D-163`, `D-189`). -->
          <div
            v-if="reductions.promotion"
            class="flex justify-between gap-3 text-status-available"
          >
            <dt class="truncate">
              {{ reductions.promotion.title }}
            </dt>
            <dd class="rpos-numeric shrink-0">
              −{{ money(reductions.promotion.amount) }}
            </dd>
          </div>
          <div
            v-if="reductions.loyalty"
            class="flex justify-between gap-3 text-status-available"
          >
            <dt>{{ t("totals.loyalty") }}</dt>
            <dd class="rpos-numeric">
              −{{ money(reductions.loyalty.amount) }}
            </dd>
          </div>
          <div
            v-if="reductions.discount > 0"
            class="flex justify-between gap-3 text-status-available"
          >
            <dt>{{ t("totals.discount") }}</dt>
            <dd class="rpos-numeric">
              −{{ money(reductions.discount) }}
            </dd>
          </div>
          <div class="flex justify-between gap-3 text-muted">
            <dt>{{ t("totals.tax") }}</dt>
            <dd class="rpos-numeric">
              {{ money(preview?.tax_amount ?? summary.tax_amount) }}
            </dd>
          </div>
        </dl>

        <p
          v-if="needsApproval && !done"
          class="mx-[22px] mb-3 rounded-[10px] bg-accent-gold/10 px-3 py-2 text-xs text-accent-gold"
        >
          {{ t("pay.exceedsLimit", { limit: `${preview?.max_discount_percentage ?? 0}%` }) }}
          <span
            v-if="overrideToken"
            class="font-medium text-status-available"
          >{{ t("pay.authorized") }} ✓</span>
        </p>

        <!-- Paid: the figure stays and the button is gone. -->
        <div
          v-if="done"
          class="flex min-h-[4.5rem] items-center justify-between gap-3 border-t border-line px-[22px]"
        >
          <span class="text-xl font-semibold">{{ t("totals.total") }}</span>
          <span class="rpos-numeric text-[1.75rem] font-semibold">{{ money(done.total_amount) }}</span>
        </div>
        <button
          v-else
          type="button"
          data-confirm
          class="flex min-h-[4.5rem] w-full items-center [@media(max-height:640px)]:min-h-14 justify-between gap-3 px-[22px] transition duration-200 ease-rpos disabled:cursor-not-allowed"
          :class="
            canConfirm || busy
              ? 'bg-primary text-primary-contrast hover:brightness-110'
              : 'border-t border-line bg-surface text-muted'
          "
          :disabled="!canConfirm"
          @click="confirm"
        >
          <span class="text-xl font-semibold">{{ busy ? t("pay.confirming") : t("pay.confirm") }}</span>
          <span
            class="rpos-numeric text-[1.75rem] font-semibold"
            :class="canConfirm || busy ? '' : 'text-content'"
          >{{ money(due) }}</span>
        </button>
      </div>
    </Teleport>

    <DiscountDialog
      :open="discounting"
      :kind="discountType"
      :value="discountValue"
      @discount="setDiscount"
      @close="discounting = false"
    />

    <TenderSheet
      :method="tendering?.payment_method ?? null"
      :due="tenderCeiling"
      :is-cash="Boolean(tendering?.is_cash)"
      @pick="takeTender"
      @close="
        tendering = null;
        heldCard = null;
      "
    />

    <!-- `D-256` — which card, and what is on it, before any amount is taken. -->
    <GiftCardPayDialog
      :open="Boolean(askingForCard)"
      @found="cardChosen"
      @close="askingForCard = null"
    />

    <CouponDialog
      :open="enteringCoupon"
      :order-name="orders.order?.order_name ?? null"
      :applied="summary?.coupon ?? null"
      @changed="void refresh()"
      @close="enteringCoupon = false"
    />

    <!-- Screen 9 — manager authorisation -->
    <ManagerPinDialog
      :open="askingPin"
      :explain="t('pay.discountExceeds', { value: `${preview?.discount_percentage ?? 0}%` })"
      :verify="approveDiscount"
      @approved="onApproved"
      @close="askingPin = false"
    />
  </section>
</template>
