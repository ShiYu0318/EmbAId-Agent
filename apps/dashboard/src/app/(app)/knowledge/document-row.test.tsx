import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { I18nProvider } from "@/lib/i18n";
import KnowledgePage from "./page";

const remove = vi.fn();
const update = vi.fn();
let extra: Record<string, unknown> = {};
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
        ...extra,
      },
    ],
    remove,
    update,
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
  update.mockReset().mockResolvedValue(undefined);
  extra = {};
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
  for (const action of ["Manage document tags", "View content", "Edit", "Delete"]) {
    expect(screen.getByRole("button", { name: `${action}: Bus routes` })).toBeVisible();
  }
});

async function openEditor() {
  render(<I18nProvider><KnowledgePage /></I18nProvider>);
  await screen.findByText("Bus routes");
  fireEvent.click(screen.getByRole("button", { name: "Edit: Bus routes" }));
}

it("sets the days a document is valid, both included", async () => {
  update.mockRejectedValueOnce(new Error("Could not save"));
  await openEditor();
  fireEvent.change(screen.getByLabelText(/Valid from/), { target: { value: "2027-02-01" } });
  fireEvent.change(screen.getByLabelText(/Valid through/), { target: { value: "2027-01-31" } });
  expect(screen.getByText("The last day is before the first.")).toBeVisible();
  expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();

  fireEvent.change(screen.getByLabelText(/Valid through/), { target: { value: "2027-02-28" } });
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Could not save");
  fireEvent.click(screen.getByRole("button", { name: "Save" }));

  await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
  expect(update).toHaveBeenLastCalledWith("doc-1", {
    title: "Bus routes",
    valid_from: new Date(2027, 1, 1).toISOString(),
    valid_until: new Date(2027, 2, 1).toISOString(),
  });
});

it("leaves a period alone that was not touched, and says when it is over", async () => {
  extra = { valid_from: null, valid_until: "2026-01-01T10:30:00Z", in_effect: false };
  await openEditor();
  expect(screen.getByText("No longer valid")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  await waitFor(() => expect(update).toHaveBeenCalledWith("doc-1", { title: "Bus routes" }));
});
