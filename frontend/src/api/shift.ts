/**
 * The business day, and the tills inside it (07 §, FR-8.1..8.3, D-047).
 *
 * Two levels, and the screen shows both: a till session is one cashier and one
 * drawer, a business day is the branch. Closing one is not closing the other.
 *
 * Nothing here computes money. Expected, counted and variance all come from the
 * server (`CLAUDE.md` §5.1) — a drawer count the screen worked out itself could
 * disagree with the one ERPNext files.
 */
import { mutate, query, sendMoney } from "./client";

/** One payment method in a drawer count. */
export interface MethodLine {
  method: string;
  /** `till` is money to count; `credit` was never in the drawer (D-029). */
  kind: "till" | "credit" | "gift";
  /** How many bills it paid, whole or in part: these do not add up to the bills sold. */
  bills: number;
  taken: number;
  refunded: number;
  opening: number;
  sales: number;
  expected: number;
  /** `null` for credit: there is nothing to count. */
  counted?: number | null;
  variance?: number | null;
}

export interface ShiftReport {
  shift: string | null;
  branch: string | null;
  status: string | null;
  entry?: string;
  user?: string;
  opened_at?: string;
  orders: { total: number; closed: number; cancelled: number; still_open: number };
  /** The day's open bills, by number: what somebody has to settle or cancel (`D-498`). */
  open_orders?: {
    name: string;
    daily_number: number;
    order_type: string;
    title_ar: string;
    table: string | null;
    amount: number;
  }[];
  /**
   * Whether these open bills actually stand between the day and its close.
   *
   * **The server's answer, not the screen's.** The branch decides it (`D-105`,
   * `D-156`) and the endpoint enforces it; a screen that worked the rule out
   * again would be the second copy — the one that disagrees with the refusal.
   * Absent means any open bill blocks, which is the stricter reading.
   *
   * The report carries the two settings behind it as well, and this type does
   * not: nothing on screen reads them, and a field nobody reads is one that
   * goes quietly wrong.
   */
  blocked_by_open_orders?: boolean;
  /**
   * Whether the pile this branch is carrying is worth mentioning (`D-158`).
   *
   * A warning, never a refusal: the day closes either way. Ending the business
   * day is an accounting act and a long list is a technical complaint, so one
   * does not stop the other.
   */
  carrying_too_many?: boolean;
  /**
   * How many people are still on the clock at this branch (`D-178`).
   *
   * Closing the day sends every one of them home, at the moment it is closed.
   * Said on the screen the manager presses the button on, rather than found
   * later in a payroll report — it is the same courtesy the open bills get.
   */
  on_duty?: number;
  /**
   * Drawers still open under the day (`D-356`). Closing the day closes each at
   * its expected figures, uncounted — said before the button, by terminal and
   * cashier, because one of them may be at the other end of the counter.
   */
  open_tills?: { pos_profile: string; user: string; since: string }[];
  by_order_type: { order_type: string; title_ar: string; count: number; sales: number }[];
  /**
   * The five dishes that took the most (`FR-8.3`) — ranked by money like the
   * weekly product mix, with the quantity beside it because twenty at five is a
   * different evening from one at a hundred.
   */
  top_items: { item: string; item_name: string; qty: number; amount: number }[];
  /**
   * What each person took and refunded (FR-8.3, `D-218`) — a shared drawer is
   * counted once for everybody on it, and this is where it is traced to a name.
   */
  by_cashier: { user: string; name: string; count: number; sales: number; returns: number }[];
  by_method: MethodLine[];
  /** The methods' net, which is the net sales (`D-497`). */
  methods_total: number;
  /** VAT by rate; `gross` is after the rounding, so it is the net sales too. */
  taxes?: { rate: number; net: number; tax: number; rounding: number; gross: number }[];
  voids: number;
  /** What the withdrawn lines were worth, a bill cancelled whole included (`D-473`). */
  void_amount: number;
  /**
   * Lines taken off before the ticket printed (`D-253`) — a count of taps, not a
   * loss: nothing was cooked and no money moved. Kept apart from `voids` for
   * that reason, and read as a pattern rather than a figure to subtract.
   */
  removals: number;
  removal_amount: number;
  sales: number;
  /** Refunds paid out: how many, what they came to, and the sales without them (`D-493`). */
  returns_count: number;
  returns: number;
  net_sales: number;
  /** VAT the period owes, its refunds taken off (`D-477`). */
  tax_amount: number;
  discounts: number;
  /** The notes in it, the card terminal's slips not among them (`D-473`). */
  cash_expected: number;
  /**
   * How `cash_expected` was reached, over the cash methods alone — the float,
   * what came in and went out. Without it «expected 499» under «takings 399»
   * reads as a wrong figure. Absent on a payload older than the field.
   */
  drawer?: {
    opening: number;
    taken: number;
    refunded: number;
    moved_in: number;
    moved_out: number;
    cards_sold: number;
  };
}

