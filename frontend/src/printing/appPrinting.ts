/**
 * A till inside the RPOS app prints through it, with nothing to set up (`D-485`, `D-486`).
 *
 * Asked each time the till opens, not once while pairing: a network that drops
 * half way, a new tablet, or keys changed in the office all mend themselves at
 * the next opening, and no code is spent twice.
 */
import { ref } from "vue";

import { command, query } from "@/api/client";
import { askApp, nativeApp } from "@/app";
import { pairedDevice } from "@/device";

import { configure, type TillPrinting } from "./direct";

const PAIR_MS = 60_000;

/** Why this till cannot print yet; said on the screen, with a button to try again. */
export const appPrintingProblem = ref<string | null>(null);

export async function readyAppPrinting(printing?: TillPrinting | null): Promise<void> {
  const app = nativeApp();
  const device = pairedDevice();
  if (!app || !device) return;
  if (printing?.direct && printing.agent === app.agent()) {
    appPrintingProblem.value = null;
    return;
  }

  const terminal = { pos_profile: device.posProfile, device_token: device.token };
  try {
    const { agent_code } = await command<{ agent_code: string }>("session.pair_app_printing", {
      ...terminal,
      device_name: app.device(),
    });
    const { error } = await askApp((native, id) => native.pairPrinting(id, agent_code), PAIR_MS);
    if (error) throw new Error(error);
    configure(device.posProfile, await query<TillPrinting>("session.till_printing", terminal));
    appPrintingProblem.value = null;
  } catch (cause) {
    appPrintingProblem.value = cause instanceof Error ? cause.message : String(cause);
  }
}
