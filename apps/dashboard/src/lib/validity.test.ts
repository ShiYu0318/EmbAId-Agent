import { expect, it } from "vitest";

import { endOf, firstDay, lastDay, startOf } from "./validity";

it("keeps the picked days when a period is read back", () => {
  for (const day of ["2026-12-28", "2026-12-31", "2028-02-29"]) {
    expect(firstDay(startOf(day))).toBe(day);
    expect(lastDay(endOf(day))).toBe(day);
  }
});

it("covers the last day to its end", () => {
  expect(new Date(endOf("2026-12-31")!)).toEqual(new Date(2027, 0, 1));
  expect(new Date(startOf("2026-12-31")!)).toEqual(new Date(2026, 11, 31));
});

it("leaves an empty side open", () => {
  expect([startOf(""), endOf(""), firstDay(null), lastDay(undefined)]).toEqual([null, null, "", ""]);
});
