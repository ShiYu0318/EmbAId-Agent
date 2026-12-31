import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import ContactRequestsPage from "./page";
import type { ContactRequest } from "@/lib/api/types";
import { I18nProvider } from "@/lib/i18n";

const api = vi.hoisted(() => ({ list: vi.fn(), setStatus: vi.fn(), remove: vi.fn() }));

vi.mock("@/lib/project-context", () => ({
  useProjects: () => ({ current: { id: "project-1" }, loading: false }),
}));
vi.mock("@/lib/auth/context", () => ({ useAuth: () => ({ api: { contactRequests: api } }) }));

const request: ContactRequest = {
  id: "contact-1",
  project_id: "project-1",
  conversation_id: "conv-1",
  message_id: "msg-1",
  channel: "widget",
  question_text: "Can I change my address?",
  contact: "visitor@example.com",
  note: "Before Friday",
  status: "open",
  created_at: "2026-12-28T10:00:00Z",
  updated_at: "2026-12-28T10:00:00Z",
};
const page = (items: ContactRequest[], total = items.length) => ({ items, total, limit: 20, offset: 0 });

function renderPage() {
  window.localStorage.setItem("embaid.locale", "en");
  return render(
    <I18nProvider>
      <ContactRequestsPage />
    </I18nProvider>,
  );
}

beforeEach(() => {
  vi.resetAllMocks();
  vi.restoreAllMocks();
  api.list.mockResolvedValue(page([request]));
});

describe("ContactRequestsPage", () => {
  it("shows who is waiting, about what, and how to reach them", async () => {
    renderPage();

    expect(await screen.findByText("Can I change my address?")).toBeInTheDocument();
    expect(api.list).toHaveBeenCalledWith("project-1", { status: "open", limit: 20, offset: 0 });
    expect(screen.getByRole("link", { name: "visitor@example.com" })).toHaveAttribute("href", "mailto:visitor@example.com");
    expect(screen.getByText("Before Friday")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "View conversation" })).toHaveAttribute("href", "/conversations?id=conv-1");
  });

  it("does not turn other contact details into a link", async () => {
    api.list.mockResolvedValue(page([{ ...request, contact: "javascript:alert(1)@x" }]));
    renderPage();

    expect(await screen.findByText("javascript:alert(1)@x")).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: /javascript/ })).not.toBeInTheDocument();
  });

  it("takes a handled request off the waiting list", async () => {
    api.list.mockResolvedValueOnce(page([request])).mockResolvedValue(page([]));
    api.setStatus.mockResolvedValue({ ...request, status: "handled" });
    renderPage();

    fireEvent.click(await screen.findByRole("button", { name: "Mark as handled" }));

    expect(await screen.findByText("Nobody is waiting for a reply.")).toBeInTheDocument();
    expect(api.setStatus).toHaveBeenCalledWith("contact-1", "handled");
  });

  it("deletes only after confirming", async () => {
    const confirm = vi.spyOn(window, "confirm").mockReturnValueOnce(false).mockReturnValueOnce(true);
    api.remove.mockResolvedValue(undefined);
    renderPage();
    const remove = await screen.findByRole("button", { name: "Delete" });

    fireEvent.click(remove);
    expect(api.remove).not.toHaveBeenCalled();
    fireEvent.click(remove);

    await waitFor(() => expect(api.remove).toHaveBeenCalledWith("contact-1"));
    expect(confirm).toHaveBeenCalledTimes(2);
  });

  it("says why a change failed and keeps the request", async () => {
    api.setStatus.mockRejectedValue(new Error("network down"));
    renderPage();

    fireEvent.click(await screen.findByRole("button", { name: "Mark as handled" }));

    expect(await screen.findByRole("alert")).toBeInTheDocument();
    expect(screen.getByText("Can I change my address?")).toBeInTheDocument();
  });

  it("goes back a page when the last request on it is handled", async () => {
    api.list.mockImplementation(async (_id: string, query: { offset: number }) => page([{ ...request, id: `c-${query.offset}` }], 21));
    api.setStatus.mockResolvedValue(request);
    renderPage();
    fireEvent.click(await screen.findByRole("button", { name: "Next" }));
    expect(await screen.findByText("21–21 of 21")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Mark as handled" }));

    await waitFor(() => expect(api.list).toHaveBeenLastCalledWith("project-1", { status: "open", limit: 20, offset: 0 }));
  });
});
