/* Offline replay only. Invoke with static|browser, input.json and output.json. */
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const [mode, input, output] = process.argv.slice(2);
const fixtures = Object.entries(JSON.parse(fs.readFileSync(input, "utf8")));
if (!["static", "browser"].includes(mode)) throw Error("Expected static or browser");
const origins = new Set(fixtures.map(([, value]) => {
  const url = new URL(value);
  if (url.protocol !== "http:" || !["127.0.0.1", "[::1]", "localhost"].includes(url.hostname)
      || url.username || url.password) throw Error("Local HTTP fixtures only");
  return url.origin;
}));

const directory = fs.mkdtempSync(path.join(os.tmpdir(), "emb-crawlee-"));
process.env.CRAWLEE_STORAGE_DIR = directory;
process.env.CRAWLEE_PERSIST_STORAGE = "false";
const results = Object.create(null);
const failed = (error) => ({ text: "", links: [], error: String(error) });
const normalize = (text) => text.replace(/\s+/gu, " ").trim();

function browserOptions() {
  const { chromium } = require("playwright");
  const chrome = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome";
  const executablePath = fs.existsSync(chromium.executablePath()) ? undefined : chrome;
  return {
    launchContext: {
      useIncognitoPages: true,
      launchOptions: {
        executablePath,
        // Browser routing alone does not intercept every redirect. Reject other origins
        // at the transport layer too, including unexpected requests from page scripts.
        proxy: {
          server: "http://127.0.0.1:1",
          bypass: ["<-loopback>", ...origins].join(","),
        },
        args: ["--disable-background-networking", "--disable-quic"],
      },
    },
    browserPoolOptions: {
      prePageCreateHooks: [async (_id, _controller, options) => {
        options.serviceWorkers = "block";
      }],
    },
    preNavigationHooks: [async ({ page }) => {
      const context = page.context();
      await context.route("**/*", route => origins.has(new URL(route.request().url()).origin)
        ? route.continue() : route.abort());
      await context.routeWebSocket("**/*", socket => socket.close());
    }],
    async requestHandler({ request, page, response }) {
      if (!response?.ok()) throw Error("HTTP " + response?.status());
      const id = request.userData.id;
      if (id === "hydration") await page.waitForSelector("#ready", { state: "attached", timeout: 5000 });
      const { text, links } = await page.evaluate(() => {
        const root = document.querySelector("main, article") || document.body;
        return {
          text: root.innerText,
          links: Array.from(document.querySelectorAll("a[href]"), a => a.href),
        };
      });
      results[id] = { text: normalize(text), links };
    },
  };
}

function staticOptions() {
  return {
    preNavigationHooks: [async (_ctx, options) => {
      options.followRedirect = false;
      options.retry = { limit: 0 };
    }],
    async requestHandler({ request, $, response }) {
      if (response.statusCode >= 300) throw Error("HTTP " + response.statusCode);
      const base = new URL($("base[href]").attr("href") || "", request.url);
      const links = $("a[href]").toArray().map(a => new URL($(a).attr("href"), base).href);
      $("script, style, template, noscript").remove();
      const main = $("main, article").first();
      const root = main.length ? main : $("body");
      root.find("br, p, li, div, h1, h2, h3, h4, section, tr, td").after(" ");
      results[request.userData.id] = { text: normalize(root.text()), links };
    },
  };
}

async function run() {
  const { CheerioCrawler, PlaywrightCrawler } = require("crawlee");
  const browser = mode === "browser";
  const Crawler = browser ? PlaywrightCrawler : CheerioCrawler;
  const crawler = new Crawler({
    maxConcurrency: 1,
    maxRequestRetries: 0,
    maxSessionRotations: 0,
    useSessionPool: false,
    ...browser ? browserOptions() : staticOptions(),
    async failedRequestHandler({ request }, error) {
      results[request.userData.id] = failed(error.message);
    },
  });
  if (fixtures.length) {
    await crawler.run(fixtures.map(([id, url]) => ({ url, uniqueKey: id, userData: { id } })));
  }
  fs.writeFileSync(output, JSON.stringify(results));
}

run().finally(() => fs.rmSync(directory, { recursive: true, force: true }));
