import { render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import { I18nProvider } from "@/lib/i18n";
import LoginPage from "./page";

const state = vi.hoisted(() => ({
  router: { replace: vi.fn() },
  params: new URLSearchParams(),
  user: null as null | { id: string },
}));

vi.mock("next/navigation", () => ({
  useRouter: () => state.router,
  useSearchParams: () => state.params,
}));
vi.mock("@/lib/auth/context", () => ({ useAuth: () => ({ ready: true, user: state.user }) }));

afterEach(() => {
  state.router.replace.mockClear();
  state.user = null;
  vi.unstubAllGlobals();
});

it.each([
  ["/setup?step=2&tab=try", "/setup?step=2&tab=try"],
  ["/a/../login", null],
])("uses one return destination for Google and local sessions from %s", async (next, expected) => {
  state.params.set("next", next);
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ ok: true, json: () => ({ google: true }) }));
  const page = () => <I18nProvider><LoginPage /></I18nProvider>;
  const view = render(page());
  const google = await screen.findByRole("link", { name: /Google/ });
  const url = new URL(google.getAttribute("href")!, window.location.href);
  expect(url.pathname).toBe("/auth/oauth/google");
  expect(url.searchParams.get("next")).toBe(expected);
  expect(state.router.replace).not.toHaveBeenCalled();

  state.user = { id: "user" };
  view.rerender(page());
  await waitFor(() => expect(state.router.replace).toHaveBeenCalledWith(expected ?? "/"));
});
