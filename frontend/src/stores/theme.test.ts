// @vitest-environment jsdom

import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it } from "vitest";

import { contrastRatio, useThemeStore } from "@/stores/theme";

const read = (token: string) => document.documentElement.style.getPropertyValue(`--rpos-${token}`);

beforeEach(() => setActivePinia(createPinia()));

/** `D-465` — a colour the manager never sees still has to follow the ones chosen. */
describe("the greys that follow a theme", () => {
  it("keeps grey words readable and lines quiet on a dark theme", () => {
    const theme = useThemeStore();
    theme.apply({ text: "#FFFFFF", surface: "#26292C", background: "#181A1C" });

    expect(contrastRatio(read("subtle"), "38 41 44")).toBeGreaterThan(4.5);
    expect(contrastRatio(read("border"), "38 41 44")).toBeLessThan(2);

    theme.reset();
    expect(read("subtle")).toBe("");
  });

  it("lands on the house greys for the house colours", () => {
    useThemeStore().apply({ text: "#14171A", surface: "#FFFFFF" });

    expect(read("subtle")).toBe("95 97 99");
    expect(contrastRatio(read("border"), "231 232 232")).toBeLessThan(1.03);
  });
});
