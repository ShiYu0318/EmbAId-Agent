import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import QualityPage from "./page";
import type { QualityCase, QualityResult, QualityRun, QualityRunDetail } from "@/lib/api/types";
import { I18nProvider } from "@/lib/i18n";

const mocks = vi.hoisted(() => ({
  query: "",
  api: {
    documents: { list: vi.fn(), get: vi.fn() },
    quality: { cases: vi.fn(), addCase: vi.fn(), removeCase: vi.fn(), runs: vi.fn(), start: vi.fn(), run: vi.fn() },
  },
}));

vi.mock("next/navigation", () => ({ useSearchParams: () => new URLSearchParams(mocks.query) }));
vi.mock("@/lib/project-context", () => ({ useProjects: () => ({ current: { id: "project-1" }, loading: false }) }));
vi.mock("@/lib/auth/context", () => ({ useAuth: () => ({ api: mocks.api }) }));

const saved: QualityCase = {
  id: "case-1",
  project_id: "project-1",
  question: "What is the late fee?",
  expected: "answer",
  document_id: "doc-1",
  document_title: "Handbook",
  created_at: "2026-12-28T10:00:00Z",
};
const settings = { chat_model: "openai/a", confidence_threshold: 0.35, documents: 3 };
const run: QualityRun = {
  id: "run-2",
  project_id: "project-1",
  status: "done",
  error: null,
  settings,
  total: 2,
  passed: 1,
  created_at: "2026-12-28T11:00:00Z",
  updated_at: "2026-12-28T11:01:00Z",
};
const result: QualityResult = {
  case_id: "case-1",
  question: "What is the late fee?",
  expected: "answer",
  expected_title: "Handbook",
  passed: true,
  reason: null,
  answer: "5 dollars per day.",
  confidence: 0.9,
  sources: [{ document_id: "doc-1", title: "Handbook" }],
  duration_ms: 900,
  change: "same",
  previous_answer: "5 dollars.",
  previous_reason: null,
};
const detail: QualityRunDetail = {
  ...run,
  compared_with: { ...run, id: "run-1", settings: { ...settings, chat_model: "openai/b", documents: 2 } },
  results: [
    result,
    { ...result, case_id: "case-2", question: "When does it open?", passed: false, reason: "wrong_source", change: "broken" },
  ],
};

function renderPage() {
  window.localStorage.setItem("embaid.locale", "en");
  return render(
    <I18nProvider>
      <QualityPage />
    </I18nProvider>,
  );
}

beforeEach(() => {
  vi.resetAllMocks();
  vi.restoreAllMocks();
  mocks.query = "";
  mocks.api.documents.list.mockResolvedValue([{ id: "doc-1", title: "Handbook", project_id: "project-1" }]);
  mocks.api.quality.cases.mockResolvedValue([saved]);
  mocks.api.quality.runs.mockResolvedValue([run]);
  mocks.api.quality.run.mockResolvedValue(detail);
});

describe("QualityPage", () => {
  it("puts what got worse first and names the settings that changed", async () => {
    renderPage();

    expect(await screen.findByText("1 of 2 as expected")).toBeInTheDocument();
    const rows = screen.getAllByRole("listitem").filter((row) => row.className === "quality-result");
    expect(rows[0]).toHaveTextContent("When does it open?");
    expect(rows[0]).toHaveTextContent("Got worse");
    expect(rows[0]).toHaveTextContent("Did not cite “Handbook”");
    expect(rows[1]).toHaveTextContent("As expected");
    expect(screen.getByText(/Changed since then: chat model · number of documents/)).toBeInTheDocument();
  });

  it("shows the answers of both runs on request", async () => {
    renderPage();
    const [first] = await screen.findAllByRole("button", { name: "Show answers" });

    fireEvent.click(first!);

    expect(screen.getByText("5 dollars per day.")).toBeInTheDocument();
    expect(screen.getByText("5 dollars.")).toBeInTheDocument();
    expect(screen.getByText("Sources: Handbook")).toBeInTheDocument();
  });

  it("fills the form in from a conversation, also with a document outside the list", async () => {
    mocks.query = "question=Is+it+open%3F&document=doc-9";
    mocks.api.documents.get.mockResolvedValue({ id: "doc-9", title: "Opening hours", project_id: "project-1" });
    mocks.api.quality.addCase.mockResolvedValue(saved);
    renderPage();
    expect(await screen.findByRole("option", { name: "Opening hours" })).toBeInTheDocument();
    expect(screen.getByLabelText("Question")).toHaveValue("Is it open?");

    fireEvent.click(screen.getByRole("button", { name: "Add question" }));

    await waitFor(() =>
      expect(mocks.api.quality.addCase).toHaveBeenCalledWith("project-1", {
        question: "Is it open?",
        expected: "answer",
        document_id: "doc-9",
      }),
    );
    await waitFor(() => expect(screen.getByLabelText("Question")).toHaveValue(""));
  });

  it("asks for no source when a question should be declined", async () => {
    mocks.query = "question=Weather%3F&document=doc-1";
    mocks.api.quality.addCase.mockRejectedValue(new Error("this question is already in the test set"));
    renderPage();
    await screen.findByRole("option", { name: "Handbook" });

    fireEvent.change(screen.getByLabelText("Expected outcome"), { target: { value: "refuse" } });
    expect(screen.queryByLabelText("Source it must cite")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Add question" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("already in the test set");
    expect(mocks.api.quality.addCase).toHaveBeenCalledWith("project-1", expect.objectContaining({ document_id: null }));
    expect(screen.getByLabelText("Question")).toHaveValue("Weather?");
  });

  it("starts a run and shows its progress", async () => {
    const running = { ...run, id: "run-3", status: "running" as const, passed: 0 };
    mocks.api.quality.runs.mockResolvedValueOnce([]).mockResolvedValue([running]);
    mocks.api.quality.start.mockResolvedValue(running);
    mocks.api.quality.run.mockResolvedValue({ ...detail, ...running, results: [result] });
    renderPage();
    expect(await screen.findByText("No runs yet")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Run tests" }));

    expect(await screen.findByText("1 of 2 asked")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Running/ })).toBeDisabled();
  });

  it("says why a run stopped", async () => {
    mocks.api.quality.run.mockResolvedValue({ ...detail, status: "failed", error: "provider_unreachable", results: [] });
    renderPage();

    expect(within(await screen.findByRole("alert")).getByText(/provider_unreachable/)).toBeInTheDocument();
  });
});
