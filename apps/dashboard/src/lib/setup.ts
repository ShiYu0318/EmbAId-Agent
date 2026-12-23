import { apiBaseUrl } from "@/lib/api/config";
import type { ProjectTemplate, Source, WidgetConfig } from "@/lib/api/types";
import type { LaunchStatus } from "@/lib/launch";

/** File types the document upload accepts. */
export const UPLOAD_ACCEPT = [
  ".pdf", ".docx", ".pptx", ".xlsx", ".epub", ".md", ".markdown", ".txt", ".text",
  "application/pdf", "application/x-pdf", "text/markdown", "text/x-markdown", "text/plain",
  "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
  "application/vnd.openxmlformats-officedocument.presentationml.presentation",
  "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
  "application/epub+zip",
].join(",");

/** The three steps of getting a project onto a website: add content, try it, deploy it. */
export type SetupStep = 1 | 2 | 3;
export const SETUP_STEPS: readonly SetupStep[] = [1, 2, 3];

export function setupHref(step: SetupStep): string {
  return `/setup?step=${step}`;
}

export function parseStep(value: string | null): SetupStep | null {
  return value === "1" || value === "2" || value === "3" ? (Number(value) as SetupStep) : null;
}

/** Each step is done when the project state proves it, not when a button was pressed. */
export function stepDone(step: SetupStep, status: LaunchStatus): boolean {
  if (step === 1) return status.hasDocuments && status.indexed;
  if (step === 2) return status.tested;
  return status.live;
}

/** Content still crawling counts as started: the user can try answers while it indexes. */
export function firstOpenStep(status: LaunchStatus): SetupStep {
  if (!status.hasDocuments) return 1;
  if (!status.tested) return 2;
  return 3;
}

/**
 * A typed website address as a full http(s) URL, or null. A bare host gets https,
 * except a local one, which is almost always plain http during development.
 */
export function normalizeSiteUrl(value: string): string | null {
  const text = value.trim();
  if (!text) return null;
  const local = /^(localhost|127\.0\.0\.1|\[::1\])(:|\/|$)/i.test(text);
  const withScheme = /^[a-z][a-z0-9+.-]*:\/\//i.test(text) ? text : `${local ? "http" : "https"}://${text}`;
  try {
    const url = new URL(withScheme);
    return (url.protocol === "http:" || url.protocol === "https:") && url.hostname ? url.href : null;
  } catch {
    return null;
  }
}

/** The scheme and host of an http(s) address, or null for anything else. */
export function siteOrigin(value: string): string | null {
  const url = normalizeSiteUrl(value);
  return url ? new URL(url).origin : null;
}

/** The website the newest crawl started from, which is where the widget will live. */
export function crawlOrigin(sources: Source[]): string | null {
  const crawls = sources
    .filter((source) => source.type === "url_crawl" && typeof source.config.url === "string")
    .sort((a, b) => b.created_at.localeCompare(a.created_at));
  return crawls.length ? siteOrigin(crawls[0].config.url as string) : null;
}

/** A crawl that has not finished fetching and indexing yet. */
export function activeCrawl(sources: Source[]): Source | null {
  return sources.find((source) => source.progress && source.progress.phase !== "finished") ?? null;
}

/**
 * The website import that failed and left the project with nothing to answer from, or null.
 * Once any content exists, a failed re-crawl is the knowledge base's business, not setup's.
 */
export function failedImport(sources: Source[], hasDocuments: boolean): Source | null {
  if (hasDocuments || activeCrawl(sources)) return null;
  const crawls = sources
    .filter((source) => source.type === "url_crawl")
    .sort((a, b) => b.created_at.localeCompare(a.created_at));
  return crawls[0]?.status === "failed" ? crawls[0] : null;
}

/**
 * Template fields a persona controls. Starter questions already in the list were written
 * from this site, so a generic template set only fills an empty list.
 */
export function withTemplate(config: WidgetConfig, template: ProjectTemplate): WidgetConfig {
  return {
    ...config,
    bot_name: template.bot_name,
    greeting: template.greeting,
    persona: template.persona,
    suggested_questions: config.suggested_questions.some((q) => q.trim())
      ? config.suggested_questions
      : [...template.suggested_questions],
  };
}

// The template whose voice the widget still uses, so the picker can show it as chosen.
export function templateInUse(config: WidgetConfig, templates: readonly ProjectTemplate[]): string | null {
  const match = templates.find((t) => t.bot_name === config.bot_name && t.persona === config.persona);
  return match?.key ?? null;
}

// The snippet points at this install's own API, which serves the widget at /widget.js.
// NEXT_PUBLIC_WIDGET_URL overrides the script source, e.g. when the widget sits on a CDN.
export function buildSnippet(projectId: string, key: string): string {
  const base = apiBaseUrl().replace(/\/$/, "");
  const src = process.env.NEXT_PUBLIC_WIDGET_URL || `${base}/widget.js`;
  const attrs = [`  data-key="${key}"`, `  data-project="${projectId}"`, `  data-api-url="${base}"`];
  return `<script src="${src}"\n${attrs.join("\n")}></script>`;
}
