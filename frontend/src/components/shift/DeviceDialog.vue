<script setup lang="ts">
import { ref, watch } from "vue";

import { testPrint, tillPrinters, type TillPrinter } from "@/api/printing";
import { nativeApp } from "@/app";
import BaseDialog from "@/components/BaseDialog.vue";
import { t } from "@/i18n";
import { lastPaper } from "@/printing/direct";
import { useSessionStore } from "@/stores/session";

/**
 * The app on this tablet: what it is paired to, and whether each printer
 * answers (`D-486`). Printers are read here and kept in the office — a second
 * list on the tablet would be one more to disagree with.
 */
const props = defineProps<{ open: boolean }>();
const emit = defineEmits<{ close: [] }>();

const session = useSessionStore();
const site = window.location.host;

const printers = ref<TillPrinter[] | null>(null);
const error = ref("");
/** What the last test on each printer came to, in words. */
const said = ref<Record<string, string>>({});
const leaving = ref(false);

async function read(): Promise<void> {
  printers.value = null;
  error.value = "";
  said.value = {};
  leaving.value = false;
  try {
    printers.value = await tillPrinters(session.profile?.name ?? "");
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : String(cause);
  }
}

async function test(printer: string): Promise<void> {
  said.value[printer] = t("device.testing");
  delete lastPaper[printer];
  try {
    const { to_till } = await testPrint(printer);
    if (!to_till) said.value[printer] = t("device.sent");
  } catch (cause) {
    said.value[printer] = cause instanceof Error ? cause.message : String(cause);
  }
}

watch(lastPaper, (papers) => {
  for (const [printer, status] of Object.entries(papers)) {
    if (!(printer in said.value)) continue;
    said.value[printer] = t(
      status === "printed" ? "device.printed" : status === "failed" ? "device.failed" : "device.unsure",
    );
  }
});

watch(
  () => props.open,
  (open) => {
    if (open) void read();
  },
  { immediate: true },
);
</script>

<template>
  <BaseDialog
    :open="open"
    :title="t('device.title')"
    @close="emit('close')"
  >
    <dl class="mb-4 grid grid-cols-[auto_minmax(0,1fr)] gap-x-4 gap-y-1 text-sm">
      <dt class="text-muted">
        {{ t("device.site") }}
      </dt>
      <dd class="truncate">
        <bdi>{{ site }}</bdi>
      </dd>
      <dt class="text-muted">
        {{ t("device.terminal") }}
      </dt>
      <dd class="truncate">
        {{ session.profile?.name }}
      </dd>
      <dt class="text-muted">
        {{ t("device.version") }}
      </dt>
      <dd><bdi>{{ nativeApp()?.version() }}</bdi></dd>
    </dl>

    <h3 class="mb-2 text-sm font-semibold">
      {{ t("device.printers") }}
    </h3>
    <p
      v-if="error"
      class="mb-4 text-sm text-danger"
    >
      {{ error }}
    </p>
    <p
      v-else-if="!printers"
      class="mb-4 text-sm text-muted"
    >
      {{ t("common.loading") }}
    </p>
    <p
      v-else-if="!printers.length"
      class="mb-4 text-sm text-muted"
    >
      {{ t("device.noPrinters") }}
    </p>
    <ul
      v-else
      class="mb-4 divide-y divide-line rounded-rpos border border-line"
    >
      <li
        v-for="printer in printers"
        :key="printer.name"
        class="flex items-center gap-3 px-3 py-2"
      >
        <div class="min-w-0 flex-1 text-sm">
          <p class="truncate font-medium">
            {{ printer.title }}
          </p>
          <p
            v-if="printer.ip_address"
            class="text-xs text-muted"
          >
            <bdi>{{ printer.ip_address }}:{{ printer.port }}</bdi>
          </p>
          <p
            v-if="said[printer.name]"
            role="status"
            class="text-xs font-medium"
          >
            {{ said[printer.name] }}
          </p>
        </div>
        <button
          type="button"
          class="min-h-tap shrink-0 rounded-rpos border border-line px-3 text-sm"
          @click="test(printer.name)"
        >
          {{ t("device.test") }}
        </button>
      </li>
    </ul>

    <template v-if="leaving">
      <p class="mb-3 text-sm">
        {{ t("device.resetBody") }}
      </p>
      <div class="flex gap-2">
        <button
          type="button"
          class="min-h-tap flex-1 rounded-rpos border border-line"
          @click="leaving = false"
        >
          {{ t("action.cancel") }}
        </button>
        <button
          type="button"
          class="min-h-tap flex-1 rounded-rpos bg-danger font-medium text-white"
          @click="nativeApp()?.reset()"
        >
          {{ t("device.reset") }}
        </button>
      </div>
    </template>
    <button
      v-else
      type="button"
      class="min-h-tap w-full rounded-rpos border border-line text-danger"
      @click="leaving = true"
    >
      {{ t("device.reset") }}
    </button>
  </BaseDialog>
</template>
