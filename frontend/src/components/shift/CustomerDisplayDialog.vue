<script setup lang="ts">
import { computed, onUnmounted, ref, watch } from "vue";

import { displayStatus, issueDisplayCode, unpairDisplay } from "@/api/customerDisplay";
import { nativeApp } from "@/app";
import BaseDialog from "@/components/BaseDialog.vue";
import { t } from "@/i18n";
import { useSessionStore } from "@/stores/session";

/**
 * Where the guest's screen is: on a cable from this machine, or a device of its
 * own (`FR-13.3`, `D-491`).
 */
const props = defineProps<{ open: boolean }>();
const emit = defineEmits<{ close: []; here: [] }>();

const session = useSessionStore();
const address = `${window.location.host}/restaurant-pos`;

/** Asked only while a code is on the screen, waiting to be typed on the other device. */
const LOOK_EVERY_MS = 3000;

const paired = computed(() => Boolean(session.data?.customer_display.paired));
const name = ref<string | null>(null);
const code = ref("");
const minutes = ref(0);
const error = ref("");
const busy = ref(false);
let looking: number | undefined;

function stopLooking(): void {
  window.clearInterval(looking);
  code.value = "";
}

function mark(is: boolean): void {
  if (session.data) session.data.customer_display.paired = is;
}

async function attempt(action: () => Promise<void>): Promise<void> {
  busy.value = true;
  error.value = "";
  try {
    await action();
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : String(cause);
  } finally {
    busy.value = false;
  }
}

async function look(): Promise<void> {
  const status = await displayStatus();
  name.value = status.name;
  mark(status.paired);
  if (status.paired) stopLooking();
}

const issue = () =>
  attempt(async () => {
    const issued = await issueDisplayCode();
    code.value = issued.code;
    minutes.value = issued.minutes;
    window.clearInterval(looking);
    looking = window.setInterval(() => void look().catch(() => {}), LOOK_EVERY_MS);
  });

const unpair = () =>
  attempt(async () => {
    await unpairDisplay();
    mark(false);
  });

watch(
  () => props.open,
  (open) => {
    stopLooking();
    error.value = "";
    if (open) void attempt(look);
  },
  { immediate: true },
);
onUnmounted(stopLooking);
</script>

<template>
  <BaseDialog
    :open="open"
    :title="t('display.open')"
    @close="emit('close')"
  >
    <p
      v-if="error"
      role="alert"
      class="mb-4 rounded-rpos bg-danger/10 p-3 text-sm text-danger"
    >
      {{ error }}
    </p>

    <section
      v-if="!nativeApp()"
      class="mb-4 border-b border-line pb-4"
    >
      <h3 class="font-semibold">
        {{ t("display.here") }}
      </h3>
      <p class="mb-3 mt-1 text-sm text-subtle">
        {{ t("display.hereHow") }}
      </p>
      <button
        type="button"
        data-display-here
        class="min-h-tap w-full rounded-rpos border border-line-strong font-medium"
        @click="emit('here')"
      >
        {{ t("display.hereOpen") }}
      </button>
    </section>

    <section>
      <h3 class="font-semibold">
        {{ t("display.other") }}
      </h3>

      <template v-if="paired">
        <p
          data-display-paired
          class="mb-3 mt-1 text-sm text-subtle"
        >
          {{ t("display.pairedWith", { name: name ?? "" }) }}
        </p>
        <button
          type="button"
          class="min-h-tap w-full rounded-rpos border border-line-strong font-medium text-danger disabled:opacity-60"
          :disabled="busy"
          @click="unpair"
        >
          {{ t("display.unpair") }}
        </button>
      </template>

      <template v-else-if="code">
        <p class="mt-1 text-sm text-subtle">
          {{ t("display.codeHow", { minutes }) }}
        </p>
        <p class="mt-3 text-center text-sm">
          <bdi>{{ address }}</bdi>
        </p>
        <p
          data-display-code
          class="rpos-numeric mt-2 rounded-rpos bg-background py-4 text-center text-[34px] font-semibold tracking-widest"
        >
          {{ code }}
        </p>
      </template>

      <template v-else>
        <p class="mb-3 mt-1 text-sm text-subtle">
          {{ t("display.otherHow") }}
        </p>
        <button
          type="button"
          data-display-issue
          class="min-h-tap w-full rounded-rpos bg-primary font-medium text-primary-contrast disabled:opacity-60"
          :disabled="busy"
          @click="issue"
        >
          {{ t("display.issue") }}
        </button>
      </template>
    </section>
  </BaseDialog>
</template>
