<script setup lang="ts">
/**
 * What the cashier may take off this bill: an offer the shop configured
 * (`D-165`), a round percentage, or a figure of their own (`FR-10.4`).
 *
 * A popup, because most bills have no discount and the payment screen gave a
 * third of itself to these buttons on every one (`D-456`). The figure is keyed
 * on the pad: the field it replaces waited for a keyboard a kiosk never raises.
 *
 * A round percentage and an offer land on the tap; a typed figure on Done.
 */
import { ref, watch } from "vue";

import type { PromotionOffer } from "@/api/payment";
import BaseDialog from "@/components/BaseDialog.vue";
import AmountKeypad from "@/components/shift/AmountKeypad.vue";
import { money, pick, t } from "@/i18n";

export type DiscountKind = "percentage" | "amount";

const QUICK_DISCOUNTS = [10, 25, 50];

const props = defineProps<{
  open: boolean;
  kind: DiscountKind | null;
  value: number;
  offers: PromotionOffer[];
  mayChoose: boolean;
  chosen: string | null;
}>();

const emit = defineEmits<{
  discount: [kind: DiscountKind | null, value: number];
  offer: [name: string];
  close: [];
}>();

const draft = ref("");
const draftKind = ref<DiscountKind>("amount");

watch(
  () => props.open,
  (open) => {
    if (!open) return;
    draft.value = props.value ? String(props.value) : "";
    draftKind.value = props.kind ?? "amount";
  },
  { immediate: true },
);

function take(kind: DiscountKind, value: number): void {
  emit("discount", value ? kind : null, value);
  emit("close");
}

function takeOffer(name: string): void {
  emit("offer", name);
  emit("close");
}
</script>

<template>
  <BaseDialog
    :open="open"
    :title="t('pay.discount')"
    pad
    wide
    @close="emit('close')"
  >
    <div class="grid gap-5 pt-2 sm:grid-cols-[minmax(0,1fr)_minmax(0,1.25fr)]">
      <div class="flex flex-col gap-3">
        <template v-if="offers.length">
          <p class="text-sm text-muted">
            {{ t("pay.promotions") }}
          </p>
          <button
            v-for="offer in offers"
            :key="offer.name"
            type="button"
            :disabled="!mayChoose"
            class="flex min-h-14 items-center justify-between gap-3 rounded px-4 text-start disabled:cursor-not-allowed disabled:opacity-50"
            :class="chosen === offer.name ? 'bg-primary text-primary-contrast' : 'bg-surface'"
            :aria-pressed="chosen === offer.name"
            @click="takeOffer(offer.name)"
          >
            <span class="min-w-0 truncate">{{ pick(offer.title_ar, offer.title) }}</span>
            <span class="rpos-numeric shrink-0">−{{ money(offer.benefit) }}</span>
          </button>
          <p
            v-if="!mayChoose"
            class="text-xs text-muted"
          >
            {{ t("pay.promotionNeedsRight") }}
          </p>
        </template>

        <div class="grid grid-cols-3 gap-3 sm:grid-cols-1">
          <button
            v-for="percentage in QUICK_DISCOUNTS"
            :key="percentage"
            type="button"
            class="rpos-numeric min-h-14 rounded text-xl font-medium"
            :class="kind === 'percentage' && value === percentage ? 'bg-primary text-primary-contrast' : 'bg-surface'"
            @click="take('percentage', percentage)"
          >
            {{ percentage }}%
          </button>
        </div>
        <button
          v-if="value"
          type="button"
          class="min-h-14 rounded bg-surface font-medium text-danger"
          @click="take('percentage', 0)"
        >
          {{ t("pay.discountRemove") }}
        </button>
      </div>

      <!-- The pad's figure runs edge to edge in a dialog that is all pad; here it has a neighbour. -->
      <div class="flex flex-col gap-4 [&_.rpos-pad-display]:!mx-0 [&_.rpos-pad-display]:!rounded">
        <div class="flex overflow-hidden rounded bg-surface">
          <button
            v-for="each in (['percentage', 'amount'] as const)"
            :key="each"
            type="button"
            class="min-h-12 flex-1"
            :class="draftKind === each ? 'bg-primary text-primary-contrast' : 'text-subtle'"
            :aria-pressed="draftKind === each"
            @click="draftKind = each"
          >
            {{ each === "percentage" ? "%" : t("currency.sar") }}
          </button>
        </div>
        <AmountKeypad
          :value="draft"
          @update="draft = $event"
        />
        <button
          type="button"
          class="rpos-pad-done"
          @click="take(draftKind, Number(draft) || 0)"
        >
          {{ t("action.done") }}
        </button>
      </div>
    </div>
  </BaseDialog>
</template>
