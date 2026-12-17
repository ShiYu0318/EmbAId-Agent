import { GuestError, deviceToken, hostPattern, privateStorage, readSettings } from "./connection.js";

const PAGE_URL = /^https?:\/\//;

// --- Toolbar ---------------------------------------------------------------------------

// The detector content script reports sites that already embed EmbAId; mark them.
async function markSite(tabId, present) {
  await chrome.action.setBadgeText({ tabId, text: present ? "✓" : "" });
  if (present) await chrome.action.setBadgeBackgroundColor({ tabId, color: "#0033ff" });
  await chrome.action.setTitle({
    tabId,
    title: present ? "Open this site's EmbAId assistant" : "Ask EmbAId about this site",
  });
}

function siteHasWidget() {
  return Boolean(document.querySelector("[data-embaid-widget]:not([data-embaid-guest])"));
}

function openSiteWidget() {
  document.dispatchEvent(new Event("embaid:open"));
}

chrome.action.onClicked.addListener(async (tab) => {
  if (!tab.id || !PAGE_URL.test(tab.url ?? "")) {
    await chrome.action.setTitle({ tabId: tab.id, title: "EmbAId works on regular web pages." });
    return;
  }
  const target = { tabId: tab.id };
  try {
    const [{ result: embedded }] = await chrome.scripting.executeScript({ target, func: siteHasWidget });
    if (embedded) {
      // The site's own assistant knows the site best; open it in the page's world.
      await chrome.scripting.executeScript({ target, func: openSiteWidget, world: "MAIN" });
      await markSite(tab.id, true);
      return;
    }
    await chrome.scripting.executeScript({ target, files: ["vendor/widget.js", "guest.js"] });
  } catch {
    await chrome.action.setBadgeText({ tabId: tab.id, text: "!" });
    await chrome.action.setTitle({ tabId: tab.id, title: "EmbAId could not open on this page." });
  }
});

// --- Server calls ----------------------------------------------------------------------

async function connection() {
  const { server, preferences } = await readSettings();
  const granted = await chrome.permissions.contains({ origins: [hostPattern(server)] });
  if (!granted) {
    const error = new Error("Allow access to your EmbAId server in the extension options first.");
    error.status = "setup";
    throw error;
  }
  return { server, preferences };
}

/** Calls the guest API with this install's token, renewing it once if the server forgot it. */
async function guestFetch(path, init) {
  const { server } = await connection();
  for (const renew of [false, true]) {
    const token = await deviceToken(server, { renew });
    const response = await fetch(server + path, {
      ...init,
      headers: { "Content-Type": "application/json", "X-Guest-Token": token },
      credentials: "omit",
      cache: "no-store",
      redirect: "error",
    });
    if (response.status === 401 && !renew) continue;
    if (!response.ok) throw new GuestError(response.status, Number(response.headers.get("Retry-After")));
    return response;
  }
  throw new GuestError(401);
}

function trustedSender(sender) {
  return sender.id === chrome.runtime.id && sender.tab && sender.frameId === 0 && PAGE_URL.test(sender.url ?? "");
}

/** Streams one answer to the page as raw SSE text over a port. */
async function streamAnswer(port, request) {
  const pageUrl = new URL(port.sender.url);
  pageUrl.hash = "";
  try {
    const response = await guestFetch("/v1/guest/chat", {
      method: "POST",
      body: JSON.stringify({
        message: request.question,
        page_url: pageUrl.href,
        page_title: String(request.title ?? "").slice(0, 300),
        page_text: String(request.text ?? "").slice(0, 20000),
      }),
      signal: AbortSignal.timeout(90000),
    });
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      port.postMessage({ chunk: decoder.decode(value, { stream: true }) });
    }
    port.postMessage({ end: true });
  } catch (error) {
    port.postMessage({
      error: error instanceof Error ? error.message : "The EmbAId server could not answer.",
      // A status means the server answered with a refusal worth showing as the reply.
      status: error?.status ?? null,
    });
  }
}

chrome.runtime.onConnect.addListener((port) => {
  if (port.name !== "embaid-guest-chat" || !trustedSender(port.sender)) {
    port.disconnect();
    return;
  }
  port.onMessage.addListener((request) => {
    const question = String(request?.question ?? "").trim();
    if (!question || question.length > 2000) {
      port.postMessage({ error: "Enter a question of up to 2,000 characters." });
      return;
    }
    void streamAnswer(port, { ...request, question });
  });
});

async function handleMessage(message, sender) {
  if (message.type === "embaid-site-widget") {
    await markSite(sender.tab.id, Boolean(message.present));
    return {};
  }
  if (message.type === "embaid-guest-preferences") {
    return (await readSettings()).preferences;
  }
  if (message.type === "embaid-guest-pages") {
    const site = new URL(sender.url).origin;
    const pages = (Array.isArray(message.pages) ? message.pages : [])
      .filter((page) => typeof page?.url === "string" && new URL(page.url).origin === site)
      .slice(0, 20);
    const response = await guestFetch("/v1/guest/pages", {
      method: "PUT",
      body: JSON.stringify({ site, pages }),
    });
    return await response.json();
  }
  if (message.type === "embaid-open-options") {
    await chrome.runtime.openOptionsPage();
    return {};
  }
  return { error: "unknown request" };
}

chrome.runtime.onMessage.addListener((message, sender, respond) => {
  if (!trustedSender(sender) || typeof message?.type !== "string" || !message.type.startsWith("embaid-")) {
    return false;
  }
  handleMessage(message, sender).then(respond, (error) => respond({ error: String(error?.message ?? error) }));
  return true;
});

// Forget the old Page Chat connection from version 0.1.
chrome.runtime.onInstalled.addListener(async () => {
  const storage = await privateStorage();
  await storage.remove(["connection", "acknowledgedEndpoint", "panelSize"]);
});
