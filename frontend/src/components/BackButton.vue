<script setup lang="ts">
import AppIcon from "@/components/AppIcon.vue";
import { t } from "@/i18n";

/**
 * The way back on the order screen, from a group and from the payment
 * (`D-464`): a finger's size, filled in the theme's colour, the same in both.
 * A phone keeps the arrow. The caller listens for `click`.
 */
</script>

<template>
  <button
    type="button"
    data-back
    class="flex h-14 min-w-14 shrink-0 items-center justify-center gap-3 rounded-lg bg-primary text-lg font-semibold text-primary-contrast transition duration-100 ease-rpos active:scale-[0.97] sm:px-8"
  >
    <AppIcon
      name="back"
      class="rpos-flip"
      :size="28"
    />
    <span class="max-sm:sr-only">{{ t("action.back") }}</span>
  </button>
</template>
