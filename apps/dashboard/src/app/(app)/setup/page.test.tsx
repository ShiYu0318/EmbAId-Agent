import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { I18nProvider } from "@/lib/i18n";
import type { LaunchStatus } from "@/lib/launch";
import { DEFAULT_WIDGET_CONFIG } from "@/lib/widget-config";

import SetupPage from "./page";

const mocks = vi.hoisted(() => ({
  step: null as string | null,
  status: null as unknown as LaunchStatus,
  sources: [] as unknown[],
  push: vi.fn(),
  create: vi.fn(),
  verify: vi.fn(),
  update: vi.fn(),
  createSource: vi.fn(),
  putConfig: vi.fn(),
  updateProject: vi.fn(),
}));

vi.mock("next/navigation", () => ({
  useSearchParams: () => new URLSearchParams(mocks.step ? `step=${mocks.step}` : ""),
  useRouter: () => ({ push: mocks.push }),
}));
vi.mock("@/lib/auth/context", () => ({
  useAuth: () => ({
    api: {
      apiKeys: { create: mocks.create, verifyPublishable: mocks.verify, update: mocks.update },
      sources: { list: () => Promise.resolve(mocks.sources), create: mocks.createSource },
      documents: { upload: vi.fn() },
      projects: {
        getWidgetConfig: () => Promise.resolve(DEFAULT_WIDGET_CONFIG),
        templates: () => Promise.resolve([{
          key: "edu", name: "系辦小幫手", description: "回答課程與招生", system_prompt: "Be kind",
          greeting: "嗨", suggested_questions: ["系辦在哪？"], bot_name: "小幫手", persona: "親切",
        }]),
        putWidgetConfig: mocks.putConfig,
        update: mocks.updateProject,
      },
    },
  }),
}));
vi.mock("@/lib/launch", () => ({
  useLaunchStatus: () => ({ data: mocks.status, reload: vi.fn() }),
  refreshLaunchStatus: vi.fn(),
}));
vi.mock("@/components/page", () => ({
  PageHeader: () => null,
  RequireProject: ({ children }: { children: (id: string) => ReactNode }) => children("proj_test"),
}));
vi.mock("@/components/install-verifier", () => ({ InstallVerifier: () => null }));
vi.mock("@/components/live-widget", () => ({ useChatWidget: () => ({ current: null }), toEmbedConfig: () => ({}) }));

const BLANK: LaunchStatus = {
  hasDocuments: false, indexed: false, tested: false, customized: false,
  hasKey: false, hasOrigins: false, live: false, liveAt: null,
};
const SITE = "https://csie.example.edu";
const CRAWL = {
  id: "src_1", project_id: "proj_test", type: "url_crawl", config: { url: `${SITE}/news` }, schedule: null,
  status: "ready", last_run_at: null, last_error: null, created_at: "2026-12-01T00:00:00Z",
};
const STORAGE_KEY = "embaid.embed.proj_test";

function page() {
  return render(<I18nProvider><SetupPage /></I18nProvider>);
}

beforeEach(() => {
  window.localStorage.clear();
  window.localStorage.setItem("embaid.locale", "zh-TW");
  mocks.step = null;
  mocks.status = BLANK;
  mocks.sources = [];
  for (const fn of [mocks.push, mocks.create, mocks.verify, mocks.update, mocks.createSource, mocks.putConfig, mocks.updateProject]) fn.mockReset();
  mocks.create.mockResolvedValue({ key: "pub_minted", id: "key_1", allowed_origins: [] });
  mocks.putConfig.mockResolvedValue(DEFAULT_WIDGET_CONFIG);
  mocks.updateProject.mockResolvedValue({});
});

