import { render } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { DashboardBot } from "./dashboard-bot";
import { I18nProvider } from "@/lib/i18n";

const mounted = vi.hoisted(() => ({ config: undefined as unknown }));

vi.mock("@/lib/project-key", () => ({ useProjectKey: () => ({ key: "pub_test" }) }));
vi.mock("@/components/live-widget", () => ({
  useChatWidget: (_options: unknown, _target: unknown, config: unknown) => {
    mounted.config = config;
    return { current: null };
  },
}));

describe("DashboardBot", () => {
  it("keeps the launcher clear of the sidebar whatever corner the website uses", () => {
    render(
      <I18nProvider>
        <DashboardBot projectId="proj_1" />
      </I18nProvider>,
    );
    expect(mounted.config).toMatchObject({ position: "bottom-right" });
  });

  it("speaks the dashboard's language, not the widget's default", () => {
    window.localStorage.setItem("embaid.locale", "en");
    render(
      <I18nProvider>
        <DashboardBot projectId="proj_1" />
      </I18nProvider>,
    );
    window.localStorage.removeItem("embaid.locale");
    expect(mounted.config).toMatchObject({ locale: "en" });
  });
});
