// @vitest-environment jsdom

/**
 * Which of the server's messages the cashier reads (`D-270`).
 *
 * A refund refused because a gift card paid the bill came back as «Payment
 * methods refreshed» — ERPNext's own note, printed before our refusal and
 * picked because it was first.
 */
import { afterEach, describe, expect, it, vi } from "vitest";

import { onPapers, ping, query, readError, setTillName } from "@/api/client";
import { processPayment } from "@/api/payment";
import { createReturn } from "@/api/returns";
import { moveDrawerCash } from "@/api/shift";
import { t } from "@/i18n";

function messages(...rows: Record<string, unknown>[]): { _server_messages: string } {
  return { _server_messages: JSON.stringify(rows.map((row) => JSON.stringify(row))) };
}

describe("reading a refusal", () => {
  it("reads the refusal, not a note printed before it", () => {
    const error = readError(
      messages(
        { message: "Payment methods refreshed. Please review before proceeding.", alert: 1 },
        { message: "The gift card paid 53.00 of this bill.", raise_exception: 1 },
      ),
      417,
    );

    expect(error.message).toBe("The gift card paid 53.00 of this bill.");
  });

  it("reads the last message that is not an alert when none is marked", () => {
    const error = readError(messages({ message: "note", alert: 1 }, { message: "the reason" }), 417);

    expect(error.message).toBe("the reason");
  });

  it("still reads a single message", () => {
    expect(readError(messages({ message: "only one" }), 417).message).toBe("only one");
  });
});

/**
 * `D-415` — paper beside any answer reaches the till's printing, and only then.
 */
describe("paper beside an answer", () => {
  afterEach(() => {
    setTillName(null);
    onPapers(null);
    vi.unstubAllGlobals();
  });

  function server(status: number, body: unknown) {
    return vi.fn().mockResolvedValue({ ok: status < 400, status, json: async () => body });
  }

  it("names the till on every request once it prints direct", async () => {
    const fetched = server(200, { message: 1 });
    vi.stubGlobal("fetch", fetched);
    setTillName("كاشير 2");

    await query("anything");

    expect(fetched.mock.calls[0][1].headers["X-RPOS-Till"]).toBe(encodeURIComponent("كاشير 2"));
  });

  it("sends no name from a till printing through the server", async () => {
    const fetched = server(200, { message: 1 });
    vi.stubGlobal("fetch", fetched);

    await query("anything");

    expect(fetched.mock.calls[0][1].headers).not.toHaveProperty("X-RPOS-Till");
  });

  it("passes the paper on, and still answers with the message", async () => {
    const taken = vi.fn();
    onPapers(taken);
    vi.stubGlobal("fetch", server(200, { message: { paid: true }, rpos_papers: [{ job: "J" }] }));

    await expect(query("anything")).resolves.toEqual({ paid: true });
    expect(taken).toHaveBeenCalledWith([{ job: "J" }]);
  });

  it("takes no paper from a refused request: it was rolled back with it", async () => {
    const taken = vi.fn();
    onPapers(taken);
    vi.stubGlobal("fetch", server(417, { exception: "x", rpos_papers: [{ job: "J" }] }));

    await expect(query("anything")).rejects.toThrow();
    expect(taken).not.toHaveBeenCalled();
  });
});

/** `D-440` — a slow line answers for itself instead of freezing the till. */
describe("a line that never answers", () => {
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  function hanging() {
    return vi.fn(
      (_url: string, options: RequestInit) =>
        new Promise((_resolve, reject) => {
          options.signal?.addEventListener("abort", () => reject(new Error("aborted")));
        }),
    );
  }

  it.each([
    ["the connection probe", 8_000, () => ping()],
    ["any other call", 30_000, () => query("order.get_order")],
    ["closing the day", 120_000, () => query("shift.close_day")],
  ])("gives up on %s after %i ms", async (_name, limit, call) => {
    vi.useFakeTimers();
    vi.stubGlobal("fetch", hanging());
    let failure: { isOffline?: boolean; message?: string } | null = null;
    void call().catch((cause) => (failure = cause));

    await vi.advanceTimersByTimeAsync(limit - 1);
    expect(failure).toBeNull();

    await vi.advanceTimersByTimeAsync(1);
    expect(failure).toMatchObject({ isOffline: true, message: t("err.slow") });
  });

  it("counts an answer cut half way as no answer", async () => {
    const json = () => Promise.reject(new TypeError("network error"));
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ ok: true, status: 200, json }));

    await expect(query("anything")).rejects.toMatchObject({ isOffline: true });
  });
});

