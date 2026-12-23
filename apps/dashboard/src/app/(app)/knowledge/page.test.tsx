import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { ReactNode } from "react";
import { expect, it, vi } from "vitest";

import { I18nProvider } from "@/lib/i18n";
import KnowledgePage from "./page";

const api = {
  sources: {
    list: async () => [
      { id: "first", type: "url_crawl", config: { url: "https://example.com/support?token=private" }, status: "ready", created_at: "2026-12-06" },
      { id: "second", type: "url_crawl", config: { url: "https://example.com/docs" }, status: "ready", created_at: "2026-12-06" },
    ],
    update: vi.fn(async () => ({})),
  },
  documents: { list: async () => [] },
  tags: { list: async () => [] },
};

vi.mock("@/lib/auth/context", () => ({ useAuth: () => ({ api }) }));
vi.mock("@/components/page", () => ({
  PageHeader: () => null,
  RequireProject: ({ children }: { children: (id: string) => ReactNode }) => children("test"),
}));

it("identifies source rows by their start addresses and names the documents table", async () => {
  window.localStorage.setItem("embaid.locale", "en");
  render(<I18nProvider><KnowledgePage /></I18nProvider>);

  const region = await screen.findByRole("table", { name: "Documents" });
  expect(within(region).getByRole("rowheader", { name: /example\.com\s*\/support/ })).toBeInTheDocument();
  expect(within(region).getByRole("rowheader", { name: /example\.com\s*\/docs/ })).toBeInTheDocument();
  expect(within(region).queryByText(/token=private/)).not.toBeInTheDocument();
});

it("sets how often a website is read again", async () => {
  window.localStorage.setItem("embaid.locale", "en");
  render(<I18nProvider><KnowledgePage /></I18nProvider>);

  const select = await screen.findByRole("combobox", { name: /Schedule.*example\.com\/docs/ });
  expect(select).toHaveValue("");
  fireEvent.change(select, { target: { value: "weekly" } });
  await waitFor(() => expect(api.sources.update).toHaveBeenCalledWith("second", { schedule: "weekly" }));
});
