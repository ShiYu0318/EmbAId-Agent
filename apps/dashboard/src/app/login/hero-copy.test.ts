import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";

describe("login particle field", () => {
  it("serves the landing page's hero.js unchanged", () => {
    // The login page reuses the landing animation; edit apps/landing/hero.js and copy it over.
    const landing = readFileSync(resolve(__dirname, "../../../../landing/hero.js"), "utf8");
    const served = readFileSync(resolve(__dirname, "../../../public/hero.js"), "utf8");
    expect(served).toBe(landing);
  });
});
