<script setup lang="ts">
import { computed, ref } from "vue";

import type { OpenOrder } from "@/api/order";
import AppIcon from "@/components/AppIcon.vue";
import { revealWhenOpened, useDismiss } from "@/composables/useDismiss";
import { refundNote } from "@/components/pos/refundNote";
import { dateOnly, formatNumber, pick, t, timeOnly } from "@/i18n";

/**
 * One open order, as a card.
 *
 * The same order as `OpenOrderRow`, carrying **the same fields under the same
 * labels** — amount, items, date, number, cashier — only stacked instead of
 * spread. Two views of one list that disagree about what an order is would
 * make the toggle a trap rather than a preference.
 */
const props = defineProps<{
  order: OpenOrder;
  /** UX only — the server checks `can_reprint_receipt` again (`CLAUDE.md` §5.4). */
  mayReprint?: boolean;
}>();
const emit = defineEmits<{ open: []; floorPlan: []; reprint: [] }>();

/** What this card would put on paper: a refund's credit note, or the sale. */
const receipt = computed<string | null>(
  () => props.order.credit_note ?? props.order.sales_invoice ?? null,
);

/**
 * The document number this card carries (`D-151`).
 *
 * A refund has no `Restaurant Order` of its own — it is a credit note against
 * one — so the card was drawing the **sale's** number, and two refunds of one
 * bill read as the same document. Its own number is the credit note's.
 */
const documentNumber = computed(() =>
  props.order.is_return ? (props.order.credit_note ?? props.order.name) : props.order.name,
);

/**
 * The moment this row is about (`D-146`).
 *
 * An open bill is dated by when it opened — that is what the cashier is
 * waiting on. A closed one, and a refund, are dated by when they happened;
 * showing the opening time under a tab called "today" is how a bill paid at
 * one in the morning reads as yesterday's.
 */
const happenedAt = computed(() => props.order.closed_at ?? props.order.opened_at);

const menuOpen = ref(false);

/**
 * A tap on another card puts this one's menu away.
 *
 * The anchor is the whole card, not the small button: a tap inside the card is
 * the card's own overlay opening the order, and that leaves this list anyway.
 *
 * `@click.stop` came off the menu's buttons for the same reason it did on the
 * row: the anchor already tells inside from outside, and an event stopped is
 * stopped for every listener, not only this one.
 */
const menuAnchor = useDismiss(menuOpen);

/** Colour follows the lifecycle, and the status is always written out. */
const STATUS_TEXT: Record<OpenOrder["status"], string> = {
  draft: "text-order-draft",
  active: "text-order-active",
  in_kitchen: "text-order-in_kitchen",
  pending_payment: "text-order-pending_payment",
  // History, since the orders pane can ask for today's closed bills (D-042).
  closed: "text-order-closed",
  cancelled: "text-order-cancelled",
  // D-075 — sold on this device, not yet on the server. Shares the colour the
  // rest of the app already uses for work waiting to sync.
  queued: "text-status-cleaning",
};

function whereLabel(order: OpenOrder): string {
  // A refund says which bill it reverses, because that is the only thing about
  // it a cashier needs to place it (`D-143`). The table it was eaten at is the
  // sale's business, and by now somebody else is sitting there.
  if (order.is_return) {
    return t("ret.against", { number: formatNumber(order.returns_daily_number ?? 0) });
  }

  if (order.table_number) return t("card.table", { number: order.table_number });
  return pick(order.order_type_title_ar, order.order_type_title);
}

/** The same three entries as the row's, for the same reasons (`D-145`). */
function choose(where: "order" | "floor" | "reprint"): void {
  menuOpen.value = false;
  if (where === "order") emit("open");
  else if (where === "reprint") emit("reprint");
  else emit("floorPlan");
}
</script>

