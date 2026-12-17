import { describe, expect, it } from "vitest";

import { anchoredStyle } from "./anchored";

const rect = { left: 12, right: 52, top: 100, bottom: 144, width: 40, height: 44 } as DOMRect;

describe("anchoredStyle", () => {
  it("opens below the trigger and never narrower than asked", () => {
    expect(anchoredStyle(rect, "below", 240, 800)).toEqual({ position: "fixed", left: 12, top: 150, width: 240 });
  });

  it("opens above the trigger, measured from the bottom of the viewport", () => {
    expect(anchoredStyle(rect, "above", 0, 800)).toEqual({ position: "fixed", left: 12, bottom: 706, width: 40 });
  });

  it("opens beside a collapsed rail, growing down from a trigger near the top", () => {
    expect(anchoredStyle(rect, "beside", 260, 800)).toEqual({ position: "fixed", left: 64, top: 100, width: 260 });
  });

  it("opens beside a collapsed rail, growing up from a trigger near the bottom", () => {
    const low = { ...rect, top: 700, bottom: 744 } as DOMRect;
    expect(anchoredStyle(low, "beside", 260, 800)).toEqual({ position: "fixed", left: 64, bottom: 56, width: 260 });
  });
});
