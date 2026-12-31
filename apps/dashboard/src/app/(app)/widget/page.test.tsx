import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import WidgetPage from "./page";

// The studio loads the project, its config and the drafts in turn: slow CI runners need more than the default second.
const wait = { timeout: 5000 };
import type { Project, WidgetConfig } from "@/lib/api/types";
import { I18nProvider } from "@/lib/i18n";
import { ProjectProvider } from "@/lib/project-context";
import { DEFAULT_WIDGET_CONFIG } from "@/lib/widget-config";

const auth = vi.hoisted(() => ({
  user: { id: "user-1" },
  api: {
    projects: {
      list: vi.fn(),
      templates: vi.fn(),
      getWidgetConfig: vi.fn(),
      generatedQuestions: vi.fn(),
      regenerateQuestions: vi.fn(),
      putWidgetConfig: vi.fn(),
    },
  },
}));

vi.mock("@/lib/auth/context", () => ({ useAuth: () => auth }));
vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn() }) }));
vi.mock("@/components/live-widget", () => ({
  useChatWidget: () => undefined,
  previewTransport: () => undefined,
  toEmbedConfig: () => ({}),
}));

const config: WidgetConfig = {
  ...DEFAULT_WIDGET_CONFIG,
  greeting: "",
  suggested_questions: ["系辦在哪裡？"],
  bot_name: "",
  bot_avatar_url: null,
  persona: "",
  accent_color: "#0033ff",
  theme: "auto",
  position: "bottom-right",
};

const project: Project = {
  id: "proj-1",
  name: "CSIE",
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
  widget_config: config,
  created_at: "2026-11-30T10:00:00Z",
};

function renderStudio() {
  window.localStorage.setItem("embaid.locale", "en");
  render(<I18nProvider><ProjectProvider><WidgetPage /></ProjectProvider></I18nProvider>);
}

beforeEach(() => {
  vi.resetAllMocks();
  window.localStorage.removeItem("embaid.project");
  auth.api.projects.list.mockResolvedValue([project]);
  auth.api.projects.templates.mockResolvedValue([]);
  auth.api.projects.getWidgetConfig.mockResolvedValue(config);
});

const template = {
  key: "shop",
  name: "Online shop",
  description: "",
  system_prompt: "You help shoppers.",
  greeting: "Hi!",
  suggested_questions: ["How do I return an item?"],
  bot_name: "Shopbot",
  persona: "Friendly",
};

async function applyShopTemplate() {
  auth.api.projects.generatedQuestions.mockResolvedValue({ questions: [], generated_at: null });
  auth.api.projects.templates.mockResolvedValue([template]);
  renderStudio();
  const picker = await screen.findByRole("combobox", { name: /Persona template/ }, wait);
  await screen.findByRole("option", { name: "Online shop" }, wait);
  fireEvent.change(picker, { target: { value: "shop" } });
  fireEvent.click(await screen.findByRole("button", { name: "Overwrite" }, wait));
}

describe("persona templates", { timeout: 20000 }, () => {
  it("keep the starter questions already written", async () => {
    await applyShopTemplate();

    expect(await screen.findByDisplayValue("Shopbot", {}, wait)).toBeVisible();
    expect(screen.getByDisplayValue("系辦在哪裡？")).toBeVisible();
    expect(screen.queryByDisplayValue("How do I return an item?")).toBeNull();
  });

  it("fill starter questions when there are none", async () => {
    auth.api.projects.getWidgetConfig.mockResolvedValue({ ...config, suggested_questions: [] });
    auth.api.projects.list.mockResolvedValue([
      { ...project, widget_config: { ...config, suggested_questions: [] } },
    ]);
    await applyShopTemplate();

    expect(await screen.findByDisplayValue("How do I return an item?", {}, wait)).toBeVisible();
  });
});

