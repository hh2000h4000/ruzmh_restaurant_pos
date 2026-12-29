<script setup lang="ts">
/**
 * How much cash should be in the drawer, and how that was reached (`D-497`).
 *
 * **By itself, and the only place the figure is written.** The X report said it
 * among the sales, again under its working, and gave a third cash figure by
 * payment method; the user closed 202.45 short because nothing said the opening
 * float is counted with the rest. The same block in the X report, after the
 * count, and in the day's close — where a day has no float, so it is what the
 * day put in (`D-334`).
 */
import { computed } from "vue";

import type { ShiftReport } from "@/api/shift";
import { formatNumber, t, type MessageKey } from "@/i18n";

const props = defineProps<{ report: ShiftReport; day?: boolean }>();

/** Only the lines that moved: a float of zero on a drawer that keeps none is noise. */
const lines = computed(() => {
  const drawer = props.report.drawer;
  if (!drawer) return [];

  const all: { key: MessageKey; amount: number; sign: string }[] = [
    { key: "shift.drawerOpening", amount: drawer.opening, sign: "" },
    { key: "shift.drawerTaken", amount: drawer.taken, sign: "+" },
    { key: "shift.drawerRefunded", amount: drawer.refunded, sign: "−" },
    { key: "shift.drawerIn", amount: drawer.moved_in, sign: "+" },
    { key: "shift.drawerOut", amount: drawer.moved_out, sign: "−" },
    { key: "shift.drawerCards", amount: drawer.cards_sold, sign: "+" },
  ];
  return all.filter((line) => line.amount);
});
</script>

<template>
  <div>
    <p class="mb-2 text-xs font-semibold text-muted">
      {{ t(day ? "shift.dayCashTitle" : "shift.drawerTitle") }}
    </p>
    <div
      v-for="line in lines"
      :key="line.key"
      class="flex items-center justify-between gap-3 text-sm"
    >
      <span class="min-w-0 truncate">{{ t(line.key) }}</span>
      <span class="rpos-numeric shrink-0">{{ line.sign }}{{ formatNumber(line.amount, 2) }}</span>
    </div>
    <div class="mt-1 flex items-center justify-between gap-3 border-t border-line pt-1 text-sm font-semibold">
      <span>{{ t(day ? "shift.dayTillNet" : "shift.cashExpected") }}</span>
      <span class="rpos-numeric">{{ formatNumber(report.cash_expected, 2) }}</span>
    </div>
  </div>
</template>
