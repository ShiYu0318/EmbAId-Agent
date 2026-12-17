import { describe, expect, it } from "vitest";

import { channelLabel } from "./channels";
import { createTranslator } from "./i18n";

describe("channelLabel", () => {
  const t = createTranslator("zh-TW");

  it("names each channel instead of showing its id", () => {
    expect(channelLabel(t, "widget")).toBe("網站");
    expect(channelLabel(t, "dashboard")).toBe("儀表板測試");
    expect(channelLabel(t, "api")).toBe("API／沙盒");
  });
});
