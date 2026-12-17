import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { OnboardingBar } from "./onboarding-bar";
import { I18nProvider } from "@/lib/i18n";

const state = vi.hoisted(() => ({
  pathname: "/",
  hasDocuments: true,
  indexed: true,
  tested: false,
  live: false,
  reload: vi.fn(),
  refresh: vi.fn(),
}));

vi.mock("next/navigation", () => ({ usePathname: () => state.pathname }));
vi.mock("@/lib/launch", () => ({
  refreshLaunchStatus: state.refresh,
  useLaunchStatus: () => ({
    data: {
      hasDocuments: state.hasDocuments,
      indexed: state.indexed,
      tested: state.tested,
      customized: true,
      hasKey: true,
      hasOrigins: true,
      live: state.live,
      liveAt: null,
    },
    reload: state.reload,
  }),
}));

function bar() {
  return (
    <I18nProvider>
      <OnboardingBar projectId="proj_test" />
    </I18nProvider>
  );
}

beforeEach(() => {
  vi.useFakeTimers();
  window.localStorage.clear();
  window.localStorage.setItem("embaid.locale", "zh-TW");
  state.pathname = "/";
  state.hasDocuments = true;
  state.indexed = true;
  state.tested = false;
  state.live = false;
  state.reload.mockClear();
});

afterEach(() => {
  vi.useRealTimers();
});

async function flushFrame() {
  await act(async () => {
    vi.advanceTimersByTime(20);
  });
}

describe("OnboardingBar", () => {
  it("lights the step to do now and links it to the setup page", () => {
    render(bar());
    expect(screen.getByText("第 2 步，共 3 步")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /下一步\s*試問與外觀/ })).toHaveAttribute("href", "/setup?step=2");
    expect(screen.getByRole("link", { name: "試問並挑選人格" })).toHaveAttribute("href", "/setup?step=2");
    const steps = document.querySelectorAll(".launch__step");
    expect([...steps].map((step) => step.getAttribute("data-state"))).toEqual(["done", "current", "upcoming"]);
  });

  it("celebrates a step finished in front of the user, then lets it go", async () => {
    const { rerender } = render(bar());
    expect(screen.getByRole("progressbar")).toHaveAttribute("aria-valuenow", "1");
    state.tested = true;
    rerender(bar());
    await flushFrame();
    expect(screen.getByRole("progressbar")).toHaveAttribute("aria-valuenow", "2");
    expect(screen.getByText("第 2 / 3 步完成")).toBeInTheDocument();
    expect(screen.getByText("下一步：部署上線")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /下一步\s*部署上線/ })).toHaveAttribute("href", "/setup?step=3");
    await act(async () => {
      vi.advanceTimersByTime(3000);
    });
    expect(screen.queryByText("第 2 / 3 步完成")).toBeNull();
  });

  it("keeps checking until imported content is indexed, so that moment is noticed anywhere", async () => {
    state.hasDocuments = false;
    state.indexed = false;
    const { rerender } = render(bar());
    state.reload.mockClear();
    await act(async () => {
      vi.advanceTimersByTime(4100);
    });
    expect(state.reload).toHaveBeenCalled();
    state.hasDocuments = true;
    state.indexed = true;
    rerender(bar());
    await flushFrame();
    expect(screen.getByText("第 1 / 3 步完成")).toBeInTheDocument();
    expect(state.refresh).toHaveBeenCalledWith("proj_test");
    state.reload.mockClear();
    await act(async () => {
      vi.advanceTimersByTime(8000);
    });
    expect(state.reload).not.toHaveBeenCalled();
  });

  it("does not celebrate what was already done when the page opened", async () => {
    state.tested = true;
    render(bar());
    await flushFrame();
    expect(document.querySelector(".celebrate")).toBeNull();
  });

  it("hides itself on the setup page but still celebrates steps finished there", async () => {
    state.pathname = "/setup";
    const { rerender } = render(bar());
    expect(document.querySelector(".launch")).toBeNull();
    state.tested = true;
    rerender(bar());
    await flushFrame();
    expect(screen.getByText("第 2 / 3 步完成")).toBeInTheDocument();
  });

  it("marks the whole launch done with its own moment and a line that can be put away", async () => {
    state.tested = true;
    const { rerender } = render(bar());
    state.live = true;
    rerender(bar());
    await flushFrame();
    expect(screen.getByText("你的 Agent 上線了")).toBeInTheDocument();
    expect(screen.getByText("全部完成，已上線")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "關閉上線進度" }));
    expect(screen.queryByText("全部完成，已上線")).toBeNull();
    expect(window.localStorage.getItem("embaid.launch.dismissed.proj_test")).toBe("1");
  });
});
