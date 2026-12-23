/**
 * May this till sell without a connection (`D-440`)?
 *
 * The terminal's own setting (`POS Profile.rpos_allow_offline`), off by default:
 * offline selling has known defects (`docs/16` §2.2). Off, nothing is composed
 * or held on this device — an action that cannot reach the server fails and
 * says so. Bills already queued are still sent: they carry money already taken.
 */
import { readonly, ref } from "vue";

const allowed = ref(false);

export const offlineAllowed = readonly(allowed);

export function setOfflineAllowed(value: boolean): void {
  allowed.value = value;
}
