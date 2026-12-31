import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import TracePage from "../trace/page";
import ConversationsPage from "./page";
import type { ConversationDetail } from "@/lib/api/types";
import { I18nProvider } from "@/lib/i18n";

const mocks = vi.hoisted(() => ({
  params: new URLSearchParams(),
  projectId: "project-1",
  list: vi.fn(),
  get: vi.fn(),
  exportCsv: vi.fn(),
  trace: vi.fn(),
  remove: vi.fn(),
  removeVisitor: vi.fn(),
  replace: vi.fn(),
}));

vi.mock("next/navigation", () => ({
  useSearchParams: () => mocks.params,
  useRouter: () => ({ replace: mocks.replace }),
}));
vi.mock("@/lib/project-context", () => ({
  useProjects: () => ({ current: { id: mocks.projectId }, loading: false }),
}));
vi.mock("@/lib/auth/context", () => ({
  useAuth: () => ({
    api: {
      conversations: {
        list: mocks.list, get: mocks.get, exportCsv: mocks.exportCsv,
        remove: mocks.remove, removeVisitor: mocks.removeVisitor,
      },
      messages: { trace: mocks.trace },
    },
  }),
}));

const startedAt = "2026-11-30T10:00:00Z";
const conversation: ConversationDetail = {
  id: "convo-1",
  project_id: "project-1",
  title: "Delivery question",
  channel: "widget",
  is_sandbox: false,
  visitor_id: null,
  locale: "en",
  started_at: startedAt,
  last_message_at: startedAt,
  message_count: 2,
  messages: [
    { id: "user-1", role: "user", content: "How long is delivery?" },
    { id: "assistant-1", role: "assistant", content: "Delivery takes two days." },
  ].map((message) => ({
    ...message,
    citations: {},
    confidence_score: null,
    feedback: null,
    prompt_tokens: 0,
    completion_tokens: 0,
    created_at: startedAt,
  })),
};

function renderPage(page: React.ReactNode) {
  window.localStorage.setItem("embaid.locale", "en");
  return render(<I18nProvider>{page}</I18nProvider>);
}