// Each wait below may take up to 5s on a slow runner, so the test needs more than the 5s default.
describe("suggestions written from the website", { timeout: 20000 }, () => {
  it("offers drafts not yet in the list and adds a tapped one", async () => {
    auth.api.projects.generatedQuestions.mockResolvedValue({
      questions: ["系辦在哪裡？", "學位考試何時截止？"],
      generated_at: "2026-12-16T10:00:00Z",
    });
    renderStudio();

    const add = await screen.findByRole("button", {
      name: "Add suggested question: 學位考試何時截止？",
    }, wait);
    // A draft already in the list is not offered again.
    expect(screen.queryByRole("button", { name: "Add suggested question: 系辦在哪裡？" })).toBeNull();

    fireEvent.click(add);

    expect(screen.getByDisplayValue("學位考試何時截止？")).toBeVisible();
    expect(screen.getByText("Every suggestion is already in the list.")).toBeVisible();
  });

  it("writes drafts on request when there are none yet", async () => {
    // The first load answers only after the new drafts arrive: it must not wipe them out.
    let answerFirstLoad: (value: { questions: string[]; generated_at: null }) => void = () => undefined;
    auth.api.projects.generatedQuestions.mockReturnValue(
      new Promise((resolve) => {
        answerFirstLoad = resolve;
      }),
    );
    auth.api.projects.regenerateQuestions.mockResolvedValue({
      questions: ["獎學金怎麼申請？"],
      generated_at: "2026-12-16T10:00:00Z",
    });
    renderStudio();

    const section = (await screen.findByText("Suggestions from your website", {}, wait)).closest("section")!;
    fireEvent.click(within(section).getByRole("button", { name: "Write suggestions" }));

    await screen.findByRole("button", { name: "Add suggested question: 獎學金怎麼申請？" }, wait);
    await act(async () => answerFirstLoad({ questions: [], generated_at: null }));

    expect(screen.getByRole("button", { name: "Add suggested question: 獎學金怎麼申請？" })).toBeVisible();
    expect(auth.api.projects.regenerateQuestions).toHaveBeenCalledWith("proj-1");
  });
});

describe("studio layout", { timeout: 20000 }, () => {
  it("tracks unsaved changes across tabs and discards them", async () => {
    auth.api.projects.generatedQuestions.mockResolvedValue({ questions: [], generated_at: null });
    renderStudio();

    const save = await screen.findByRole("button", { name: "Save appearance" }, wait);
    expect(save).toBeDisabled();
    expect(screen.getByText("All changes saved")).toBeVisible();

    fireEvent.click(screen.getByRole("tab", { name: "Launcher & layout" }));
    const corner = screen.getByRole("radio", { name: "Top left" });
    expect(corner).toBeVisible();
    fireEvent.click(corner);

    expect(corner).toHaveAttribute("aria-checked", "true");
    expect(screen.getByText("Unsaved changes")).toBeVisible();
    expect(save).toBeEnabled();

    fireEvent.click(screen.getByRole("button", { name: "Discard" }));
    expect(screen.getByRole("radio", { name: "Bottom right" })).toHaveAttribute("aria-checked", "true");
    expect(save).toBeDisabled();
  });
});

describe("contact form settings", { timeout: 20000 }, () => {
  it("are off at first, and say why saving them failed", async () => {
    auth.api.projects.generatedQuestions.mockResolvedValue({ questions: [], generated_at: null });
    auth.api.projects.putWidgetConfig
      .mockRejectedValueOnce(new Error("must be an absolute http or https url"))
      .mockResolvedValueOnce(config);
    renderStudio();
    const toggle = await screen.findByRole("switch", { name: "Offer the contact form" }, wait);
    expect(toggle).not.toBeChecked();
    expect(screen.queryByLabelText(/Privacy policy URL/)).not.toBeInTheDocument();

    fireEvent.click(toggle);
    fireEvent.click(screen.getByRole("switch", { name: "Keep the conversation for a day" }));
    fireEvent.change(screen.getByLabelText(/Privacy policy URL/), { target: { value: "shop.example.com" } });
    fireEvent.click(screen.getByRole("button", { name: "Save appearance" }));

    expect(await screen.findByRole("alert", {}, wait)).toHaveTextContent("must be an absolute http or https url");
    expect(screen.getByText("Unsaved changes")).toBeVisible();

    fireEvent.change(screen.getByLabelText(/Privacy policy URL/), { target: { value: "https://shop.example.com/privacy" } });
    fireEvent.click(screen.getByRole("button", { name: "Save appearance" }));

    expect(await screen.findByText("Saved", { exact: false, selector: ".studio-savebar__status" }, wait)).toBeVisible();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(auth.api.projects.putWidgetConfig).toHaveBeenLastCalledWith("proj-1", expect.objectContaining({
      conversation_memory: "browser",
      contact_form_enabled: true,
      contact_privacy_url: "https://shop.example.com/privacy",
    }));
  });
});
