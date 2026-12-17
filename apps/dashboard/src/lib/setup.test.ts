import { describe, expect, it } from "vitest";

import type { ProjectTemplate, Source } from "@/lib/api/types";
import type { LaunchStatus } from "@/lib/launch";
import { DEFAULT_WIDGET_CONFIG } from "@/lib/widget-config";
import { activeCrawl, crawlOrigin, failedImport, firstOpenStep, normalizeSiteUrl, parseStep, siteOrigin, stepDone, templateInUse, withTemplate } from "./setup";

const blank: LaunchStatus = {
  hasDocuments: false,
  indexed: false,
  tested: false,
  customized: false,
  hasKey: false,
  hasOrigins: false,
  live: false,
  liveAt: null,
};

function source(overrides: Partial<Source>): Source {
  return {
    id: "src",
    project_id: "proj",
    type: "url_crawl",
    config: { url: "https://example.edu/a" },
    schedule: null,
    status: "ready",
    last_run_at: null,
    last_error: null,
    created_at: "2026-12-01T00:00:00Z",
    ...overrides,
  };
}

describe("setup steps", () => {
  it("opens on the first step the project state has not proven", () => {
    expect(firstOpenStep(blank)).toBe(1);
    expect(firstOpenStep({ ...blank, hasDocuments: true })).toBe(2);
    expect(firstOpenStep({ ...blank, hasDocuments: true, tested: true })).toBe(3);
  });

  it("marks a step done only from real state", () => {
    expect(stepDone(1, { ...blank, hasDocuments: true })).toBe(false);
    expect(stepDone(1, { ...blank, hasDocuments: true, indexed: true })).toBe(true);
    expect(stepDone(2, { ...blank, tested: true })).toBe(true);
    expect(stepDone(3, { ...blank, hasKey: true, hasOrigins: true })).toBe(false);
    expect(stepDone(3, { ...blank, live: true })).toBe(true);
  });

  it("accepts only the three step numbers from the address bar", () => {
    expect(parseStep("2")).toBe(2);
    expect(parseStep("4")).toBeNull();
    expect(parseStep(null)).toBeNull();
  });
});

describe("site origin", () => {
  it("normalizes addresses typed with or without a scheme", () => {
    expect(siteOrigin("https://csie.example.edu/news?id=1")).toBe("https://csie.example.edu");
    expect(siteOrigin("  csie.example.edu/path ")).toBe("https://csie.example.edu");
    expect(siteOrigin("http://localhost:4190/")).toBe("http://localhost:4190");
    expect(siteOrigin("localhost:4190")).toBe("http://localhost:4190");
    expect(siteOrigin("127.0.0.1:8000/docs")).toBe("http://127.0.0.1:8000");
    expect(normalizeSiteUrl("csie.example.edu/news")).toBe("https://csie.example.edu/news");
  });

  it("rejects what a browser could never send as an origin", () => {
    expect(siteOrigin("")).toBeNull();
    expect(siteOrigin("javascript:alert(1)")).toBeNull();
    expect(siteOrigin("ftp://files.example.edu")).toBeNull();
  });

  it("takes the newest crawl as the site the widget will live on", () => {
    const sources = [
      source({ id: "old", config: { url: "https://old.example.edu" }, created_at: "2026-11-01T00:00:00Z" }),
      source({ id: "upload", type: "upload", config: {} }),
      source({ id: "new", config: { url: "https://new.example.edu/x" }, created_at: "2026-12-10T00:00:00Z" }),
    ];
    expect(crawlOrigin(sources)).toBe("https://new.example.edu");
    expect(crawlOrigin([])).toBeNull();
  });

  it("finds a crawl that is still running", () => {
    const running = source({ progress: { phase: "indexing", pages_fetched: 3, pages_failed: 0, documents_total: 3, documents_indexed: 1, documents_failed: 0 } });
    expect(activeCrawl([source({}), running])).toBe(running);
    expect(activeCrawl([source({})])).toBeNull();
  });

  it("reports the latest website import that failed while nothing else was imported", () => {
    const blocked = source({ id: "new", status: "failed", last_error: "The website returned 403 Forbidden.", created_at: "2026-12-02T00:00:00Z" });
    expect(failedImport([source({ status: "failed" }), blocked], false)).toBe(blocked);
  });

  it("stays quiet once content exists, while a retry runs, or when the latest import worked", () => {
    const blocked = source({ status: "failed" });
    expect(failedImport([blocked], true)).toBeNull();
    const retry = source({ id: "retry", created_at: "2026-12-02T00:00:00Z", progress: { phase: "crawling", pages_fetched: 0, pages_failed: 0, documents_total: 0, documents_indexed: 0, documents_failed: 0 } });
    expect(failedImport([blocked, retry], false)).toBeNull();
    expect(failedImport([blocked, source({ id: "ok", created_at: "2026-12-02T00:00:00Z" })], false)).toBeNull();
  });
});

describe("withTemplate", () => {
  const template: ProjectTemplate = {
    key: "edu",
    name: "Department office",
    description: "",
    system_prompt: "Be helpful",
    greeting: "Hi",
    suggested_questions: ["Template question?"],
    bot_name: "Helper",
    persona: "Friendly",
  };

  it("keeps starter questions written from the site", () => {
    const config = { ...DEFAULT_WIDGET_CONFIG, suggested_questions: ["Site question?"] };
    const next = withTemplate(config, template);
    expect(next.suggested_questions).toEqual(["Site question?"]);
    expect(next.bot_name).toBe("Helper");
  });

  it("fills an empty list from the template", () => {
    const next = withTemplate({ ...DEFAULT_WIDGET_CONFIG, suggested_questions: [" "] }, template);
    expect(next.suggested_questions).toEqual(["Template question?"]);
  });
});

describe("templateInUse", () => {
  const template: ProjectTemplate = {
    key: "docs",
    name: "Docs assistant",
    description: "",
    system_prompt: "",
    greeting: "Hi",
    suggested_questions: [],
    bot_name: "Docs",
    persona: "Precise",
  };

  it("finds the template a new project was created with", () => {
    const config = withTemplate(DEFAULT_WIDGET_CONFIG, template);
    expect(templateInUse(config, [template])).toBe("docs");
  });

  it("finds none once the owner renamed the bot", () => {
    const config = { ...withTemplate(DEFAULT_WIDGET_CONFIG, template), bot_name: "系辦小幫手" };
    expect(templateInUse(config, [template])).toBeNull();
  });
});
