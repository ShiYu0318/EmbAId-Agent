import { act, fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import SettingsPage from "./page";
import type { Project } from "@/lib/api/types";
import { I18nProvider } from "@/lib/i18n";
import { ProjectProvider } from "@/lib/project-context";
import { DEFAULT_WIDGET_CONFIG } from "@/lib/widget-config";

const auth = vi.hoisted(() => ({
  user: { id: "user-1" },
  api: { projects: { list: vi.fn(), update: vi.fn() } },
}));

vi.mock("@/lib/auth/context", () => ({ useAuth: () => auth }));
vi.mock("@/lib/providers", async (importOriginal) => ({
  ...await importOriginal<Record<string, unknown>>(),
  useApiHealth: () => null,
}));

const project: Project = {
  id: "proj-1",
  name: "Old name",
  org_id: "org-1",
  template: null,
  chat_provider: "openai",
  embedding_provider: "openai",
  chat_model: "gpt-test",
  embedding_model: "embed-test",
  default_locale: "en",
  confidence_threshold: 0.35,
  staleness_days: 90,
  system_prompt: null,
  widget_config: {
    ...DEFAULT_WIDGET_CONFIG,
    greeting: "", suggested_questions: [], bot_name: "", bot_avatar_url: null,
    persona: "", accent_color: "#0033ff", theme: "auto", position: "bottom-right",
  },
  created_at: "2026-11-30T10:00:00Z",
};

function renderSettings() {
  window.localStorage.setItem("embaid.locale", "en");
  render(<I18nProvider><ProjectProvider><SettingsPage /></ProjectProvider></I18nProvider>);
}

beforeEach(() => {
  vi.resetAllMocks();
  window.localStorage.removeItem("embaid.project");
  auth.api.projects.list.mockResolvedValue([project]);
});

describe("general settings", () => {
  it("keeps confirmation and the project form mounted after updating", async () => {
    auth.api.projects.update.mockResolvedValue({ ...project, name: "New name" });
    renderSettings();
    const name = await screen.findByDisplayValue("Old name");
    fireEvent.change(name, { target: { value: "New name" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByText("Saved")).toBeVisible();
    expect(screen.getByRole("status")).toHaveTextContent("Saved");
    expect(screen.getByDisplayValue("New name")).toBe(name);
    expect(auth.api.projects.list).toHaveBeenCalledTimes(1);
  });

  it("removes confirmation when the user makes another change", async () => {
    auth.api.projects.update.mockResolvedValue({ ...project, name: "Saved name" });
    renderSettings();

    const name = await screen.findByDisplayValue("Old name");
    fireEvent.change(name, { target: { value: "Saved name" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByText("Saved")).toBeVisible();

    fireEvent.change(name, { target: { value: "New draft" } });
    expect(screen.queryByText("Saved")).not.toBeInTheDocument();
  });

  it("does not confirm a newer draft while saving the previously submitted values", async () => {
    let finish!: (updated: Project) => void;
    auth.api.projects.update.mockReturnValue(new Promise<Project>((resolve) => { finish = resolve; }));
    renderSettings();

    const name = await screen.findByDisplayValue("Old name");
    fireEvent.change(name, { target: { value: "Submitted name" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    fireEvent.change(name, { target: { value: "New draft" } });
    await act(async () => finish({ ...project, name: "Submitted name" }));

    expect(screen.getByDisplayValue("New draft")).toBeVisible();
    expect(screen.queryByText("Saved")).not.toBeInTheDocument();
  });

  it("announces failures and preserves the edited value for retry", async () => {
    auth.api.projects.update.mockRejectedValue(new Error("Update refused"));
    renderSettings();
    fireEvent.change(await screen.findByDisplayValue("Old name"), { target: { value: "New name" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Update refused");
    expect(screen.getByDisplayValue("New name")).toBeVisible();
    expect(screen.getByRole("button", { name: "Save" })).toBeEnabled();
  });
});
