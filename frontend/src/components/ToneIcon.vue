<script setup lang="ts">
/**
 * A coloured tile with a white, two-tone icon (`D-458`).
 *
 * `AppIcon` is the chrome's: one stroke, one colour, the label's own. These
 * are for a screen of like-looking buttons, where the colour is found before
 * the word is read. The colour belongs to the thing — cash is green wherever
 * it is drawn — so it is chosen here and not by the caller.
 *
 * `soft` is the shape's body and `solid` its detail.
 */
const GIFT = {
  soft: "M5.8 11h12.4A1.8 1.8 0 0120 12.8v6.4a1.8 1.8 0 01-1.8 1.8H5.8A1.8 1.8 0 014 19.2v-6.4A1.8 1.8 0 015.8 11z",
  solid:
    "M4.2 7.5h15.6a1.2 1.2 0 011.2 1.2v1.6a1.2 1.2 0 01-1.2 1.2h-6.6V21h-2.4v-9.5H4.2A1.2 1.2 0 013 10.3V8.7a1.2 1.2 0 011.2-1.2zM12 7.5C8 7.5 6.5 3 9 3c2 0 3 4.5 3 4.5S13 3 15 3c2.5 0 1 4.5-3 4.5z",
};

const ICONS = {
  wallet: {
    tone: "bg-tone-green",
    soft: "M5 5h12.5A1.5 1.5 0 0119 6.5V8h.5A2.5 2.5 0 0122 10.5v7a2.5 2.5 0 01-2.5 2.5h-15A2.5 2.5 0 012 17.5V8a3 3 0 013-3z",
    solid: "M15.5 11.5H22v5h-6.5a2.5 2.5 0 010-5zM5 6.7h12.3V8H5a.65.65 0 010-1.3z",
  },
  cash: {
    tone: "bg-tone-green",
    soft: "M4.5 6h15A2.5 2.5 0 0122 8.5v7a2.5 2.5 0 01-2.5 2.5h-15A2.5 2.5 0 012 15.5v-7A2.5 2.5 0 014.5 6z",
    solid:
      "M12 15.2a3.2 3.2 0 100-6.4 3.2 3.2 0 000 6.4zM5.7 13.1a1.1 1.1 0 100-2.2 1.1 1.1 0 000 2.2zM18.3 13.1a1.1 1.1 0 100-2.2 1.1 1.1 0 000 2.2z",
  },
  card: {
    tone: "bg-tone-blue",
    soft: "M4.8 5h14.4A2.8 2.8 0 0122 7.8v8.4a2.8 2.8 0 01-2.8 2.8H4.8A2.8 2.8 0 012 16.2V7.8A2.8 2.8 0 014.8 5z",
    solid: "M2 8.3h20v3.2H2zM6 14h3a1 1 0 010 2H6a1 1 0 010-2z",
  },
  account: {
    tone: "bg-tone-amber",
    soft: "M4.6 8h14.8l-1 11.2a2 2 0 01-2 1.8H7.6a2 2 0 01-2-1.8z",
    solid: "M8.3 10V7.3a3.7 3.7 0 017.4 0V10h-1.9V7.3a1.8 1.8 0 00-3.6 0V10z",
  },
  gift: { tone: "bg-tone-pink", ...GIFT },
  reward: { tone: "bg-tone-brown", ...GIFT },
  coupon: {
    tone: "bg-tone-purple",
    soft: "M3 4.5A1.5 1.5 0 014.5 3H12l9 9-8.5 8.5L3 11.5z",
    solid: "M7.7 9.6a1.9 1.9 0 100-3.8 1.9 1.9 0 000 3.8z",
  },
  discount: {
    tone: "bg-tone-orange",
    soft: "M12 22a10 10 0 100-20 10 10 0 000 20z",
    solid:
      "M7.3 15.8l8-9 1.4 1.3-8 9zM8.6 10.7a1.9 1.9 0 100-3.8 1.9 1.9 0 000 3.8zM15.4 17.1a1.9 1.9 0 100-3.8 1.9 1.9 0 000 3.8z",
  },
  offer: {
    tone: "bg-tone-red",
    soft: "M4 4h16v17l-3-2-2.5 2-2.5-2-2.5 2L7 19l-3 2z",
    solid:
      "M7.8 13.9l6.5-6.7 1.3 1.3-6.5 6.7zM8.7 10.3a1.5 1.5 0 100-3 1.5 1.5 0 000 3zM14.9 15.2a1.5 1.5 0 100-3 1.5 1.5 0 000 3z",
  },
  points: {
    tone: "bg-tone-gold",
    soft: "M12 22a10 10 0 100-20 10 10 0 000 20z",
    solid: "M12 6l1.8 3.8 4.2.5-3.1 2.9.8 4.1-3.7-2-3.7 2 .8-4.1L6 10.3l4.2-.5z",
  },
  split: {
    tone: "bg-tone-teal",
    soft: "M16.5 11.8a2.8 2.8 0 100-5.6 2.8 2.8 0 000 5.6zM16 19h6c0-3.5-2-5.5-5.5-5.5-.7 0-1.3.1-1.8.3 1 1.2 1.3 3.2 1.3 5.2z",
    solid: "M8.5 11.5a3.5 3.5 0 100-7 3.5 3.5 0 000 7zM2 19c0-4 3-6 6.5-6s6.5 2 6.5 6z",
  },
} as const;

export type ToneIconName = keyof typeof ICONS;

defineProps<{ name: ToneIconName }>();
</script>

<template>
  <span
    class="grid shrink-0 place-items-center rounded-[28%] text-white"
    :class="ICONS[name].tone"
    aria-hidden="true"
  >
    <svg
      viewBox="0 0 24 24"
      fill="currentColor"
      class="h-[62%] w-[62%]"
    >
      <path
        :d="ICONS[name].soft"
        opacity="0.45"
      />
      <path :d="ICONS[name].solid" />
    </svg>
  </span>
</template>
