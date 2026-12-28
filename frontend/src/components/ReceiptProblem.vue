<script setup lang="ts">
import { ref } from "vue";

import { reprintReceipt } from "@/api/printing";
import { t } from "@/i18n";
import { receiptProblem } from "@/printing/direct";

/**
 * The guest's receipt that did not come out, said where the cashier is looking
 * (`D-486`). Printing it again is theirs to decide, never the till's (`D-405`).
 */
const busy = ref(false);
const refused = ref("");

function dismiss(): void {
  receiptProblem.value = null;
  refused.value = "";
}

async function printAgain(): Promise<void> {
  const problem = receiptProblem.value;
  if (!problem || busy.value) return;
  busy.value = true;
  refused.value = "";
  try {
    await reprintReceipt(problem.invoice);
    // The new paper speaks for itself: a second failure raises this again.
    if (receiptProblem.value === problem) receiptProblem.value = null;
  } catch (cause) {
    refused.value = cause instanceof Error ? cause.message : String(cause);
  } finally {
    busy.value = false;
  }
}
</script>

<template>
  <div
    v-if="receiptProblem"
    role="alert"
    class="flex flex-wrap items-center justify-center gap-x-3 gap-y-1 bg-status-reserved px-4 py-2 text-sm font-medium text-white"
  >
    <span aria-hidden="true">●</span>
    <span>{{
      t(receiptProblem.unsure ? "print.receiptUnsure" : "print.receiptFailed", {
        number: receiptProblem.invoice,
        printer: receiptProblem.printer.title,
      })
    }}</span>
    <span
      v-if="refused"
      class="font-normal"
    >{{ refused }}</span>
    <button
      type="button"
      class="rounded-rpos bg-white/20 px-3 py-1 underline disabled:opacity-60"
      :disabled="busy"
      @click="printAgain"
    >
      {{ t("print.receiptAgain") }}
    </button>
    <button
      type="button"
      class="rounded-rpos px-3 py-1 underline"
      @click="dismiss"
    >
      {{ t("action.dismiss") }}
    </button>
  </div>
</template>
