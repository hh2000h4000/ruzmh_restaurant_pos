// @vitest-environment jsdom

/** The till inside the RPOS app: paper by a call, and keys that mend themselves (`D-485`, `D-486`). */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const client = vi.hoisted(() => ({ command: vi.fn(), query: vi.fn(), setTillName: vi.fn(), onPapers: vi.fn() }));
vi.mock("@/api/client", () => client);
vi.mock("@/device", () => ({ pairedDevice: () => ({ posProfile: "كاشير 1", token: "T" }) }));

import type { AppAnswer } from "@/app";
import { appPrintingProblem, readyAppPrinting } from "@/printing/appPrinting";
import { configure, handPapers, lastPaper, receiptProblem, type Paper } from "@/printing/direct";

const DIRECT = { direct: true, agent: "AGT-1", agent_url: "http://127.0.0.1:17891", token: "k", ink_threshold: 128, band_rows: 24 };

let answers: AppAnswer[];
const app = {
  device: () => "samsung SM-X200",
  version: () => "0.3.0",
  agent: vi.fn(() => "AGT-1"),
  pairPrinting: vi.fn((id: string) => reply(id)),
  print: vi.fn((...[id]: [id: string, paper: string]) => reply(id)),
  reset: vi.fn(),
};

function reply(id: string): void {
  const answer = answers.shift() ?? {};
  queueMicrotask(() => window.rposAppAnswer?.(id, answer));
}

function receipt(job: string, extra: Partial<Paper> = {}): Paper {
  return { job, printer: { name: "PRT-1", title: "الكاشير" }, copies: 1, raw: "G0A=", receipt: "INV-1", ...extra } as Paper;
}

beforeEach(() => {
  vi.clearAllMocks();
  window.RPOSApp = app;
  answers = [];
  configure("كاشير 1", DIRECT);
});

afterEach(() => {
  delete window.RPOSApp;
  vi.unstubAllGlobals();
});

describe("a till in the app", () => {
  it("hands its paper to the app and never to a port", async () => {
    const fetched = vi.fn();
    vi.stubGlobal("fetch", fetched);
    answers = [{ status: "printed" }];

    await handPapers([receipt("J1")]);

    expect(JSON.parse(app.print.mock.calls[0][1])).toMatchObject({ job: "J1", payload: "G0A=", copies: 1 });
    expect(fetched).not.toHaveBeenCalled();
    expect(receiptProblem.value).toBeNull();
  });

  it("says which receipt did not print, sure or not, and prints nothing again by itself", async () => {
    answers = [{ status: "failed" }];
    await handPapers([receipt("J2")]);
    expect(receiptProblem.value).toMatchObject({ invoice: "INV-1", unsure: false });

    answers = [{ status: "unconfirmed" }];
    await handPapers([receipt("J3")]);
    expect(receiptProblem.value).toMatchObject({ invoice: "INV-1", unsure: true });
    expect(app.print).toHaveBeenCalledTimes(2);

    answers = [{ status: "printed" }];
    await handPapers([receipt("J4")]);
    expect(receiptProblem.value).toBeNull();
  });

  it("says nothing of a receipt its backup printed", async () => {
    answers = [{ status: "failed" }, { status: "printed" }];
    const fallback = { job: "J5-b", printer: { name: "PRT-2", title: "ب" }, width: 512, cut: true };

    await handPapers([receipt("J5", { fallback } as Partial<Paper>)]);

    expect(receiptProblem.value).toBeNull();
    expect([lastPaper["PRT-1"], lastPaper["PRT-2"]]).toEqual(["failed", "printed"]);
  });

  it("asks for nothing when the app already holds the terminal's agent", async () => {
    await readyAppPrinting(DIRECT);
    expect(client.command).not.toHaveBeenCalled();
  });

  it("pairs itself when it does not, and says why when it could not", async () => {
    app.agent.mockReturnValue("");
    client.command.mockResolvedValue({ agent_code: "123" });
    client.query.mockResolvedValue(DIRECT);
    answers = [{ error: "the code is spent" }];

    await readyAppPrinting({ ...DIRECT, direct: false });
    expect(appPrintingProblem.value).toBe("the code is spent");

    await readyAppPrinting();
    expect(client.command).toHaveBeenLastCalledWith("session.pair_app_printing", {
      pos_profile: "كاشير 1",
      device_token: "T",
      device_name: "samsung SM-X200",
    });
    expect(app.pairPrinting).toHaveBeenLastCalledWith(expect.any(String), "123");
    expect(appPrintingProblem.value).toBeNull();
  });
});
