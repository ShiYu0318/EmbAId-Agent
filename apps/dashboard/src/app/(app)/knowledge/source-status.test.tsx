import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { createTranslator } from "@/lib/i18n";

import { formatSourceError } from "./crawl-error-messages";
import { SourceStatus } from "./source-status";

describe("SourceStatus", () => {
  it("renders the failed reason in English", () => {
    render(
      <SourceStatus status="failed" lastError="The website returned 403 Forbidden." locale="en">
        <span>Failed</span>
      </SourceStatus>,
    );

    expect(screen.getByText("Failed")).toBeInTheDocument();
    expect(screen.getByText("The website returned 403 Forbidden.")).toBeInTheDocument();
  });

  it("localizes known crawl failure reasons into zh-TW", () => {
    render(
      <SourceStatus status="failed" lastError="The website returned 403 Forbidden." locale="zh-TW">
        <span>失敗</span>
      </SourceStatus>,
    );

    expect(screen.getByText("失敗")).toBeInTheDocument();
    expect(screen.getByText("網站拒絕存取（HTTP 403 Forbidden）。")).toBeInTheDocument();
  });

  it("renders a translated step alongside the error", () => {
    render(
      <SourceStatus
        status="failed"
        failedStep="embed"
        lastError="Check the API key."
        locale="zh-TW"
        t={createTranslator("zh-TW")}
      >
        <span>失敗</span>
      </SourceStatus>,
    );
    expect(screen.getByText("失敗步驟：產生嵌入向量")).toBeInTheDocument();
    expect(screen.getByText("Check the API key.")).toBeInTheDocument();
  });

  it("hides the error message when status is not failed", () => {
    render(
      <SourceStatus status="ready" lastError="The website returned 403 Forbidden." locale="en">
        <span>Ready</span>
      </SourceStatus>,
    );

    expect(screen.queryByText("The website returned 403 Forbidden.")).not.toBeInTheDocument();
  });
});

describe("formatSourceError", () => {
  it("localizes dynamic 5xx status errors and falls back for unknown errors", () => {
    expect(formatSourceError("The website returned a server error (HTTP 502).", "zh-TW")).toBe(
      "網站伺服器發生錯誤（HTTP 502）。",
    );
    expect(formatSourceError("Custom unexpected failure", "zh-TW")).toBe(
      "Custom unexpected failure",
    );
  });
});
