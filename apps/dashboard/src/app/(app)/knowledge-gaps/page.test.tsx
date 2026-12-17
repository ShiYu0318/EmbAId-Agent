import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import KnowledgeGapsPage from "./page";
import type { KnowledgeGap } from "@/lib/api/types";
import { I18nProvider } from "@/lib/i18n";

const mocks = vi.hoisted(() => ({
  list: vi.fn(),
  draft: vi.fn(),
  approve: vi.fn(),
  dismiss: vi.fn(),
}));

vi.mock("@/lib/project-context", () => ({
  useProjects: () => ({ current: { id: "project-1" }, loading: false }),
}));
vi.mock("@/lib/auth/context", () => ({
  useAuth: () => ({
    api: {
      knowledgeGaps: { list: mocks.list, draft: mocks.draft, approve: mocks.approve, dismiss: mocks.dismiss },
    },
  }),
}));

const gap: KnowledgeGap = {
  id: "gap-1",
  project_id: "project-1",
  question_text: "How do I get to campus by bus?",
  occurrence_count: 2,
  draft_answer: null,
  status: "open",
  created_at: "2026-12-17T10:00:00Z",
  updated_at: "2026-12-17T10:00:00Z",
};

function renderPage() {
  window.localStorage.setItem("embaid.locale", "en");
  return render(
    <I18nProvider>
      <KnowledgeGapsPage />
    </I18nProvider>,
  );
}

beforeEach(() => {
  vi.resetAllMocks();
  mocks.list.mockResolvedValue([gap]);
});

describe("KnowledgeGapsPage", () => {
  it("holds approval while the draft still has a blank to fill in", async () => {
    mocks.draft.mockResolvedValue({ id: "gap-1", status: "draft_ready", draft_answer: "[To fill in: the bus route]" });
    renderPage();

    fireEvent.click(await screen.findByRole("button", { name: "Generate draft" }));

    const approve = await screen.findByRole("button", { name: "Approve & publish" });
    await waitFor(() => expect(approve).toBeDisabled());
    expect(screen.getByText(/Fill in every \[To fill in\] blank/)).toBeInTheDocument();

    fireEvent.change(screen.getByRole("textbox"), { target: { value: "Take bus 132 from Zhongli Station." } });
    expect(approve).toBeEnabled();
  });

  it("says why approving failed instead of doing nothing", async () => {
    mocks.list.mockResolvedValue([{ ...gap, draft_answer: "Take bus 132.", status: "draft_ready" }]);
    mocks.approve.mockRejectedValue(new Error("network down"));
    renderPage();

    fireEvent.click(await screen.findByRole("button", { name: "Approve & publish" }));

    expect(await screen.findByRole("alert")).toBeInTheDocument();
  });

  it("shows a published answer without the actions that would publish it again", async () => {
    mocks.list.mockResolvedValue([{ ...gap, status: "resolved", draft_answer: "Take bus 132." }]);
    renderPage();

    expect(await screen.findByText("Take bus 132.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Approve & publish" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Regenerate" })).not.toBeInTheDocument();
    expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
  });
});
