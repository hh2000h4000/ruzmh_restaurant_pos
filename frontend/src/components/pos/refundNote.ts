import type { OpenOrder } from "@/api/order";
import { formatNumber, t } from "@/i18n";

/** What went back out of a bill, in words: all of it, or how much (`D-490`). */
export function refundNote(order: OpenOrder): string {
  return order.returned_amount >= order.total_amount
    ? t("ret.returnedWhole")
    : t("ret.returnedPart", { amount: formatNumber(order.returned_amount, 2) });
}
