import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import SettingsPage from "./page";
import type { Webhook, WebhookDelivery } from "@/lib/api/types";
import { I18nProvider } from "@/lib/i18n";

const auth = vi.hoisted(() => ({
  api: {
    webhooks: { list: vi.fn(), test: vi.fn(), deliveries: vi.fn() },
  },
}));

vi.mock("@/lib/auth/context", () => ({ useAuth: () => auth }));
vi.mock("@/lib/project-context", () => ({
  useProjects: () => ({ current: { id: "project-1" }, loading: false }),
}));
vi.mock("@/lib/providers", async (importOriginal) => ({
  ...await importOriginal<Record<string, unknown>>(),
  useApiHealth: () => null,
}));

const createdAt = "2026-11-30T10:00:00Z";
const hooks: Webhook[] = ["one", "two"].map((id) => ({
  id,
  project_id: "project-1",
  url: "https://" + id + ".example.org/webhook",
  subscribed_events: ["document.indexed"],
  active: true,
  created_at: createdAt,
}));
const sent: WebhookDelivery = {
  id: "delivery-1",
  endpoint_id: "one",
  event: "webhook.test",
  status_code: 200,
  attempts: 1,
  error: null,
  created_at: createdAt,
};

async function renderWebhooks() {
  window.localStorage.setItem("embaid.locale", "en");
  window.history.replaceState(null, "", "/settings#webhooks");
  render(<I18nProvider><SettingsPage /></I18nProvider>);
  const first = await screen.findByRole("row", { name: /one\.example\.org/i });
  const second = screen.getByRole("row", { name: /two\.example\.org/ });
  return { first, second };
}

beforeEach(() => {
  vi.resetAllMocks();
  auth.api.webhooks.list.mockResolvedValue(hooks);
  auth.api.webhooks.deliveries.mockResolvedValue([]);
});

describe("webhook delivery operations", () => {
  it("shows the test's actual HTTP result and displays only that endpoint's history", async () => {
    auth.api.webhooks.test.mockResolvedValue(sent);
    auth.api.webhooks.deliveries.mockResolvedValue([
      sent,
      { ...sent, id: "older", event: "document.indexed", status_code: 503, attempts: 3, error: "secret-token" },
    ]);
    const { first, second } = await renderWebhooks();

    expect(auth.api.webhooks.deliveries).not.toHaveBeenCalled();
    fireEvent.click(within(first).getByRole("button", { name: "Send test" }));
    await waitFor(() => expect(within(first).getByRole("status")).toHaveTextContent("Test delivered (HTTP 200)."));
    expect(within(second).getByRole("status")).toBeEmptyDOMElement();
    const history = await screen.findByRole("table", { name: /Delivery history for https:\/\/one\.example\.org/ });
    expect(within(history).getByText("503")).toBeVisible();
    expect(within(history).getByText("Failed")).toBeVisible();
    expect(screen.queryByText("secret-token")).not.toBeInTheDocument();
    expect(auth.api.webhooks.deliveries).not.toHaveBeenCalledWith("two", expect.anything());
  });

  it("reports a rejected test request and restores the button", async () => {
    auth.api.webhooks.test.mockRejectedValue(new Error("private request details"));
    const { first } = await renderWebhooks();
    fireEvent.click(within(first).getByRole("button", { name: "Send test" }));

    expect(await within(first).findByRole("alert")).toHaveTextContent("Couldn't send the test event.");
    expect(screen.queryByText("private request details")).not.toBeInTheDocument();
    expect(within(first).getByRole("button", { name: "Send test" })).toBeEnabled();
  });

  it("distinguishes a delivered test from an HTTP failure returned by the receiver", async () => {
    auth.api.webhooks.test.mockResolvedValue({
      ...sent, status_code: 503, attempts: 3, error: "secret receiver diagnostics",
    });
    const { first } = await renderWebhooks();
    fireEvent.click(within(first).getByRole("button", { name: "Send test" }));

    await waitFor(() => expect(within(first).getByRole("status")).toHaveTextContent(
      "Test delivery failed (HTTP 503).",
    ));
    expect(screen.queryByText("secret receiver diagnostics")).not.toBeInTheDocument();
  });

  it("updates a queued test using the same delivery ID in refreshed history", async () => {
    auth.api.webhooks.test.mockResolvedValue({ ...sent, status_code: null, attempts: 0 });
    const { first } = await renderWebhooks();
    fireEvent.click(within(first).getByRole("button", { name: "Send test" }));
    await waitFor(() => expect(within(first).getByRole("status")).toHaveTextContent("Test queued."));
    auth.api.webhooks.deliveries.mockResolvedValue([sent]);
    fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
    await waitFor(() => expect(within(first).getByRole("status")).toHaveTextContent("Test delivered (HTTP 200)."));

    fireEvent.click(within(first).getByRole("button", { name: "Deliveries" }));
    expect(screen.queryByRole("table", { name: /delivery history/i })).not.toBeInTheDocument();
    expect(within(first).getByRole("status")).toHaveTextContent("Test delivered (HTTP 200).");
  });
});
