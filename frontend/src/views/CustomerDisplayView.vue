<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from "vue";

import AppIcon from "@/components/AppIcon.vue";
import DisplayBanner from "@/components/display/DisplayBanner.vue";
import JoinCard from "@/components/display/JoinCard.vue";
import { useCustomerDisplayReceiver } from "@/composables/useCustomerDisplay";
import { pairedDevice } from "@/device";
import { applyToDocument, formatNumber, locale, t, timeOnly, tn } from "@/i18n";
import { atNight, useThemeStore } from "@/stores/theme";

/**
 * The screen turned around to face the guest (`FR-13`).
 *
 * A second window on the second monitor (`D-162`), or a tablet of its own
 * (`D-491`), fed by the till either way. What the research on customer displays
 * says it earns its place by: the guest watches the bill being built, line by
 * line and option by option, so a wrong item is caught while it is still cheap
 * to fix and the total is never a surprise at the end.
 *
 * **It shows nothing but the bill.** No cashier, no customer, no document
 * number, no terminal — the room can read this screen, and what is never sent
 * here cannot leak from it (`useCustomerDisplay.DisplayLine`).
 *
 * **And it never shows a sign-in form.** The route asks for no session: if the
 * cashier signs out, the guest sees the restaurant's name, not a password box.
 *
 * Type is large on purpose. This one is read standing, at arm's length, by
 * somebody who is not looking for it — the opposite of the till, where the
 * caption rule of `D-159` applies.
 */
const { state, linked, leavePhone } = useCustomerDisplayReceiver();

const clock = ref(timeOnly(new Date().toISOString()));
let ticking: number | undefined;

onMounted(() => {
  ticking = window.setInterval(() => {
    clock.value = timeOnly(new Date().toISOString());
  }, 1000);
});

onUnmounted(() => window.clearInterval(ticking));

const lines = computed(() => state.value.lines);
const money = (value: number) => formatNumber(value, 2);
/** A till's own window needs no code: it is fed by the page that opened it. */
const canPair = !pairedDevice();

// --------------------------------------------------------------------------
// The guest's two buttons
// --------------------------------------------------------------------------

const NIGHT = "rpos.display_night";
const night = ref(localStorage.getItem(NIGHT) === "1");
const themes = useThemeStore();

function toggleNight(): void {
  night.value = !night.value;
  localStorage.setItem(NIGHT, night.value ? "1" : "0");
}

watch(
  [() => JSON.stringify(state.value.theme), night],
  () => {
    themes.reset();
    themes.apply(night.value ? atNight(state.value.theme) : state.value.theme);
  },
  { immediate: true },
);

/**
 * The language is one guest's, not the shop's: it goes back when their bill
 * does. Never through `setLocale`, which would remember it for the till this
 * window shares its storage with.
 */
const own = locale.value;

function speak(language: typeof own): void {
  locale.value = language;
  applyToDocument();
}

watch(
  () => state.value.mode,
  (mode) => {
    if (mode === "idle") speak(own);
  },
);

// The dish just added is the one the guest is looking for.
const list = ref<HTMLElement | null>(null);
watch(
  () => lines.value.length,
  async (now, before) => {
    if (now <= before) return;
    await nextTick();
    list.value?.lastElementChild?.scrollIntoView?.({ block: "nearest" });
  },
);
</script>

