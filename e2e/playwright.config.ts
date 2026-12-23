import { fileURLToPath } from "node:url";

import { defineConfig, devices } from "@playwright/test";

const root = fileURLToPath(new URL("..", import.meta.url));

// Ports of their own, and never a server that is already running: a test must not end up
// writing to a developer's database.
const API = "http://localhost:8100";
const DASHBOARD = "http://localhost:3100";

export default defineConfig({
  testDir: "tests",
  timeout: 60_000,
  expect: { timeout: 15_000 },
  workers: 1,
  retries: process.env.CI ? 1 : 0,
  forbidOnly: Boolean(process.env.CI),
  reporter: process.env.CI ? [["list"], ["html", { open: "never" }]] : "list",
  use: {
    ...devices["Desktop Chrome"],
    baseURL: DASHBOARD,
    locale: "en-US",
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
    launchOptions: process.env.E2E_CHROMIUM ? { executablePath: process.env.E2E_CHROMIUM } : {},
  },
  webServer: [
    {
      command: "uv run --no-sync --directory apps/api python ../../e2e/server.py",
      cwd: root,
      env: { PYTHONPATH: ".", E2E_API_PORT: "8100", E2E_DASHBOARD_URL: DASHBOARD },
      url: `${API}/health`,
      reuseExistingServer: false,
      timeout: 60_000,
    },
    {
      // Built with NEXT_PUBLIC_API_URL=http://localhost:8100; see README.md.
      command: "pnpm --filter @embaid/dashboard exec next start -p 3100",
      cwd: root,
      url: `${DASHBOARD}/login`,
      reuseExistingServer: false,
      timeout: 60_000,
    },
  ],
});
