<script setup lang="ts">
/**
 * A discount the ready percentages do not cover: another rate, or an amount
 * (`FR-10.4`, `D-457`). Keyed on the pad: the field it replaced waited for a
 * keyboard a kiosk never raises (`D-456`).
 */
import { ref, watch } from "vue";

import BaseDialog from "@/components/BaseDialog.vue";
import AmountKeypad from "@/components/shift/AmountKeypad.vue";
import { t } from "@/i18n";

export type DiscountKind = "percentage" | "amount";

const props = defineProps<{
  open: boolean;
  kind: DiscountKind | null;
  value: number;
}>();

const emit = defineEmits<{
  discount: [kind: DiscountKind | null, value: number];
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
</script>

<template>
  <BaseDialog
    :open="open"
    :title="t('pay.discount')"
    pad
    @close="emit('close')"
  >
    <div class="flex flex-col gap-4 pt-2">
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
      <button
        v-if="value"
        type="button"
        class="min-h-14 rounded bg-surface font-medium text-danger"
        @click="take('percentage', 0)"
      >
        {{ t("pay.discountRemove") }}
      </button>
    </div>
  </BaseDialog>
</template>