beforeEach(() => {
  vi.resetAllMocks();
  mocks.params = new URLSearchParams();
  mocks.projectId = "project-1";
  mocks.list.mockResolvedValue({ items: [conversation], total: 1, limit: 50, offset: 0 });
  mocks.get.mockResolvedValue(conversation);
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("conversation operations", () => {
  it("deletes a visitor's conversations after asking, and reads the list again", async () => {
    mocks.params = new URLSearchParams("id=convo-1&q=delivery");
    mocks.get.mockResolvedValue({ ...conversation, visitor_id: "users/42" });
    mocks.removeVisitor.mockRejectedValueOnce(new Error("Could not delete")).mockResolvedValue({ conversations: 2 });
    const confirm = vi.spyOn(window, "confirm").mockReturnValueOnce(false).mockReturnValue(true);
    renderPage(<ConversationsPage />);
    const button = await screen.findByRole("button", { name: "Delete all from this visitor" });

    fireEvent.click(button);
    expect(confirm.mock.calls[0]![0]).toContain("users/42");
    expect(mocks.removeVisitor).not.toHaveBeenCalled();

    fireEvent.click(button);
    expect(await screen.findByRole("alert")).toHaveTextContent("Could not delete");
    const reads = mocks.list.mock.calls.length;

    fireEvent.click(button);
    await waitFor(() => expect(mocks.replace).toHaveBeenCalledWith("/conversations?q=delivery"));
    expect(mocks.removeVisitor).toHaveBeenLastCalledWith("project-1", "users/42");
    await waitFor(() => expect(mocks.list.mock.calls.length).toBeGreaterThan(reads));
  });

  it("offers to delete one conversation when the visitor is unknown", async () => {
    mocks.params = new URLSearchParams("id=convo-1");
    mocks.remove.mockResolvedValue(undefined);
    vi.spyOn(window, "confirm").mockReturnValue(true);
    renderPage(<ConversationsPage />);
    fireEvent.click(await screen.findByRole("button", { name: "Delete conversation" }));
    await waitFor(() => expect(mocks.remove).toHaveBeenCalledWith("convo-1"));
    expect(screen.queryByRole("button", { name: "Delete all from this visitor" })).not.toBeInTheDocument();
  });

  it("shows what a visitor thought of an answer and that they stopped it", async () => {
    mocks.params = new URLSearchParams("id=convo-1");
    const [question, answer] = conversation.messages;
    mocks.get.mockResolvedValue({
      ...conversation,
      messages: [question, { ...answer, stopped: true, feedback: "down", feedback_reason: "outdated" }],
    });
    renderPage(<ConversationsPage />);

    expect(await screen.findByText("Negative · Out of date")).toBeInTheDocument();
    expect(screen.getByText("Stopped before it was complete")).toBeInTheDocument();
  });

  it("exports the applied search and links the matching conversation", async () => {
    mocks.exportCsv.mockRejectedValue(new Error("CSV request failed"));
    renderPage(<ConversationsPage />);

    fireEvent.change(screen.getByRole("searchbox"), { target: { value: "delivery & returns" } });
    expect(screen.getByRole("button", { name: "Export CSV" })).toBeDisabled();
    await waitFor(() => expect(mocks.list).toHaveBeenLastCalledWith(
      { project_id: "project-1", q: "delivery & returns" }, expect.any(AbortSignal),
    ));
    const detail = await screen.findByRole("link", { name: "Delivery question" });
    expect(detail).toHaveAttribute("href", "/conversations?id=convo-1&q=delivery+%26+returns");
    fireEvent.click(screen.getByRole("button", { name: "Export CSV" }));
    expect(mocks.exportCsv).toHaveBeenCalledWith({ project_id: "project-1", q: "delivery & returns" });
    expect(await screen.findByRole("alert")).toHaveTextContent("CSV request failed");
  });

  it("downloads the authenticated API's CSV without changing its spreadsheet-safe cells", async () => {
    const csv = "content\n'=SUM(A1:A4)\n";
    mocks.exportCsv.mockResolvedValue(csv);
    const makeUrl = vi.fn<(blob: Blob) => string>(() => "blob:download");
    vi.stubGlobal("URL", Object.assign(class extends URL {}, {
      createObjectURL: makeUrl,
      revokeObjectURL: vi.fn(),
    }));
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (this: HTMLAnchorElement) {
      expect(this.download).toBe("conversations-project-1.csv");
      expect(this.href).toBe("blob:download");
    });
    renderPage(<ConversationsPage />);

    await screen.findByRole("link", { name: "Delivery question" });
    fireEvent.click(screen.getByRole("button", { name: "Export CSV" }));

    await waitFor(() => expect(click).toHaveBeenCalledOnce());
    const blob = makeUrl.mock.calls[0]?.[0] as Blob | undefined;
    expect(blob?.type).toBe("text/csv;charset=utf-8");
    const content = await new Promise<string>((resolve) => {
      const reader = new FileReader();
      reader.onload = () => resolve(String(reader.result));
      reader.readAsText(blob!);
    });
    expect(content).toBe(csv);
  });

  it("shows the requested conversation with trace links only on assistant messages", async () => {
    mocks.params = new URLSearchParams("id=convo-1&q=delivery");
    renderPage(<ConversationsPage />);

    expect(await screen.findByText("How long is delivery?")).toBeVisible();
    expect(screen.getByText("Delivery takes two days.")).toBeVisible();
    expect(screen.getAllByRole("link", { name: "Trace" })).toHaveLength(1);
    expect(screen.getByRole("link", { name: "Trace" })).toHaveAttribute(
      "href", "/trace?message=assistant-1&conversation=convo-1&q=delivery",
    );
    expect(screen.getByRole("link", { name: "Back to conversations" })).toHaveAttribute(
      "href", "/conversations?q=delivery",
    );
  });

  it("does not render messages from a different project", async () => {
    mocks.params = new URLSearchParams("id=convo-1");
    mocks.get.mockResolvedValue({ ...conversation, project_id: "project-2" });
    renderPage(<ConversationsPage />);

    expect(await screen.findByText("This conversation is unavailable in the selected project.")).toBeVisible();
    expect(screen.queryByText("Delivery takes two days.")).not.toBeInTheDocument();
  });

  const validTrace = {
    conversation_id: "convo-1",
    trace: {
      original_query: "How long is delivery?", rewritten_query: null,
      vector_hits: [], lexical_hits: [], fused_hits: [], reranked_hits: [],
      confidence_score: null, confidence_threshold: null, answered: true,
      refusal_reason: null, timings_ms: {},
    },
  };

  it("uses the trace's source conversation for the return link", async () => {
    mocks.params = new URLSearchParams("message=assistant-1&conversation=wrong&q=delivery");
    mocks.trace.mockResolvedValue(validTrace);
    renderPage(<TracePage />);

    await waitFor(() => expect(screen.getByRole("link", { name: "Back to conversation" }))
      .toHaveAttribute("href", "/conversations?id=convo-1&q=delivery"));
    expect(mocks.get).toHaveBeenCalledWith("convo-1", expect.any(AbortSignal));
  });

  it("shows an unavailable state and preserves the return link when the trace is empty", async () => {
    mocks.params = new URLSearchParams("message=assistant-1&conversation=wrong&q=delivery");
    mocks.trace.mockResolvedValue({ ...validTrace, trace: {} });
    renderPage(<TracePage />);

    expect(await screen.findByText("No trace data found for this message.")).toBeVisible();
    expect(screen.getByRole("link", { name: "Back to conversation" })).toHaveAttribute(
      "href", "/conversations?id=convo-1&q=delivery",
    );
  });

  it("does not show the previous project's trace after switching projects", async () => {
    mocks.params = new URLSearchParams("message=assistant-1&conversation=convo-1");
    mocks.trace.mockResolvedValue(validTrace);
    const { rerender } = renderPage(<TracePage />);
    expect(await screen.findByText("How long is delivery?")).toBeVisible();

    mocks.projectId = "project-2";
    rerender(<I18nProvider><TracePage /></I18nProvider>);

    expect(await screen.findByText("No trace data found for this message.")).toBeVisible();
    expect(screen.queryByText("How long is delivery?")).not.toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Back to conversations" })).toHaveAttribute(
      "href", "/conversations",
    );
  });
});

it("lists numbered sources and the figures they lack", async () => {
  mocks.params = new URLSearchParams("id=convo-1");
  const [question, answer] = conversation.messages;
  mocks.get.mockResolvedValue({
    ...conversation,
    messages: [question, {
      ...answer,
      content: "Delivery takes three days, 150 dollars[1].",
      citations: {
        items: [
          { chunk_id: "a", document_id: "d", title: "Shipping", url: null, snippet: "120 dollars", page: 4, page_end: 5 },
          { chunk_id: "b", document_id: "e", title: "Terms", url: "javascript:alert(1)", snippet: "" },
        ],
        checks: [{ sentence: "Delivery takes three days, 150 dollars.", citations: [1], figures: ["150"] }],
      },
    }],
  });
  renderPage(<ConversationsPage />);

  expect(await screen.findByText("p. 4–5")).toBeInTheDocument();
  expect(screen.getByText(/150 not in \[1\]/)).toBeInTheDocument();
  // An address that is not a web page is never made clickable.
  expect(screen.queryByRole("link", { name: "Terms" })).not.toBeInTheDocument();
});