<template>
  <div
    ref="menuAnchor"
    class="relative flex flex-col gap-4 rounded-rpos border border-line bg-surface p-5 shadow-card transition duration-200 ease-rpos hover:-translate-y-0.5 hover:border-primary/40 hover:shadow-lift"
  >
    <button
      type="button"
      class="absolute inset-0 rounded-rpos"
      :aria-label="t('card.openOrder')"
      @click="emit('open')"
    />

    <div class="flex items-start justify-between gap-2">
      <div class="min-w-0">
        <p class="truncate text-[17px] font-medium text-content">
          {{ whereLabel(order) }}
        </p>
        <p class="mt-0.5 truncate text-label text-muted">
          {{ t("card.type") }}
        </p>
      </div>

      <div class="flex shrink-0 items-start gap-1">
        <!-- A draft says so, like every other status.

         It used to be left blank, on the reasoning that every bill on this
         screen is a draft until it moves. That held while the screen showed one
         kind of bill. It does not on a mixed list: one row reads "active" and
         the row under it reads nothing, and a blank in a column every other row
         fills is read as missing data rather than as a state. The user asked
         what the difference between the two tabs was, and the answer was on the
         screen the whole time — invisible. -->
        <div class="text-end">
          <p
            class="text-xs"
            :class="STATUS_TEXT[order.status]"
          >
            {{ t(`status.${order.status}`) }}
          </p>
          <p class="mt-0.5 text-label text-muted">
            {{ t("card.status") }}
          </p>
        </div>

        <button
          type="button"
          class="relative z-10 grid h-11 w-11 shrink-0 place-items-center rounded-full text-muted transition duration-200 ease-rpos hover:bg-background"
          :aria-label="t('card.options')"
          :aria-expanded="menuOpen"
          @click="menuOpen = !menuOpen"
        >
          <AppIcon
            name="more"
            :size="22"
          />
        </button>
      </div>
    </div>

    <div class="grid grid-cols-2 gap-4">
      <div>
        <p
          class="rpos-numeric text-[25px] font-medium leading-none tracking-[-0.8px]"
          :class="order.is_return ? 'text-danger' : 'text-primary'"
        >
          {{ formatNumber(order.total_amount, 2) }}
        </p>
        <!-- FR-9, D-070 — the same signal as the row: a refunded bill reads
             differently from a kept one, where the money is read. -->
        <!-- Values, not captions — the same rule as the row (`D-159`). -->
        <p
          v-if="order.is_return"
          class="mt-1 text-xs text-danger"
        >
          {{ t("ret.rowLabel") }}
        </p>
        <p
          v-else-if="order.returned_amount"
          class="mt-1 text-xs text-danger"
        >
          {{ refundNote(order) }}
        </p>
        <p
          v-else
          class="mt-1 text-label text-muted"
        >
          {{ t("card.amount") }}
        </p>
      </div>

      <!-- **The daily number is back, where it identifies** (`D-164`, `D-159`).
           Withheld on a carried row, where a number that restarts each morning
           would name two different bills. -->
      <div v-if="!order.is_carried && order.daily_number">
        <span
          class="rpos-numeric grid h-[38px] w-[38px] place-items-center rounded-xl bg-primary/10 text-[15px] font-medium text-primary"
        >{{ formatNumber(order.daily_number) }}</span>
        <p class="mt-1 text-label text-muted">
          {{ t("card.dailyNumber") }}
        </p>
      </div>

      <div>
        <span
          class="rpos-numeric grid h-[38px] w-[38px] place-items-center rounded-xl bg-background text-[15px] text-content"
        >{{ formatNumber(order.item_count) }}</span>
        <p class="mt-1 text-label text-muted">
          {{ t("card.itemCount") }}
        </p>
      </div>

      <div>
        <p class="rpos-numeric text-[15px] text-content">
          {{ dateOnly(happenedAt) }}
        </p>
        <p class="rpos-numeric mt-0.5 text-meta text-muted">
          {{ timeOnly(happenedAt) }}
        </p>
      </div>

      <div class="min-w-0">
        <p class="rpos-numeric truncate text-[15px] tracking-[0.2px] text-content">
          {{ documentNumber }}
        </p>
        <p class="mt-0.5 truncate text-label text-muted">
          {{ t(order.is_return ? "card.creditNote" : "card.number") }}
        </p>
      </div>
    </div>

    <div class="flex items-center gap-3 border-t border-line pt-4">
      <span
        class="grid h-[42px] w-[42px] shrink-0 place-items-center rounded-full bg-primary/10 text-primary"
        aria-hidden="true"
      >
        <AppIcon name="user" />
      </span>
      <div class="min-w-0">
        <p class="truncate text-xs font-medium text-content">
          {{ order.cashier_name }}
        </p>
        <p class="mt-0.5 truncate text-label text-muted">
          {{ t("card.cashier") }}
        </p>
      </div>
    </div>

    <div
      v-if="menuOpen"
      :ref="revealWhenOpened"
      class="absolute top-16 end-4 z-20 w-56 overflow-hidden rounded-rpos border border-line bg-surface shadow-lift"
    >
      <button
        type="button"
        class="block min-h-tap w-full px-4 py-3 text-start text-xs transition-colors duration-100 ease-rpos hover:bg-background"
        @click="choose('order')"
      >
        {{ t("card.openOrder") }}
      </button>
      <button
        v-if="props.order.table_number"
        type="button"
        class="block min-h-tap w-full px-4 py-3 text-start text-xs transition-colors duration-100 ease-rpos hover:bg-background"
        @click="choose('floor')"
      >
        {{ t("card.goToTable") }}
      </button>
      <!-- FR-7.5 — the receipt the customer holds, again. -->
      <button
        v-if="receipt && mayReprint"
        type="button"
        class="block min-h-tap w-full px-4 py-3 text-start text-xs transition-colors duration-100 ease-rpos hover:bg-background"
        @click="choose('reprint')"
      >
        {{ t("print.receiptAgain") }}
      </button>
    </div>
  </div>
</template>
