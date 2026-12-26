<script setup lang="ts">
import { computed } from "vue";

import type { PromotionOnBill } from "@/api/order";
import { formatNumber, pick, t } from "@/i18n";

/**
 * A coupon that was accepted and gives nothing yet, and what it is waiting for
 * (`D-435`, `D-475`): a minimum, or the free item. A row of the bill's `<dl>`,
 * on the order screen and on the payment alike.
 */
const props = defineProps<{ coupon: PromotionOnBill["coupon"] }>();

const text = computed(() => {
  const waiting = props.coupon?.waiting;
  if (!props.coupon || !waiting) return "";
  const code = props.coupon.code;
  const offer = pick(waiting.title_ar, waiting.title);
  if (waiting.minimum) return t("panel.couponMinimum", { code, offer, amount: formatNumber(waiting.minimum, 2) });
  const item = pick(waiting.free_item_ar, waiting.free_item);
  return item ? t("panel.couponFreeItem", { code, item }) : t("panel.couponNotYet", { code, offer });
});
</script>

<template>
  <div
    v-if="text"
    data-coupon-waiting
    class="text-muted"
  >
    <dt>{{ text }}</dt>
  </div>
</template>
