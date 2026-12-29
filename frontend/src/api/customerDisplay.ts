import { command } from "@/api/client";
import type { DisplayState, GuestPhone } from "@/composables/useCustomerDisplay";
import { displayToken, pairedDevice } from "@/device";

/** Where Frappe's realtime service is, and the room this till and its screen share. */
export interface DisplayLine {
  site: string;
  /** Set on a developer's machine alone; in production the site's address carries it. */
  port: number | null;
  channel: string;
}

export interface DisplayStatus {
  paired: boolean;
  name: string | null;
  line: DisplayLine | null;
}

/** Which till is asking, and the proof that this machine is it (`D-226`). */
function till(): { pos_profile: string; device_token: string } {
  const paired = pairedDevice();
  return { pos_profile: paired?.posProfile ?? "", device_token: paired?.token ?? "" };
}

export const displayStatus = () => command<DisplayStatus>("customer_display.status", till());

export const issueDisplayCode = () =>
  command<{ code: string; minutes: number }>("customer_display.issue_code", till());

export const unpairDisplay = () => command<{ paired: boolean }>("customer_display.unpair", till());

export const showOnDisplay = (state: DisplayState) =>
  command<{ paired: boolean }>("customer_display.show", { ...till(), state });

/** The number a guest left, handed over once. */
export const takePhone = () => command<{ left: GuestPhone | null }>("customer_display.take_phone", till());

// The screen's own two calls: nobody is signed in there, only its token speaks.

export const currentDisplay = () =>
  command<{ state: Partial<DisplayState> | null; line: DisplayLine }>("customer_display.current", {
    token: displayToken(),
  });

export const leavePhone = (left: GuestPhone) =>
  command<{ ok: boolean }>("customer_display.leave_phone", { token: displayToken(), ...left });