describe("Setup flow", () => {
  it("opens a new project on the content step and starts a crawl from a bare domain", async () => {
    mocks.createSource.mockResolvedValue(CRAWL);
    page();
    const current = await screen.findByRole("link", { current: "step" });
    expect(current).toHaveTextContent("匯入內容");

    const start = screen.getByRole("button", { name: "開始爬取" });
    expect(start).toBeDisabled();
    fireEvent.change(screen.getByLabelText("網站網址"), { target: { value: "csie.example.edu" } });
    fireEvent.click(start);

    await waitFor(() => expect(mocks.push).toHaveBeenCalledWith("/setup?step=2"));
    expect(mocks.createSource).toHaveBeenCalledWith("proj_test", {
      type: "url_crawl",
      config: { url: "https://csie.example.edu/", max_pages: 25 },
    });
  });

  it("mints one key for testing, limited to the dashboard and the crawled site", async () => {
    mocks.status = { ...BLANK, hasDocuments: true };
    mocks.sources = [CRAWL];
    page();
    expect(await screen.findByRole("link", { current: "step" })).toHaveTextContent("試問與外觀");
    await waitFor(() => expect(mocks.create).toHaveBeenCalledTimes(1));
    expect(mocks.create).toHaveBeenCalledWith("proj_test", {
      type: "publishable",
      name: "網站（快速上手）",
      allowed_origins: [window.location.origin, SITE],
    });
    expect(window.localStorage.getItem(STORAGE_KEY)).toBe("pub_minted");
  });

  it("saves a picked persona together with its system prompt", async () => {
    mocks.status = { ...BLANK, hasDocuments: true };
    page();
    const template = await screen.findByRole("button", { name: /系辦小幫手/ });
    fireEvent.click(template);
    expect(template).toHaveAttribute("aria-pressed", "true");
    await waitFor(() => expect(mocks.putConfig).toHaveBeenCalled(), { timeout: 2000 });
    expect(mocks.putConfig.mock.calls[0][1]).toMatchObject({ bot_name: "小幫手", suggested_questions: ["系辦在哪？"] });
    expect(mocks.updateProject).toHaveBeenCalledWith("proj_test", { system_prompt: "Be kind" });
  });

  it("adds the site to an existing key's origins instead of minting another", async () => {
    mocks.step = "3";
    mocks.status = { ...BLANK, hasDocuments: true, indexed: true, tested: true };
    window.localStorage.setItem(STORAGE_KEY, "pub_saved");
    mocks.verify.mockResolvedValue({ id: "key_saved", allowed_origins: [window.location.origin] });
    mocks.update.mockResolvedValue({});
    page();

    expect(await screen.findByText(/data-key="pub_saved"/)).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("網站網址"), { target: { value: `${SITE}/about` } });
    fireEvent.click(screen.getByRole("button", { name: "允許這個網域" }));

    expect(await screen.findByText(`已允許 ${SITE} 使用這把金鑰。`)).toBeInTheDocument();
    expect(mocks.update).toHaveBeenCalledWith("proj_test", "key_saved", { allowed_origins: [window.location.origin, SITE] });
    expect(mocks.create).not.toHaveBeenCalled();
  });

  it("adds the site to the key the previous step is still creating", async () => {
    let finish: (created: unknown) => void = () => {};
    mocks.create.mockReturnValueOnce(new Promise((resolve) => { finish = resolve; }));
    mocks.create.mockResolvedValue({ key: "pub_second", id: "key_2", allowed_origins: [] });
    mocks.verify.mockResolvedValue({ id: "key_1", allowed_origins: [window.location.origin] });
    mocks.update.mockResolvedValue({});
    mocks.step = "2";
    mocks.status = { ...BLANK, hasDocuments: true };
    const view = page();
    await waitFor(() => expect(mocks.create).toHaveBeenCalledTimes(1));

    // The owner moves on and submits the website before the first key is back.
    mocks.step = "3";
    view.rerender(<I18nProvider><SetupPage /></I18nProvider>);
    fireEvent.change(await screen.findByLabelText("網站網址"), { target: { value: SITE } });
    fireEvent.click(screen.getByRole("button", { name: "產生嵌入碼" }));
    await act(async () => finish({ key: "pub_first", id: "key_1", allowed_origins: [window.location.origin] }));

    expect(await screen.findByText(`已允許 ${SITE} 使用這把金鑰。`)).toBeInTheDocument();
    expect(screen.getByText(/data-key="pub_first"/)).toBeInTheDocument();
    expect(mocks.create).toHaveBeenCalledTimes(1);
    expect(mocks.update).toHaveBeenCalledWith("proj_test", "key_1", { allowed_origins: [window.location.origin, SITE] });
  });

  it("still creates a key after an earlier attempt failed", async () => {
    mocks.create.mockRejectedValueOnce(new Error("offline"));
    mocks.step = "2";
    mocks.status = { ...BLANK, hasDocuments: true };
    const view = page();
    await waitFor(() => expect(mocks.create).toHaveBeenCalledTimes(1));

    mocks.step = "3";
    view.rerender(<I18nProvider><SetupPage /></I18nProvider>);
    fireEvent.change(await screen.findByLabelText("網站網址"), { target: { value: SITE } });
    fireEvent.click(screen.getByRole("button", { name: "產生嵌入碼" }));

    expect(await screen.findByText(/data-key="pub_minted"/)).toBeInTheDocument();
  });

  it("marks finished steps from project state", async () => {
    mocks.step = "3";
    mocks.status = { ...BLANK, hasDocuments: true, indexed: true, tested: true };
    page();
    const steps = await screen.findAllByRole("listitem");
    expect(steps.map((item) => item.hasAttribute("data-done"))).toEqual([true, true, false]);
  });
});
