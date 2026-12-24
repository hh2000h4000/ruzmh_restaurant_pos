import { beforeEach, describe, expect, it, vi } from "vitest";

const command = vi.fn();
vi.mock("@/api/client", () => ({ command, moneySender: vi.fn(), resetCsrfToken: vi.fn() }));

const { signIn } = await import("./auth");
const { validateDiscountOverride, validateManagerOverride } = await import("./payment");

/**
 * `docs/17` §3.0. A failed request's arguments land in Frappe's log, masked by
 * name only — `secret` is masked, `pin` is not. So every PIN leaves the till
 * named `pin_secret`, and nothing named `pin` goes with it.
 */
describe("a PIN goes to the server under a name its log masks", () => {
  beforeEach(() => {
    command.mockReset();
    command.mockResolvedValue({});
  });

  function sent(): Record<string, unknown> {
    return command.mock.calls[0][1] as Record<string, unknown>;
  }

  it("signing in", async () => {
    await signIn("13579", "Till 1");
    expect(sent()).toEqual({ pin_secret: "13579", pos_profile: "Till 1" });
  });

  it("a discount above the ceiling", async () => {
    await validateDiscountOverride({
      pin: "13579",
      percentage: 40,
      reason: "wait",
      branch: "B",
      pos_profile: "P",
      order_name: "O",
    });
    expect(sent().pin_secret).toBe("13579");
    expect(sent()).not.toHaveProperty("pin");
  });

  it("any other manager approval", async () => {
    await validateManagerOverride({
      action_type: "can_refund",
      pin: "13579",
      reason: "r",
      branch: "B",
      pos_profile: "P",
    });
    expect(sent().pin_secret).toBe("13579");
    expect(sent()).not.toHaveProperty("pin");
  });
});