<template>
  <main class="grid min-h-0 grid-cols-[minmax(0,1fr)] grid-rows-[minmax(0,1fr)] bg-background text-content">
    <!-- Waiting. The room is looking at this screen far more often than a
         guest is ordering at it, so it is quiet on purpose. -->
    <section
      v-if="state.mode === 'idle'"
      class="grid min-h-0 grid-rows-[minmax(0,1fr)_auto]"
    >
      <!-- What a restaurant's marketing actually looks like: a designed banner,
           and usually more than one (`D-203`). When there are none, the quiet
           block below is the whole screen. -->
      <DisplayBanner
        v-if="state.banners.length"
        :banners="state.banners"
        :seconds="state.seconds"
      />

      <div
        v-else
        class="grid content-center justify-items-center p-10 text-center"
      >
        <!-- The restaurant's own logo, when it has set one. `alt` is the name,
             so a picture that fails to load leaves the name rather than a
             broken icon in front of the room. -->
        <img
          v-if="state.logo"
          :src="state.logo"
          :alt="state.house"
          class="mx-auto mb-8 max-h-[180px] max-w-[70%] object-contain"
        >
        <p class="text-[42px] font-medium text-content">
          {{ state.house }}
        </p>
        <p class="rpos-numeric mt-4 text-[64px] font-medium tracking-tight text-content">
          {{ clock }}
        </p>
        <p class="mt-6 text-[20px] text-subtle">
          {{ t("display.welcome") }}
        </p>

        <!-- Nothing has ever arrived from the till, which on this screen looks
             identical to waiting for the next guest. It is not: the two windows
             are in different browsers or on different hostnames, and the channel
             does not cross either. Said quietly, because the room can read it. -->
        <p
          v-if="!linked"
          data-display-unlinked
          class="mt-8 text-[15px] text-muted"
        >
          {{ t("display.waiting") }}
        </p>
        <RouterLink
          v-if="!linked && canPair"
          :to="{ name: 'setup' }"
          class="mt-4 inline-flex min-h-tap items-center rounded-rpos bg-primary px-6 text-[17px] font-medium text-primary-contrast"
        >
          {{ t("display.pair") }}
        </RouterLink>

        <!-- What the manager wrote, in their own words. Kept below the fold of
             the name and the clock, and drawn only when there is one: an empty
             rule across the screen says the restaurant forgot something. -->
        <p
          v-if="state.message"
          data-display-message
          class="mx-auto mt-10 max-w-[26ch] whitespace-pre-line border-t border-line pt-8 text-[26px] leading-relaxed text-content"
        >
          {{ state.message }}
        </p>
      </div>

      <!-- With banners filling the screen, the name, the sentence and the clock
           step out of their way onto a strip rather than competing with them. -->
      <div
        v-if="state.banners.length"
        class="flex items-baseline justify-between gap-8 border-t border-line px-10 py-6"
      >
        <p class="shrink-0 text-[28px] font-medium text-content">
          {{ state.house }}
        </p>
        <p
          v-if="state.message"
          data-display-message
          class="truncate text-[22px] text-subtle"
        >
          {{ state.message }}
        </p>
        <p class="rpos-numeric shrink-0 text-[28px] text-subtle">
          {{ clock }}
        </p>
      </div>
    </section>

    <!-- Paid. The research and `FR-2.10` agree on what a guest wants next: the
         number that will be called, big enough to read from a seat. -->
    <section
      v-else-if="state.mode === 'thanks'"
      class="grid content-center justify-items-center p-10 text-center"
    >
      <div>
        <p class="text-[38px] font-medium text-content">
          {{ t("display.thanks") }}
        </p>
        <template v-if="state.number">
          <p class="mt-8 text-[22px] text-subtle">
            {{ t("display.yourNumber") }}
          </p>
          <p class="rpos-numeric text-[140px] font-medium leading-none text-primary">
            {{ formatNumber(state.number) }}
          </p>
        </template>
        <p class="rpos-numeric mt-8 text-[28px] text-subtle">
          {{ money(state.total) }} {{ t("currency.sar") }}
        </p>
      </div>
    </section>

    <!-- The bill being built (`D-491`): the dishes in cards on the wide side, and
         beside them what the guest can do and what they owe. The restaurant's
         banner fills the space between the two, and gives way when there is
         none to spare: the guest's own money outranks the marketing. -->
    <section
      v-else
      class="grid min-h-0 grid-cols-[minmax(0,1fr)] grid-rows-[minmax(0,1fr)_auto] gap-6 p-6 md:grid-cols-[minmax(0,1fr)_minmax(18rem,32%)] md:grid-rows-[minmax(0,1fr)]"
    >
      <div class="grid min-h-0 grid-cols-[minmax(0,1fr)] grid-rows-[auto_minmax(0,1fr)] gap-5">
        <header class="flex items-center justify-between gap-6">
          <div class="flex min-w-0 items-baseline gap-4">
            <h1 class="shrink-0 text-[32px] font-semibold">
              {{ t("display.order") }}
            </h1>
            <p
              v-if="lines.length"
              data-display-count
              class="truncate text-[20px] text-subtle"
            >
              {{ tn("count.items", lines.length) }}
            </p>
          </div>
          <div class="flex min-w-0 items-center gap-4">
            <!-- The number they will be called by, from the moment there is one
                 (`FR-2.10`) — not only once they have paid. -->
            <p
              v-if="state.number"
              data-display-number
              class="rpos-numeric shrink-0 rounded-full bg-primary px-5 py-1 text-[24px] font-semibold text-primary-contrast"
            >
              #{{ formatNumber(state.number) }}
            </p>
            <img
              v-if="state.logo"
              :src="state.logo"
              :alt="state.house"
              class="h-12 max-w-[9rem] object-contain"
            >
            <p
              v-else
              class="truncate text-[20px] font-medium text-subtle max-sm:hidden"
            >
              {{ state.house }}
            </p>
          </div>
        </header>

        <!-- `D-074` — a bill with nothing on it yet says so rather than showing a
           blank panel the guest reads as a broken screen. -->
        <p
          v-if="!lines.length"
          class="grid place-items-center text-[24px] text-subtle"
        >
          {{ t("display.empty") }}
        </p>

        <ul
          v-else
          ref="list"
          class="min-h-0 space-y-4 overflow-y-auto pb-2"
        >
          <li
            v-for="(line, index) in lines"
            :key="index"
            class="flex items-center gap-5 rounded-rpos-lg bg-surface p-4 shadow-card"
          >
            <div class="relative h-24 w-24 shrink-0">
              <img
                v-if="line.image"
                :src="line.image"
                alt=""
                class="h-full w-full rounded-rpos object-cover"
              >
              <span
                v-else
                class="grid h-full w-full place-items-center rounded-rpos bg-background text-muted"
              >
                <AppIcon
                  name="cloche"
                  :size="40"
                />
              </span>
              <span
                data-display-qty
                class="rpos-numeric absolute -top-2 start-[-0.5rem] rounded-full bg-primary px-2.5 py-0.5 text-[17px] font-semibold text-primary-contrast"
              >{{ formatNumber(line.qty) }}x</span>
            </div>

            <div class="min-w-0 flex-1">
              <p class="text-[24px] font-medium leading-snug">
                {{ line.name }}
              </p>
              <!-- Option by option: the research is explicit that this is where
                   a guest catches "I said no onion". -->
              <p
                v-if="line.options.length"
                class="mt-1 text-[17px] text-subtle"
              >
                {{ line.options.join(t("common.listSeparator")) }}
              </p>
            </div>

            <span class="rpos-numeric shrink-0 text-[24px] font-semibold">{{ money(line.amount) }}</span>
          </li>
        </ul>
      </div>

      <aside class="flex min-h-0 flex-col gap-5 md:rounded-rpos-lg md:bg-surface md:p-5 md:shadow-card">
        <div class="flex gap-3">
          <button
            type="button"
            data-display-language
            class="h-12 min-w-12 rounded-full border border-line-strong px-4 text-base font-semibold"
            :lang="locale === 'ar' ? 'en' : 'ar'"
            :aria-label="t('lang.other')"
            @click="speak(locale === 'ar' ? 'en' : 'ar')"
          >
            {{ t("lang.short") }}
          </button>
          <button
            type="button"
            data-display-night
            class="grid h-12 w-12 place-items-center rounded-full border border-line-strong"
            :aria-label="night ? t('display.day') : t('display.night')"
            @click="toggleNight"
          >
            <AppIcon
              :name="night ? 'sun' : 'moon'"
              :size="22"
            />
          </button>
        </div>

        <JoinCard
          :joining="state.joining"
          :bill="state.bill"
          :leave="leavePhone"
        />

        <div class="min-h-0 flex-1 max-md:hidden">
          <DisplayBanner
            v-if="state.banners.length"
            data-banner-pane
            class="h-full rounded-rpos"
            :banners="state.banners"
            :seconds="state.seconds"
          />
        </div>

        <footer class="space-y-2 text-[20px]">
          <!-- The offer is named. A guest who came in for it is looking for it
             here, and "discount" does not tell them it was honoured (`D-163`). -->
          <div
            v-if="state.promotion"
            class="flex justify-between gap-4 text-status-available"
          >
            <span class="truncate">{{ state.promotion.title }}</span>
            <span class="rpos-numeric shrink-0">−{{ money(state.promotion.amount) }}</span>
          </div>
          <!-- Their own points, named as theirs — the one line on this screen
             the guest paid for with something other than money (`D-189`). -->
          <div
            v-if="state.loyalty"
            class="flex justify-between gap-4 text-status-available"
          >
            <span>{{ t("totals.loyalty") }}</span>
            <span class="rpos-numeric shrink-0">−{{ money(state.loyalty.amount) }}</span>
          </div>
          <div
            v-if="state.discount"
            class="flex justify-between text-subtle"
          >
            <span>{{ t("totals.discount") }}</span>
            <span class="rpos-numeric">−{{ money(state.discount) }}</span>
          </div>
          <div class="flex justify-between text-subtle">
            <span>{{ t("totals.tax") }}</span>
            <span class="rpos-numeric">{{ money(state.tax) }}</span>
          </div>
          <div
            data-display-total
            class="!mt-4 flex items-baseline justify-between gap-4 border-t border-line-strong pt-4"
          >
            <span class="text-[26px] font-semibold">{{ t("totals.total") }}</span>
            <span class="rpos-numeric text-[44px] font-bold leading-none">{{ money(state.total) }}</span>
          </div>
        </footer>
      </aside>
    </section>
  </main>
</template>
