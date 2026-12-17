import { describe, expect, it } from "vitest";

import { passwordStrength } from "./password";

describe("passwordStrength", () => {
  it("says nothing until there is something to judge", () => {
    expect(passwordStrength("")).toBe("empty");
  });

  it("flags anything under the minimum length as too short", () => {
    expect(passwordStrength("Ab1!xyz")).toBe("short");
  });

  it("calls common and repetitive passwords weak however long they are", () => {
    expect(passwordStrength("password123!")).toBe("weak");
    expect(passwordStrength("aaaaaaaaaaaaaaaa")).toBe("weak");
    expect(passwordStrength("ababababab")).toBe("weak");
    expect(passwordStrength("abcdefghij")).toBe("weak");
  });

  it("rewards variety and length", () => {
    expect(passwordStrength("lightyear-2026")).toBe("strong");
    expect(passwordStrength("lightyear2026")).toBe("fair");
    expect(passwordStrength("Correct-Horse-Battery")).toBe("strong");
    expect(passwordStrength("correcthorsebatterystaple")).toBe("fair");
  });
});
