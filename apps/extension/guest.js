// Injected after vendor/widget.js into the extension's isolated world on a site that has
// no EmbAId widget of its own. It mounts the same widget visitors get elsewhere, answers
// from the open page at once, and reads the rest of the public site in the background.
(() => {
  if (window.__embaidGuest) {
    window.__embaidGuest.openPanel();
    return;
  }

  const MAX_PAGES = 20;
  const CRAWL_DELAY_MS = 1000;
  const MAX_TEXT = 20000;
  const SITE = location.origin;
  const SKIP_EXTENSIONS = /\.(pdf|zip|gz|rar|7z|exe|dmg|jpe?g|png|gif|webp|svg|mp4|mp3|webm|docx?|xlsx?|pptx?|ics|xml|json|css|js)$/i;
  const NOISE = "script, style, noscript, template, svg, iframe, nav, header, footer, form, aside, [aria-hidden='true']";
  const zh = /^zh/i.test(navigator.language);

  // --- Page text -------------------------------------------------------------------------

  function cleanText(text) {
    return text.replace(/[ \t ]+/g, " ").replace(/\n\s*\n+/g, "\n").trim().slice(0, MAX_TEXT);
  }

  function readable(doc, rendered) {
    const root = doc.querySelector("main, article, [role='main']") ?? doc.body;
    if (!root) return "";
    const copy = root.cloneNode(true);
    for (const node of copy.querySelectorAll(NOISE)) node.remove();
    for (const node of copy.querySelectorAll("[data-embaid-widget]")) node.remove();
    // innerText keeps line breaks on a rendered page; a parsed page has no layout.
    return cleanText(rendered && root === document.body ? document.body.innerText : copy.textContent ?? "");
  }

  function pageUrl(href, base) {
    try {
      const url = new URL(href, base);
      url.hash = "";
      return url;
    } catch {
      return null;
    }
  }

  // --- robots.txt ------------------------------------------------------------------------

  function robotsRules(text) {
    const rules = [];
    let applies = false;
    let inAgents = false;
    for (const raw of text.split(/\r?\n/)) {
      const line = raw.replace(/#.*/, "").trim();
      const [field, ...rest] = line.split(":");
      const key = field?.trim().toLowerCase();
      const value = rest.join(":").trim();
      if (key === "user-agent") {
        const matches = value === "*" || /embaid/i.test(value);
        applies = inAgents ? applies || matches : matches;
        inAgents = true;
      } else if (key === "allow" || key === "disallow") {
        inAgents = false;
        if (applies && value) rules.push({ allow: key === "allow", pattern: value });
      } else if (key) {
        inAgents = false;
      }
    }
    return rules.map(({ allow, pattern }) => ({
      allow,
      length: pattern.length,
      test: new RegExp("^" + pattern.replace(/[.+?^${}()|[\]\\]/g, "\\$&").replace(/\*/g, ".*").replace(/\\\$$/, "$")),
    }));
  }

  async function loadRobots() {
    try {
      const response = await fetch(SITE + "/robots.txt", { credentials: "omit", redirect: "follow" });
      return response.ok ? robotsRules(await response.text()) : [];
    } catch {
      return [];
    }
  }

  /** The longest matching rule wins; ties go to Allow, as in RFC 9309. */
  function allowed(rules, url) {
    const path = url.pathname + url.search;
    let best = null;
    for (const rule of rules) {
      if (!rule.test.test(path)) continue;
      if (!best || rule.length > best.length || (rule.length === best.length && rule.allow)) best = rule;
    }
    return !best || best.allow;
  }

  // --- Crawl -----------------------------------------------------------------------------

  function links(doc, base) {
    const found = [];
    for (const anchor of doc.querySelectorAll("a[href]")) {
      if (anchor.hasAttribute("download") || /nofollow/i.test(anchor.getAttribute("rel") ?? "")) continue;
      const url = pageUrl(anchor.getAttribute("href"), base);
      if (url && url.origin === SITE && /^https?:$/.test(url.protocol) && !SKIP_EXTENSIONS.test(url.pathname)) {
        found.push(url);
      }
    }
    return found;
  }

  const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

  async function send(pages) {
    if (!pages.length) return;
    try {
      await chrome.runtime.sendMessage({ type: "embaid-guest-pages", pages });
    } catch {
      // The answer still uses the open page; the crawl is a bonus.
    }
  }

  async function crawl() {
    const rules = await loadRobots();
    const start = pageUrl(location.href, location.href);
    const seen = new Set([start.href]);
    const queue = links(document, location.href);
    let batch = [{ url: start.href, title: document.title, text: readable(document, true) }];
    let count = 1;
    while (queue.length && count < MAX_PAGES) {
      const url = queue.shift();
      if (seen.has(url.href)) continue;
      seen.add(url.href);
      if (!allowed(rules, url)) continue;
      await sleep(CRAWL_DELAY_MS);
      try {
        // Without cookies: only what any visitor could read is collected.
        const response = await fetch(url.href, { credentials: "omit", redirect: "follow" });
        const final = pageUrl(response.url || url.href, url.href);
        if (!response.ok || !final || final.origin !== SITE) continue;
        if (!/text\/html|application\/xhtml/i.test(response.headers.get("content-type") ?? "")) continue;
        const doc = new DOMParser().parseFromString(await response.text(), "text/html");
        const robotsMeta = doc.querySelector("meta[name='robots' i]")?.getAttribute("content") ?? "";
        if (/noindex|none/i.test(robotsMeta)) continue;
        const text = readable(doc, false);
        if (text.length >= 20) {
          batch.push({ url: final.href, title: doc.title, text });
          count += 1;
        }
        if (!/nofollow|none/i.test(robotsMeta)) {
          for (const link of links(doc, final.href)) if (!seen.has(link.href)) queue.push(link);
        }
      } catch {
        // Skip pages that fail; keep going with the rest.
      }
      if (batch.length >= 5) {
        await send(batch);
        batch = [];
      }
    }
    await send(batch);
  }

  // --- Transport -------------------------------------------------------------------------

  // Why the server's model could not answer, by the `code` in the stream's error event (#177).
  // Guest answers use the server's own model, so the fixes are for whoever runs the server.
  const MODEL_ERRORS = {
    model_timeout: "The model took too long to answer. Try again, or ask the server owner for a faster guest model.",
    provider_auth_failed: "The server's model provider rejected its API key. The server owner needs to check it.",
    provider_rate_limited: "The server's model provider reached its quota or rate limit. Try again later.",
    model_not_found: "The server's model provider does not know the guest model. The server owner needs to check its name.",
    provider_unreachable: "The server could not reach its model provider. Try again in a moment.",
    empty_answer: "The model returned no answer. Try asking another way.",
  };

  function parseFrames(buffer) {
    const frames = [];
    let rest = buffer.replace(/\r\n/g, "\n");
    let index;
    while ((index = rest.indexOf("\n\n")) >= 0) {
      const block = rest.slice(0, index);
      rest = rest.slice(index + 2);
      let event = "message";
      const data = [];
      for (const line of block.split("\n")) {
        if (line.startsWith("event:")) event = line.slice(6).trim();
        else if (line.startsWith("data:")) data.push(line.slice(5).trimStart());
      }
      frames.push({ event, data: data.join("\n") });
    }
    return { frames, rest };
  }

  function dispatch(handlers, event, data) {
    let payload;
    try {
      payload = JSON.parse(data);
    } catch {
      return;
    }
    if (event === "status") handlers.onStatus?.(String(payload.stage ?? ""), payload);
    else if (event === "token") handlers.onToken?.(String(payload.text ?? ""));
    else if (event === "citations") {
      handlers.onCitations?.((payload.items ?? []).map((item) => ({
        chunkId: String(item.chunk_id ?? ""),
        documentId: String(item.document_id ?? ""),
        title: String(item.title ?? ""),
        url: typeof item.url === "string" ? item.url : null,
        snippet: String(item.snippet ?? ""),
      })));
    } else if (event === "done") {
      handlers.onDone?.({ answered: Boolean(payload.answered), confidence: null, flagged: false });
    } else if (event === "error") {
      handlers.onError?.(new Error(MODEL_ERRORS[payload.code] ?? String(payload.message ?? "failed")));
    }
  }

  function transport(message, _conversationId, handlers) {
    return new Promise((resolve) => {
      const port = chrome.runtime.connect({ name: "embaid-guest-chat" });
      let buffer = "";
      let settled = false;
      const finish = () => {
        if (settled) return;
        settled = true;
        try {
          port.disconnect();
        } catch {
          // already closed
        }
        resolve();
      };
      port.onMessage.addListener((reply) => {
        if (reply.chunk) {
          const parsed = parseFrames(buffer + reply.chunk);
          buffer = parsed.rest;
          for (const frame of parsed.frames) dispatch(handlers, frame.event, frame.data);
        } else if (reply.end) {
          finish();
        } else if (reply.error) {
          if (reply.status) {
            // The server refused on purpose (limit, setup, policy): say why in the reply.
            handlers.onToken?.(reply.error);
            handlers.onDone?.({ answered: false, confidence: null, flagged: false });
          } else {
            handlers.onError?.(new Error(reply.error));
          }
          finish();
        }
      });
      port.onDisconnect.addListener(finish);
      port.postMessage({ question: message, title: document.title, text: readable(document, true) });
    });
  }

  // --- Mount -----------------------------------------------------------------------------

  async function mount() {
    let preferences = { themeColor: "#0033ff", theme: "auto" };
    try {
      preferences = { ...preferences, ...(await chrome.runtime.sendMessage({ type: "embaid-guest-preferences" })) };
    } catch {
      // defaults
    }
    const host = location.hostname.replace(/^www\./, "");
    const widget = new EmbAIdWidget.ChatWidget(
      {
        apiKey: "",
        projectId: "guest:" + SITE,
        apiUrl: "guest:" + SITE,
        mode: "floating",
        fetchConfig: false,
        persist: false,
        transport,
        config: {
          botName: "EmbAId",
          primaryColor: preferences.themeColor,
          theme: preferences.theme,
          locale: zh ? "zh-TW" : "en",
          greeting: zh
            ? `我先讀了這一頁，也會在背景讀 ${host} 的其他公開頁面（最多 ${MAX_PAGES} 頁）。想問什麼？`
            : `I've read this page and am reading up to ${MAX_PAGES} more public pages of ${host}. What would you like to know?`,
          starterQuestions: zh
            ? ["這一頁在講什麼？", "這個網站提供哪些服務？"]
            : ["What is this page about?", "What does this site offer?"],
        },
      },
      document,
    );
    await widget.mount(document.body);
    widget.element.setAttribute("data-embaid-guest", "");
    window.__embaidGuest = widget;
    widget.openPanel();
    void crawl();
  }

  void mount();
})();
