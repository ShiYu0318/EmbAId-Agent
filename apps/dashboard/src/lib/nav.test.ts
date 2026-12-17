import { describe, expect, it } from "vitest";

import { isNavItemActive } from "./nav";

describe("isNavItemActive", () => {
  it.each([
    ["/", "/", true],
    ["/knowledge", "/", false],
    ["/knowledge", "/knowledge", true],
    ["/knowledge/doc_1", "/knowledge", true],
    ["/knowledge-gaps", "/knowledge", false],
    ["/knowledge-gaps", "/knowledge-gaps", true],
  ])("%s against %s is %s", (pathname, href, expected) => {
    expect(isNavItemActive(pathname, href)).toBe(expected);
  });
});
