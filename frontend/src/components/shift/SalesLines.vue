<script setup lang="ts">
/**
 * What was sold, what came back, and what is left (`D-493`).
 *
 * The same four lines in the X report, the drawer's close and the day's: two
 * bills and one return read as "two bills, one return" in all three, and the
 * net is written rather than left for the reader to subtract.
 */
import type { ShiftReport } from "@/api/shift";
import { formatNumber, t } from "@/i18n";

defineProps<{ report: ShiftReport }>();

function money(value: number): string {
  return formatNumber(value, 2);
}
</script>

<template>
  <dt class="text-muted">
    {{ t("shift.ordersClosed") }}
  </dt>
  <dd class="rpos-numeric justify-self-end font-semibold">
    {{ formatNumber(report.orders.closed) }}
  </dd>
  <dt class="text-muted">
    {{ t("shift.sales") }}
  </dt>
  <dd class="rpos-numeric justify-self-end">
    {{ money(report.sales) }}
  </dd>
  <dt class="text-muted">
    {{ t("shift.returns") }}
  </dt>
  <dd class="rpos-numeric justify-self-end">
    {{ formatNumber(report.returns_count) }} · {{ money(-report.returns) }}
  </dd>
  <dt class="font-semibold">
    {{ t("shift.netSales") }}
  </dt>
  <dd class="rpos-numeric justify-self-end font-semibold">
    {{ money(report.net_sales) }}
  </dd>
</template>
