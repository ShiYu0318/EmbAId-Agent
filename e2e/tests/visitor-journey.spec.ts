import { createServer } from "node:http";

import { expect, test, type Page } from "@playwright/test";

import { pdf } from "./pdf.js";

const SITE = "http://shop.localhost:4100";
const HANDBOOK = pdf([
  "The library opens at nine in the morning and closes at ten in the evening.",
  "The late fee for a borrowed book is 5 dollars per day.",
]);

// A real server on this machine: Chromium keeps pages of unknown origin away from local addresses.
const site = createServer();
test.beforeAll(() => new Promise<void>((resolve) => site.listen(4100, "127.0.0.1", resolve)));
test.afterAll(() => {
  site.closeAllConnections();
  site.close();
});

/** The visitor's website: a page that holds nothing but the snippet the owner copied. */
async function openSite(page: Page, snippet: string): Promise<void> {
  // The widget hides itself in a closed shadow root, which a test could not look into.
  await page.addInitScript(() => {
    const attach = Element.prototype.attachShadow;
    Element.prototype.attachShadow = function (init) {
      return attach.call(this, { ...init, mode: "open" });
    };
  });
  site.removeAllListeners("request");
  site.on("request", (_, response) => {
    response.setHeader("Content-Type", "text/html");
    response.end(`<!doctype html><html lang="en"><title>Shop</title><body><h1>Shop</h1>${snippet}</body></html>`);
  });
  await page.goto(SITE);
}