export interface Settlement {
  settlement_required: boolean;
  methods: MethodLine[];
  expected: number;
  counted: number;
  variance: number;
  credit_total: number;
}

export interface ShiftState {
  branch: string;
  /** `multi` gives each cashier a drawer; `single` shares one (BR-041). */
  shift_type: "single" | "multi";
  settlement_required: boolean;
  day: {
    open: boolean;
    shift?: string;
    title?: string;
    opened_by?: string;
    opened_by_name?: string | null;
    opened_at?: string;
    is_mine?: boolean;
  };
  till: {
    open: boolean;
    entry?: string;
    user?: string;
    user_name?: string | null;
    opened_at?: string;
    is_mine?: boolean;
  };
}

export function getShiftState(posProfile: string): Promise<ShiftState> {
  return query<ShiftState>("shift.get_state", { pos_profile: posProfile });
}

/**
 * One drawer's figures.
 *
 * `forCounting` is what pops the cash drawer (`D-093`, `D-237`): the closing
 * screen asks for it because the cashier is standing there with the money.
 * Reading the same numbers on screen must not open it in front of a queue.
 */
export function getTillSummary(openingEntry: string, forCounting = false): Promise<ShiftReport> {
  return query<ShiftReport>("shift.get_till_summary", {
    opening_entry: openingEntry,
    for_counting: forCounting ? 1 : 0,
  });
}

/**
 * The drawer's financial report on paper, now — X while it is open (`D-219`).
 *
 * Refused by the server, before anything is queued, when the terminal has no
 * printer: the paper comes out behind the cashier, so "sent" has to be true.
 */
export function printTillReport(openingEntry: string): Promise<{ opening_entry: string; queued: boolean }> {
  return mutate("shift.print_till_report", { opening_entry: openingEntry });
}

export function getDaySummary(shift: string): Promise<ShiftReport> {
  return query<ShiftReport>("shift.get_day_summary", { shift });
}

/**
 * Take the drawer. Opens the day too if nobody has — one button in the morning.
 *
 * Not deferrable: a shift is what makes the terminal allowed to sell (BR-044),
 * and a device that decided that for itself could take orders no server ever
 * agreed to.
 */
export function openTill(payload: {
  pos_profile: string;
  opening_floats?: Record<string, number>;
}): Promise<{ entry: string; shift: string; joined: boolean }> {
  return mutate("shift.open_till", payload);
}

export function closeTill(payload: {
  opening_entry: string;
  counted?: Record<string, number>;
  variance_reason?: string | null;
}): Promise<{ closing_entry: string; settlement: Settlement; report: ShiftReport }> {
  return mutate("shift.close_till", payload);
}

export function closeDay(payload: {
  shift: string;
  force?: number;
  /** The terminal it was closed from, for the audit rows the close writes. */
  pos_profile?: string;
}): Promise<{
  shift: string;
  report: ShiftReport;
  closed_tills: string[];
  /** Who the close sent home (`D-178`). */
  clocked_out?: { employee: string; employee_name: string; at: string }[];
}> {
  return mutate("shift.close_day", payload);
}

/**
 * Notes in or out of the open drawer, for something that is not a sale (`D-245`).
 *
 * `sendMoney` keeps the `queue_id` until it is answered: money that moves twice
 * because a tap was repeated is the defect the whole record exists to prevent.
 */
export function moveDrawerCash(payload: {
  pos_profile: string;
  direction: "in" | "out";
  amount: number;
  reason: string;
  mode_of_payment?: string | null;
  override_token?: string | null;
}): Promise<{
  movement: string;
  drawer: string;
  amount: number;
  direction: string;
  /** The first request had landed, and this one recorded nothing. */
  already_processed?: boolean;
}> {
  return sendMoney("shift.move_drawer_cash", payload);
}
