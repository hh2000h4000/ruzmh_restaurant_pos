<script setup lang="ts">
import { onUnmounted, ref, watch } from "vue";

import AppIcon from "@/components/AppIcon.vue";
import BaseDialog from "@/components/BaseDialog.vue";
import DigitPad from "@/components/DigitPad.vue";
import type { GuestPhone, Joining } from "@/composables/useCustomerDisplay";
import { t } from "@/i18n";

/**
 * The guest puts their own number on the bill (`D-491`).
 *
 * **It answers the same to everybody.** The screen faces the room: a name, or
 * even "we know you", would tell whoever stands there that this number is a
 * customer here. The cashier sees who it is; the guest sees that it was taken.
 */
const props = defineProps<{
  joining: Joining;
  bill: string;
  leave: (left: GuestPhone) => Promise<void>;
}>();

const LENGTH = 10;
/** Past this the till is not going to answer, and a person is standing there. */
const ANSWER_MS = 8000;

const typing = ref(false);
const digits = ref("");
/** Sent, and the till has not said yet. */
const waiting = ref(false);
const failed = ref(false);
let giveUp: number | undefined;

function settle(as: { failed: boolean }): void {
  window.clearTimeout(giveUp);
  waiting.value = false;
  failed.value = as.failed;
}

// The next guest finds nothing of the last one's: not half a number, not a failure.
watch(
  () => props.bill,
  () => {
    typing.value = false;
    digits.value = "";
    settle({ failed: false });
  },
);

watch(
  () => props.joining,
  (joining) => {
    if (joining === "linked") {
      typing.value = false;
      settle({ failed: false });
    } else if (joining === "failed") settle({ failed: true });
  },
);

onUnmounted(() => window.clearTimeout(giveUp));

const whole = () => /^05\d{8}$/.test(digits.value);

async function send(): Promise<void> {
  if (!whole()) return;
  const phone = digits.value;
  typing.value = false;
  digits.value = "";
  failed.value = false;
  waiting.value = true;
  giveUp = window.setTimeout(() => settle({ failed: true }), ANSWER_MS);
  try {
    await props.leave({ phone, bill: props.bill });
  } catch {
    settle({ failed: true });
  }
}
</script>

<template>
  <p
    v-if="joining === 'linked'"
    data-display-joined
    role="status"
    class="flex items-center gap-4 rounded-rpos-lg bg-background p-5 text-[20px] font-medium max-md:bg-surface"
  >
    <span class="grid h-12 w-12 shrink-0 place-items-center rounded-full bg-primary text-primary-contrast">
      <AppIcon
        name="check"
        :size="26"
      />
    </span>
    {{ t("display.joined") }}
  </p>

  <button
    v-else-if="joining !== 'off'"
    type="button"
    data-display-join
    class="flex w-full items-center gap-4 rounded-rpos-lg bg-primary p-5 text-start text-primary-contrast shadow-primary transition duration-200 ease-rpos active:scale-[0.99] disabled:opacity-70"
    :disabled="waiting"
    @click="typing = true"
  >
    <span class="min-w-0 flex-1">
      <span class="block text-[22px] font-semibold">{{ t("display.join") }}</span>
      <span class="mt-1 block text-base opacity-90">
        {{ waiting ? t("display.joining") : failed ? t("display.joinFailed") : t("display.joinWhy") }}
      </span>
    </span>
    <AppIcon
      name="next"
      class="rpos-flip shrink-0"
      :size="28"
    />
  </button>

  <BaseDialog
    :open="typing"
    :title="t('display.joinTitle')"
    pad
    @close="typing = false"
  >
    <div class="flex flex-col gap-4">
      <p
        class="rpos-pad-display rpos-numeric min-h-[3.75rem] text-[28px]"
        :class="digits ? 'text-content' : 'text-muted'"
      >
        {{ digits || "05" }}
      </p>
      <DigitPad
        :value="digits"
        :max-length="LENGTH"
        @update="digits = $event"
      />
      <button
        type="button"
        class="rpos-pad-done"
        :disabled="!whole()"
        @click="send"
      >
        {{ t("display.joinDone") }}
      </button>
    </div>
  </BaseDialog>
</template>
