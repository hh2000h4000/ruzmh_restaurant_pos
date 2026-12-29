import { formatNumber, t } from "@/i18n";

/**
 * A difference said as a cashier says it — "short 202.45", not "-202.45"
 * (`D-497`). Zero in all with two methods out is no amount either way (`D-449`).
 */
export function varianceText(value: number): string {
  const amount = formatNumber(Math.abs(value), 2);
  if (Math.abs(value) < 0.005) return amount;
  return t(value < 0 ? "shift.short" : "shift.over", { amount });
}