/** `D-440` — the money may have been taken: the second press must not be a second sale. */
describe("a payment that got no answer", () => {
  afterEach(() => {
    localStorage.clear();
    vi.unstubAllGlobals();
    delete (window as unknown as { csrf_token?: string }).csrf_token;
  });

  const cash = { order_name: "RO-1", payments: [{ method: "Cash", amount: 10 }] };
  const mada = { order_name: "RO-1", payments: [{ method: "mada", amount: 10 }] };

  function ids(fetched: ReturnType<typeof vi.fn>): string[] {
    return fetched.mock.calls.map((call) => JSON.parse(call[1].body).queue_id);
  }

  it("goes again under the same id, and under a new one once it changes", async () => {
    (window as unknown as { csrf_token?: string }).csrf_token = "tok";
    const fetched = vi.fn().mockRejectedValue(new TypeError("failed to fetch"));
    vi.stubGlobal("fetch", fetched);

    await expect(processPayment(cash)).rejects.toThrow();
    await expect(processPayment(cash)).rejects.toThrow();
    await expect(processPayment(mada)).rejects.toThrow();

    const [first, second, third] = ids(fetched);
    expect(second).toBe(first);
    expect(third).not.toBe(first);
  });

  const ice = { pos_profile: "T1", direction: "out" as const, amount: 30, reason: "ice" };
  const lost = new TypeError("failed to fetch");

  function server(...answers: unknown[]) {
    (window as unknown as { csrf_token?: string }).csrf_token = "tok";
    const fetched = vi.fn();
    for (const answer of answers) {
      if (answer instanceof Error) fetched.mockRejectedValueOnce(answer);
      else fetched.mockResolvedValueOnce(answer);
    }
    vi.stubGlobal("fetch", fetched);
    return fetched;
  }
  const says = (status: number, message: unknown) => ({
    ok: status < 400,
    status,
    json: async () => ({ message }),
  });

  it("keeps its id through a failure in between, until it is answered", async () => {
    const fetched = server(lost, says(502, "bad gateway"), says(417, "busy"), says(200, {}), says(200, {}));

    for (let press = 0; press < 3; press += 1) await expect(moveDrawerCash(ice)).rejects.toThrow();
    await moveDrawerCash(ice);
    await moveDrawerCash(ice);

    const [first, second, third, answered, another] = ids(fetched);
    expect([second, third, answered]).toEqual([first, first, first]);
    expect(another).not.toBe(first);
  });

  it("keeps its id when the page is loaded again", async () => {
    const fetched = server(lost, lost);
    await expect(moveDrawerCash(ice)).rejects.toThrow();

    vi.resetModules();
    const reloaded = await import("@/api/shift");
    await expect(reloaded.moveDrawerCash(ice)).rejects.toThrow();

    const [first, second] = ids(fetched);
    expect(second).toBe(first);
  });

  it("forgets it after a shift's length", async () => {
    vi.useFakeTimers();
    const fetched = server(lost, lost);
    await expect(moveDrawerCash(ice)).rejects.toThrow();
    vi.advanceTimersByTime(13 * 60 * 60 * 1000);
    await expect(moveDrawerCash(ice)).rejects.toThrow();
    vi.useRealTimers();

    const [first, second] = ids(fetched);
    expect(second).not.toBe(first);
  });

  it("is a second refund once the first one shows in what is left", async () => {
    const fetched = server(lost, lost, lost);
    const refund = { order_name: "RO-1", items: [{ row: "a", qty: 1 }], reason_code: "goods_returned" as const };

    await expect(createReturn(refund, [0])).rejects.toThrow();
    await expect(createReturn(refund, [0])).rejects.toThrow();
    await expect(createReturn(refund, [1])).rejects.toThrow();

    const [first, second, afterwards] = ids(fetched);
    expect(second).toBe(first);
    expect(afterwards).not.toBe(first);
  });

  it("is not made a new request by the manager approving it again", async () => {
    const fetched = server(lost, lost);

    await expect(moveDrawerCash({ ...ice, override_token: "one" })).rejects.toThrow();
    await expect(moveDrawerCash({ ...ice, override_token: "two" })).rejects.toThrow();

    const [first, second] = ids(fetched);
    expect(second).toBe(first);
    expect(JSON.parse(fetched.mock.calls[1][1].body).override_token).toBe("two");
  });

  it("takes a new id after the server refused it", async () => {
    (window as unknown as { csrf_token?: string }).csrf_token = "tok";
    const fetched = vi
      .fn()
      .mockResolvedValue({ ok: false, status: 417, json: async () => ({ message: "refused" }) });
    vi.stubGlobal("fetch", fetched);

    await expect(processPayment(cash)).rejects.toThrow();
    await expect(processPayment(cash)).rejects.toThrow();

    const [first, second] = ids(fetched);
    expect(second).not.toBe(first);
  });
});
