import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { TraceViewer } from "@/components/trace-viewer";
import { I18nProvider } from "@/lib/i18n";
import type { RetrievalTrace, TraceChunk } from "@/lib/api/types";

const baseTrace: RetrievalTrace = {
  original_query: "退貨政策是什麼",
  rewritten_query: "貴公司的退貨政策內容",
  vector_hits: [{ chunk_id: "chunk_a", document_id: "doc_a", score: 0.82, rank: 1 }],
  lexical_hits: [{ chunk_id: "chunk_b", document_id: "doc_b", score: 0.4, rank: 1 }],
  fused_hits: [
    {
      chunk_id: "chunk_a",
      document_id: "doc_a",
      rrf_score: 0.031,
      score: 0.82,
      vector_rank: 1,
      lexical_rank: null,
      trust_score: 1,
      is_stale: false,
    },
  ],
  reranked_hits: [{ chunk_id: "chunk_a", document_id: "doc_a", rerank_score: 0.91 }],
  confidence_score: 0.91,
  confidence_threshold: 0.35,
  answered: true,
  refusal_reason: null,
  timings_ms: { embed: 12.4, rerank: 30.1 },
};

function renderTrace(trace: RetrievalTrace, chunks: Record<string, TraceChunk> = {}) {
  // The assertions read the Traditional Chinese copy; pin it instead of following the browser.
  window.localStorage.setItem("embaid.locale", "zh-TW");
  return render(
    <I18nProvider>
      <TraceViewer trace={trace} chunks={chunks} />
    </I18nProvider>,
  );
}

describe("TraceViewer", () => {
  it("names each passage by its page and opening words, keeping the id for unknown ones", () => {
    renderTrace(baseTrace, { chunk_a: { document_title: "退貨說明", excerpt: "七天內可申請退貨。" } });
    expect(screen.getAllByText("退貨說明").length).toBeGreaterThan(0);
    expect(screen.getAllByText("七天內可申請退貨。").length).toBeGreaterThan(0);
    expect(screen.queryByText("chunk_a")).not.toBeInTheDocument();
    // chunk_b was deleted by a later crawl: show what we have.
    expect(screen.getByText("chunk_b")).toBeInTheDocument();
  });

  it("renders the original and rewritten queries", () => {
    renderTrace(baseTrace);
    expect(screen.getByText("退貨政策是什麼")).toBeInTheDocument();
    expect(screen.getByText("貴公司的退貨政策內容")).toBeInTheDocument();
  });

  it("says what judged the evidence and why the model wrote nothing", () => {
    renderTrace({
      ...baseTrace,
      answered: false,
      confidence_score: null,
      evidence_check: "model",
      refusal_reason: "model_failed",
      model_failure: "provider_auth_failed",
    });
    expect(screen.getByText(/對話模型（沒有可用的重排序器）/)).toBeInTheDocument();
    expect(screen.getByText(/供應商拒絕了 API 金鑰/)).toBeInTheDocument();
    expect(screen.getByText(/改為顯示找到的段落/)).toBeInTheDocument();
  });

  it("shows an answered decision above threshold", () => {
    renderTrace(baseTrace);
    expect(screen.getByText("已回答")).toBeInTheDocument();
    expect(screen.getByText("高於門檻")).toBeInTheDocument();
  });

  it("shows a refusal below threshold", () => {
    renderTrace({
      ...baseTrace,
      answered: false,
      confidence_score: 0.1,
      refusal_reason: "no relevant content",
    });
    expect(screen.getByText("已拒答")).toBeInTheDocument();
    expect(screen.getByText("低於門檻")).toBeInTheDocument();
  });

  it("marks a direct reply to small talk that skipped retrieval", () => {
    renderTrace({
      ...baseTrace,
      route: "direct",
      route_method: "rule",
      vector_hits: [],
      lexical_hits: [],
      fused_hits: [],
      reranked_hits: [],
      confidence_score: null,
      timings_ms: { route: 0.2 },
    });
    expect(screen.getByText("已回答")).toBeInTheDocument();
    expect(screen.getByText("閒聊，未查詢知識庫")).toBeInTheDocument();
    expect(screen.getByText("路由方式: 規則判斷")).toBeInTheDocument();
    expect(screen.queryByText("高於門檻")).not.toBeInTheDocument();
  });

  it("lists each retrieval round when the agent searched again", () => {
    renderTrace({
      ...baseTrace,
      rounds: [
        { round: 1, query: "退貨政策是什麼", new_candidates: 4, pool: 4, confidence: 0.12, timings_ms: {} },
        { round: 2, query: "退貨 期限 天數", new_candidates: 2, pool: 6, confidence: 0.91, timings_ms: {} },
      ],
    });
    expect(screen.getByText("檢索輪次")).toBeInTheDocument();
    expect(screen.getByText("退貨 期限 天數")).toBeInTheDocument();
    expect(screen.getByText("0.120")).toBeInTheDocument();
  });

  it("shows no number and no threshold verdict when the chat model refused", () => {
    renderTrace({
      ...baseTrace,
      answered: false,
      confidence_score: null,
      evidence_check: "model",
      refusal_reason: "low_confidence",
      rounds: [
        { round: 1, query: "退貨政策是什麼", new_candidates: 4, pool: 4, confidence: null, timings_ms: {} },
        { round: 2, query: "退貨 期限 天數", new_candidates: 2, pool: 6, confidence: null, timings_ms: {} },
      ],
    });
    expect(screen.getByText("已拒答")).toBeInTheDocument();
    expect(screen.queryByText("低於門檻")).not.toBeInTheDocument();
    expect(screen.getAllByText("—").length).toBeGreaterThanOrEqual(3);
  });

  it("hides the rounds card when there was only one round", () => {
    renderTrace({
      ...baseTrace,
      rounds: [{ round: 1, query: "退貨政策是什麼", new_candidates: 4, pool: 4, confidence: 0.91, timings_ms: {} }],
    });
    expect(screen.queryByText("檢索輪次")).not.toBeInTheDocument();
  });

  it("renders per-stage timings", () => {
    renderTrace(baseTrace);
    expect(screen.getByText("embed")).toBeInTheDocument();
    expect(screen.getByText("rerank")).toBeInTheDocument();
  });

  it("shows search ranks as the API numbers them, starting at 1", () => {
    renderTrace(baseTrace);

    const rows = screen.getAllByRole("row").filter((row) => row.textContent?.includes("chunk_a"));
    expect(rows.length).toBeGreaterThan(0);
    for (const row of rows) {
      expect(row.textContent).not.toMatch(/(^|\D)2(\D|$)/);
    }
    expect(screen.getAllByRole("cell", { name: "1" }).length).toBeGreaterThanOrEqual(2);
  });
});

describe("labelOf", () => {
  it("names known trace values in the reader's language and passes newer ones through", async () => {
    const { labelOf } = await import("./trace-viewer");
    const t = (key: string) => `<${key}>`;
    expect(labelOf(t, { default: "trace.routeByDefault" }, "default")).toBe("<trace.routeByDefault>");
    expect(labelOf(t, { default: "trace.routeByDefault" }, "embedding")).toBe("embedding");
  });
});
