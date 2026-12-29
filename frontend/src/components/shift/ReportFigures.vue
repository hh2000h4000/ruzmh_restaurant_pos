<script setup lang="ts">
/**
 * The money of the X report and of the day's close, in one order (`D-497`):
 * what was sold, the cash in the drawer, the payment methods, the VAT, then
 * what was taken off. Each figure is written once.
 */
import type { ShiftReport } from "@/api/shift";
import DrawerCash from "@/components/shift/DrawerCash.vue";
import SalesLines from "@/components/shift/SalesLines.vue";
import { formatNumber, methodName, t } from "@/i18n";

defineProps<{ report: ShiftReport; day?: boolean }>();

function money(value: number): string {
  return formatNumber(value, 2);
}
</script>

<template>
  <dl class="mb-4 grid grid-cols-2 gap-x-4 gap-y-1 rounded-rpos bg-background p-3 text-sm">
    <SalesLines :report="report" />
  </dl>

  <DrawerCash
    :report="report"
    :day="day"
    class="mb-4 rounded-rpos bg-background p-3"
  />

  <!-- Net of refunds and without the float, which is why it is not the figure
       above — and why it says so. -->
  <div
    v-if="report.by_method.length"
    data-methods
    class="mb-4 rounded-rpos bg-background p-3 text-sm"
  >
    <p class="mb-2 text-xs font-semibold text-muted">
      {{ t("shift.byMethod") }}
    </p>
    <div
      v-for="row in report.by_method"
      :key="row.method"
      class="flex items-start justify-between gap-3"
      :class="row.kind === 'till' ? '' : 'text-muted'"
    >
      <span class="min-w-0">
        <span class="block truncate">{{ methodName(row.method) }}</span>
        <span class="block text-xs text-muted">
          {{ t("shift.methodBills", { count: formatNumber(row.bills) }) }}
          <template v-if="row.kind !== 'till'"> · {{ t("shift.creditNote") }}</template>
        </span>
      </span>
      <span class="flex shrink-0 flex-col items-end">
        <span class="rpos-numeric">{{ money(row.sales) }}</span>
        <span
          v-if="row.refunded"
          class="rpos-numeric text-xs text-muted"
        >{{ money(row.taken) }} − {{ money(row.refunded) }}</span>
      </span>
    </div>
    <div class="mt-1 flex items-center justify-between gap-3 border-t border-line pt-1 font-semibold">
      <span>{{ t("shift.methodsTotal") }}</span>
      <span class="rpos-numeric">{{ money(report.methods_total) }}</span>
    </div>
  </div>

  <dl
    v-for="row in report.taxes ?? []"
    :key="row.rate"
    data-tax
    class="mb-4 grid grid-cols-2 gap-x-4 gap-y-1 rounded-rpos bg-background p-3 text-sm"
  >
    <dt class="text-muted">
      {{ t("shift.beforeTax") }}
    </dt>
    <dd class="rpos-numeric justify-self-end">
      {{ money(row.net) }}
    </dd>
    <dt class="text-muted">
      {{ t("shift.taxAt", { rate: formatNumber(row.rate) }) }}
    </dt>
    <dd class="rpos-numeric justify-self-end">
      {{ money(row.tax) }}
    </dd>
    <template v-if="row.rounding">
      <dt class="text-muted">
        {{ t("shift.rounding") }}
      </dt>
      <dd class="rpos-numeric justify-self-end">
        {{ money(row.rounding) }}
      </dd>
    </template>
    <dt class="font-semibold">
      {{ t("shift.withTax") }}
    </dt>
    <dd class="rpos-numeric justify-self-end font-semibold">
      {{ money(row.gross) }}
    </dd>
  </dl>

  <dl class="mb-4 grid grid-cols-2 gap-x-4 gap-y-1 rounded-rpos bg-background p-3 text-sm">
    <dt class="text-muted">
      {{ t("shift.discounts") }}
    </dt>
    <dd class="rpos-numeric justify-self-end">
      {{ money(report.discounts) }}
    </dd>
    <dt class="text-muted">
      {{ t("shift.voids") }}
    </dt>
    <dd class="rpos-numeric justify-self-end">
      {{ formatNumber(report.voids) }} · {{ money(report.void_amount) }}
    </dd>
    <dt class="text-muted">
      {{ t("shift.removals") }}
    </dt>
    <dd class="rpos-numeric justify-self-end">
      {{ formatNumber(report.removals) }}
    </dd>
  </dl>
</template>
