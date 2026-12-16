import { render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { OnboardingBar } from "./onboarding-bar";
import { I18nProvider } from "@/lib/i18n";

const state = vi.hoisted(() => ({
  pathname: "/",
  tested: false,
  reload: vi.fn(),
}));

vi.mock("next/navigation", () => ({ usePathname: () => state.pathname }));
vi.mock("@/lib/launch", () => ({
  useLaunchStatus: () => ({
    data: {
      hasDocuments: true,
      indexed: true,
      tested: state.tested,
      customized: true,
      hasKey: true,
      hasOrigins: true,
      live: false,
      liveAt: null,
    },
    reload: state.reload,
  }),
}));

function checklist() {
  return (
    <I18nProvider>
      <OnboardingBar projectId="proj_test" />
      <div id="embed-test" tabIndex={-1}>Test target</div>
    </I18nProvider>
  );
}

beforeEach(() => {
  window.localStorage.setItem("embaid.locale", "zh-TW");
  state.pathname = "/";
  state.tested = false;
});

describe("OnboardingBar", () => {
  it("points both next-step links at the try step of the setup page", () => {
    render(checklist());
    expect(screen.getByRole("link", { name: /下一步\s*試問與外觀/ })).toHaveAttribute("href", "/setup?step=2");
    expect(screen.getByRole("button", { name: "收合進度" })).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByRole("link", { name: "試問並挑選人格" })).toHaveAttribute("href", "/setup?step=2");
  });

  it("stays out of the way on the setup page, which shows the steps itself", () => {
    state.pathname = "/setup";
    const { container } = render(checklist());
    expect(container.querySelector(".launch")).toBeNull();
  });

  it("updates the meter, announces completion, and advances to going live", async () => {
    const { rerender } = render(checklist());
    expect(screen.getByRole("progressbar")).toHaveAttribute("aria-valuenow", "1");
    state.tested = true;
    rerender(checklist());
    expect(screen.getByRole("progressbar")).toHaveAttribute("aria-valuenow", "2");
    await waitFor(() => expect(screen.getByText("已完成：試問與外觀")).toBeInTheDocument());
    expect(screen.getByRole("link", { name: /下一步\s*部署上線/ })).toHaveAttribute("href", "/setup?step=3");
  });
});
