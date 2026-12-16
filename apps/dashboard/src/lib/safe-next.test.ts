import { describe, expect, it } from "vitest";

import { safeNext } from "./safe-next";

describe("safeNext", () => {
  it("keeps a path inside the app, with its query", () => {
    expect(safeNext("/knowledge")).toBe("/knowledge");
    expect(safeNext("/conversations?id=c1")).toBe("/conversations?id=c1");
  });

  it("refuses anything that could leave the app or loop back to login", () => {
    for (const value of [null, "", "https://evil.example", "//evil.example", "/\\evil.example", "knowledge", "/login?next=/x"]) {
      expect(safeNext(value)).toBeNull();
    }
  });
});