test("an owner sets up an agent and a visitor gets a cited answer or an honest refusal", async ({ page, context }, testInfo) => {
  const problems: string[] = [];
  page.on("pageerror", (error) => problems.push(error.message));

  // --- The owner creates an account and a project, and imports a document.
  await page.goto("/login?mode=signup");
  await page.getByLabel("Email").fill(`owner${testInfo.retry}@example.com`); // the server outlives a failed attempt
  await page.getByLabel("Password", { exact: true }).fill("sup3r-secret-pass");
  await page.getByRole("button", { name: "Sign up" }).click();
  await page.getByRole("button", { name: "Create your first project" }).click();
  await page.getByLabel("Project name").fill("Campus library");
  await page.getByRole("button", { name: "Create project" }).click();
  await page.locator('input[type="file"]').setInputFiles({
    name: "handbook.pdf",
    mimeType: "application/pdf",
    buffer: HANDBOOK,
  });

  // --- The owner allows the website and copies the snippet.
  await page.getByRole("link", { name: "Deploy" }).last().click();
  await page.getByLabel("Website address").fill(SITE);
  await page.getByRole("button", { name: /Create snippet|Allow/ }).click();
  await expect(page.getByText(`${SITE} can now use this key.`)).toBeVisible();
  const snippet = (await page.locator("pre.code-block").first().textContent()) ?? "";
  expect(snippet).toContain("/widget.js");

  // --- The owner lets visitors ask for a person.
  await page.goto("/widget");
  await expect(page.locator("[data-embaid-widget]").first()).toBeVisible();
  await page.getByRole("switch", { name: "Offer the contact form" }).click();
  await page.getByRole("button", { name: "Save appearance" }).click();
  await expect(page.getByText("Appearance saved.")).toBeVisible();

  // --- A visitor asks something the handbook answers.
  const visitor = await context.newPage();
  visitor.on("pageerror", (error) => problems.push(error.message));
  await openSite(visitor, snippet);
  await visitor.locator("button.launcher").click();
  const input = visitor.locator("textarea, input[type=text]").first();
  await input.fill("What is the late fee for a borrowed book?");
  await input.press("Enter");

  const answer = visitor.locator(".message[data-role=assistant]").last();
  await expect(answer).toContainText("5 dollars per day");
  const citation = answer.locator(".cite button, .cite a");
  await expect(citation).toHaveText("1");
  await citation.click();
  await expect(answer.locator(".citation")).toHaveCount(1);
  await expect(answer.locator(".citation")).toContainText(/handbook.*2/);

  // --- Nothing in the conversation is cut off, on a small phone or on a desktop.
  const desktop = visitor.viewportSize()!;
  for (const width of [320, 390, desktop.width]) {
    await visitor.setViewportSize({ width, height: desktop.height });
    await expect
      .poll(
        async () => {
          const log = (await visitor.locator(".log").boundingBox())!;
          const row = (await visitor.locator(".thought").first().boundingBox())!;
          return row.x + row.width - (log.x + log.width);
        },
        { message: `the thinking row ends inside the panel at ${width}px` },
      )
      .toBeLessThanOrEqual(0);
  }

  // --- The visitor stops an answer half way, says why it did not help, and goes on.
  await input.fill("Slowly: the library opens at nine in the morning?");
  await input.press("Enter");
  const stopped = visitor.locator(".message[data-role=assistant]").last();
  await expect(stopped).toContainText("The library opens at");
  await visitor.getByRole("button", { name: "Stop answering" }).click();
  await expect(stopped.locator(".stopped-note")).toBeVisible();
  await expect(visitor.getByRole("button", { name: "Send", exact: true })).toBeVisible();
  await stopped.getByRole("button", { name: "This answer was not helpful" }).click();
  await stopped.getByRole("button", { name: "Incomplete" }).click();
  await visitor.screenshot({ path: testInfo.outputPath("stopped.png") });

  // --- And something it does not.
  const unanswerable = "How do I bake sourdough bread?";
  await input.fill(unanswerable);
  await input.press("Enter");
  await expect(visitor.locator(".gap-note")).toBeVisible();
  await expect(visitor.locator(".cite")).toHaveCount(1);

  // --- The visitor leaves a way to be reached, which the owner finds next to the question.
  await visitor.getByRole("button", { name: "Ask a person to reply" }).click();
  await expect(visitor.locator(".contact-send")).toBeInViewport({ ratio: 1 });
  await visitor.getByLabel("How to reach you").fill("visitor@example.com");
  await visitor.locator(".contact-send").click();
  await expect(visitor.locator(".contact-sent")).toBeVisible();
  await page.goto("/contact-requests");
  await expect(page.getByText(unanswerable)).toBeVisible();
  await expect(page.getByRole("link", { name: "visitor@example.com" })).toBeVisible();

  // --- The owner finds the open question and the cited answer.
  await page.goto("/knowledge-gaps");
  await expect(page.getByText(unanswerable)).toBeVisible();
  await page.goto("/conversations");
  await page.getByRole("link", { name: /late fee/ }).click();
  await expect(page.getByText("5 dollars per day[1]")).toBeVisible();
  await expect(page.getByText(/pp?\. 1[-–]2/).first()).toBeVisible();
  await expect(page.getByText("The library opens at", { exact: true })).toBeVisible();
  await expect(page.getByText("Stopped before it was complete")).toBeVisible();
  await expect(page.getByText("Negative · Incomplete")).toBeVisible();

  // --- The owner limits how long conversations stay, and deletes this one.
  page.once("dialog", (dialog) => void dialog.accept());
  await page.getByRole("button", { name: "Delete conversation" }).click();
  await expect(page.getByText("No conversations match your filters.")).toBeVisible();
  await page.goto("/settings#data");
  page.once("dialog", (dialog) => void dialog.accept());
  await page.getByLabel("Keep conversations for (days)").fill("30");
  await page.getByRole("button", { name: "Save" }).click();
  await expect(page.getByText("Saved", { exact: true })).toBeVisible();

  // --- Document names stay readable at every window width.
  await page.goto("/knowledge");
  const nameColumn = page.locator(".kb-table tbody .kb-identity").first();
  await expect(nameColumn).toBeVisible();
  for (const width of [375, 740, 880, 1024, 1117, 1280, 1440, 1920]) {
    await page.setViewportSize({ width, height: 800 });
    await expect
      .poll(async () => (await nameColumn.boundingBox())!.width, { message: `the name column at ${width}px` })
      .toBeGreaterThanOrEqual(230);
  }

  expect(problems).toEqual([]);
});
