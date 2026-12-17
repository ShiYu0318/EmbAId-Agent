import { describe, expect, it } from "vitest";

import { ApiError } from "@/lib/api/errors";
import { errorMessage } from "@/lib/hooks";
import { createTranslator } from "@/lib/i18n";

const zh = createTranslator("zh-TW");

describe("errorMessage", () => {
  it.each([
    ["wrong_password", "the current password is incorrect", "目前的密碼"],
    ["empty_file", "uploaded file is empty", "空的"],
    ["invalid_webhook_url", "webhook url rejected: private network", "Webhook"],
  ])("speaks the admin's language for %s", (code, english, expected) => {
    const message = errorMessage(zh, new ApiError(400, code, english));
    expect(message).toContain(expected);
    expect(message).not.toContain(english);
  });

  it("keeps the API's own wording for errors it has no translation for", () => {
    expect(errorMessage(zh, new ApiError(400, "error", "unknown template"))).toBe("unknown template");
  });
});
