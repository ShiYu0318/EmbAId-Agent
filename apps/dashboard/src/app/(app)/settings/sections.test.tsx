import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import SettingsPage from "./page";
import { passwordProblem } from "./account-sections";
import { thresholdMeaning } from "./project-sections";
import type { Project } from "@/lib/api/types";
import { I18nProvider } from "@/lib/i18n";
import { ProjectProvider } from "@/lib/project-context";
import { DEFAULT_WIDGET_CONFIG } from "@/lib/widget-config";

const auth = vi.hoisted(() => ({
  user: { id: "user-1", email: "a@example.com", display_name: "Ada", has_password: true },
  updateUser: vi.fn(),
  api: {
    projects: { list: vi.fn(), update: vi.fn(), remove: vi.fn(), templates: vi.fn() },
    usage: { get: vi.fn() },
    auth: { updateMe: vi.fn(), changePassword: vi.fn() },
  },
}));

const router = vi.hoisted(() => ({ replace: vi.fn(), push: vi.fn() }));

vi.mock("@/lib/auth/context", () => ({ useAuth: () => auth }));
vi.mock("next/navigation", () => ({ useRouter: () => router }));
vi.mock("@/lib/providers", async (importOriginal) => ({
  ...await importOriginal<Record<string, unknown>>(),
  useApiHealth: () => null,
}));

const project: Project = {
  id: "proj-1",
  name: "Docs bot",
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
  retrieval_candidates: null,
  retrieval_top_k: 6,
  rerank_min_score: null,
  retrieval_defaults: { candidates: 30, top_k: 5, rerank_min_score: 0.05 },
  widget_config: {
    ...DEFAULT_WIDGET_CONFIG,
    greeting: "", suggested_questions: [], bot_name: "", bot_avatar_url: null,
    persona: "", accent_color: "#0033ff", theme: "auto", position: "bottom-right",
  },
  created_at: "2026-11-30T10:00:00Z",
};

function renderAt(hash: string) {
  window.localStorage.setItem("embaid.locale", "en");
  window.history.replaceState(null, "", `/settings#${hash}`);
  render(<I18nProvider><ProjectProvider><SettingsPage /></ProjectProvider></I18nProvider>);
}

beforeEach(() => {
  vi.resetAllMocks();
  window.localStorage.removeItem("embaid.project");
  auth.api.projects.list.mockResolvedValue([project]);
  auth.api.projects.templates.mockResolvedValue([]);
});

describe("settings helpers", () => {
  it("describes what a threshold does", () => {
    expect(thresholdMeaning(0.1)).toBe("lenient");
    expect(thresholdMeaning(0.35)).toBe("balanced");
    expect(thresholdMeaning(0.8)).toBe("strict");
  });

  it("checks a new password", () => {
    expect(passwordProblem("short", "short")).toBe("short");
    expect(passwordProblem("long enough pw", "long enough px")).toBe("mismatch");
    expect(passwordProblem("long enough pw", "long enough pw")).toBeNull();
  });
});

describe("settings navigation", () => {
  it("opens the section named in the hash and switches on click", async () => {
    renderAt("retrieval");
    expect(await screen.findByRole("heading", { name: "Retrieval" })).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: "Profile" }));
    expect(screen.getByRole("heading", { name: "Profile" })).toBeVisible();
    expect(window.location.hash).toBe("#profile");
  });
});

describe("data and usage settings", () => {
  const usage = {
    month: "2026-12", prompt_tokens: 900, completion_tokens: 300, monthly_token_limit: null,
    limit_reached: false, resets_at: "2027-01-01T00:00:00Z",
  };

  it("asks before a period that deletes conversations is saved", async () => {
    auth.api.usage.get.mockResolvedValue(usage);
    auth.api.projects.update.mockResolvedValue({ ...project, conversation_retention_days: 30 });
    const confirm = vi.spyOn(window, "confirm").mockReturnValueOnce(false).mockReturnValue(true);
    renderAt("data");
    expect(await screen.findByText(/1,200 tokens used this month/)).toBeVisible();

    fireEvent.change(screen.getByLabelText(/Keep conversations for/), { target: { value: "30" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(confirm.mock.calls[0]![0]).toContain("last 30 days");
    expect(auth.api.projects.update).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(auth.api.projects.update).toHaveBeenCalledWith("proj-1", {
      conversation_retention_days: 30,
      monthly_token_limit: null,
    }));
  });

  it("clears a limit without asking and refuses anything but whole numbers", async () => {
    auth.api.projects.list.mockResolvedValue([
      { ...project, conversation_retention_days: 30, monthly_token_limit: 1000 },
    ]);
    auth.api.usage.get.mockResolvedValue({ ...usage, monthly_token_limit: 1000, limit_reached: true });
    auth.api.projects.update.mockResolvedValue(project);
    const confirm = vi.spyOn(window, "confirm");
    renderAt("data");
    expect(await screen.findByText(/Limit reached/)).toBeVisible();

    const limit = screen.getByLabelText(/Tokens per month/);
    fireEvent.change(limit, { target: { value: "1.5" } });
    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
    expect(screen.getByText(/Enter whole numbers/)).toBeVisible();

    fireEvent.change(limit, { target: { value: "" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(auth.api.projects.update).toHaveBeenCalledWith("proj-1", {
      conversation_retention_days: 30,
      monthly_token_limit: null,
    }));
    expect(confirm).not.toHaveBeenCalled();
  });
});

describe("retrieval settings", () => {
  it("shows server defaults and sends cleared fields as null", async () => {
    auth.api.projects.update.mockResolvedValue({ ...project, retrieval_top_k: null });
    renderAt("retrieval");
    expect(await screen.findByPlaceholderText("Default 30")).toHaveValue(null);
    const topK = screen.getByDisplayValue("6");
    fireEvent.change(topK, { target: { value: "" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(auth.api.projects.update).toHaveBeenCalledWith("proj-1", {
      retrieval_candidates: null,
      retrieval_top_k: null,
      rerank_min_score: null,
    });
  });

  it("refuses values outside the allowed range", async () => {
    renderAt("retrieval");
    fireEvent.change(await screen.findByDisplayValue("6"), { target: { value: "40" } });
    expect(screen.getByText("A value is outside its allowed range.")).toBeVisible();
    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
  });
});

describe("deleting a project", () => {
  it("needs the project name typed before deleting", async () => {
    renderAt("danger");
    const button = await screen.findByRole("button", { name: "Delete project" });
    expect(button).toBeDisabled();
    fireEvent.change(screen.getByLabelText(/Type the project name/), { target: { value: "Docs" } });
    expect(button).toBeDisabled();
    fireEvent.change(screen.getByLabelText(/Type the project name/), { target: { value: "Docs bot" } });
    expect(button).toBeEnabled();
  });

  it("goes back to the project list once the project is gone", async () => {
    auth.api.projects.remove.mockResolvedValue(undefined);
    renderAt("danger");
    const button = await screen.findByRole("button", { name: "Delete project" });
    fireEvent.change(screen.getByLabelText(/Type the project name/), { target: { value: "Docs bot" } });
    fireEvent.click(button);
    await waitFor(() => expect(router.replace).toHaveBeenCalledWith("/projects"));
    expect(auth.api.projects.remove).toHaveBeenCalledWith("proj-1");
  });
});
