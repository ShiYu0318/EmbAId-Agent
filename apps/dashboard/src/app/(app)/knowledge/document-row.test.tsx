import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { I18nProvider } from "@/lib/i18n";
import KnowledgePage from "./page";

const remove = vi.fn();
const api = {
  sources: { list: async () => [] },
  documents: {
    list: async () => [
      {
        id: "doc-1",
        project_id: "test",
        source_id: null,
        title: "Bus routes",
        url: null,
        status: "ready",
        error: null,
        enabled: true,
        chunk_count: 1,
        token_count: 20,
        is_stale: false,
        last_verified_at: null,
        created_at: "2026-12-17T10:00:00Z",
        tags: [],
      },
    ],
    remove,
  },
  tags: { list: async () => [] },
};

vi.mock("@/lib/auth/context", () => ({ useAuth: () => ({ api }) }));
vi.mock("@/components/page", () => ({
  PageHeader: () => null,
  RequireProject: ({ children }: { children: (id: string) => ReactNode }) => children("test"),
}));

beforeEach(() => {
  remove.mockReset().mockResolvedValue(undefined);
  window.localStorage.setItem("embaid.locale", "en");
});
afterEach(() => vi.restoreAllMocks());

async function clickDelete() {
  render(<I18nProvider><KnowledgePage /></I18nProvider>);
  await screen.findByText("Bus routes");
  fireEvent.click(screen.getByRole("button", { name: "Delete: Bus routes" }));
}

it("asks before deleting a document and keeps it when the answer is no", async () => {
  const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);

  await clickDelete();

  expect(confirm).toHaveBeenCalledWith(expect.stringContaining("Bus routes"));
  expect(remove).not.toHaveBeenCalled();
});

it("deletes the document once confirmed", async () => {
  vi.spyOn(window, "confirm").mockReturnValue(true);

  await clickDelete();

  await waitFor(() => expect(remove).toHaveBeenCalledWith("doc-1"));
});

it("names each row control after the document it acts on", async () => {
  render(<I18nProvider><KnowledgePage /></I18nProvider>);
  await screen.findByText("Bus routes");

  const toggle = screen.getByRole("switch", { name: "Enable “Bus routes”" });
  expect(toggle).toHaveAttribute("aria-checked", "true");
  for (const action of ["Manage document tags", "View content", "Rename", "Delete"]) {
    expect(screen.getByRole("button", { name: `${action}: Bus routes` })).toBeVisible();
  }
});
