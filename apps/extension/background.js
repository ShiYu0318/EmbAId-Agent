import { hostPattern, PAGE_CHAT_PATH, privateStorage } from "./connection.js";

const ACTION_TITLE = "Ask about this page";
const PAGE_URL = /^https?:\/\//;
const HTTP_ERRORS = {
  401: "The sandbox key is invalid or revoked. Check your connection settings.",
  403: "This request requires a sandbox key with no website origins configured.",
  404: "This API does not provide page chat. Update your EmbAId instance or check the address.",
  413: "The selected page text is too large.",
  422: "The question or selected page text could not be read.",
  429: "The project has reached its request limit. Try again in a moment.",
  502: "The model returned an empty answer. Try rephrasing the question.",
  503: "The project model could not answer. Check your model setup and try again.",
  504: "The model took too long to answer. Try a faster chat model in the project settings.",
};
// Specific causes reported by the API in detail.code; HTTP_ERRORS is the fallback.
const MODEL_ERRORS = {
  model_timeout: "The model timed out (over 25 seconds). Choose a faster chat model in the project settings.",
  provider_auth_failed: "The model provider rejected its API key. Check the provider key in the API’s .env file.",
  provider_rate_limited: "The model provider’s quota or rate limit was reached. Check your provider plan’s quota.",
  model_not_found: "The model provider does not recognize the chat model. Check the model name in the project settings.",
  provider_unreachable: "The API could not reach the model provider. Check the network connection.",
  provider_not_configured: "The project’s chat model provider is not configured. Set it in the project settings.",
  empty_answer: "The model returned no answer. Try asking in a different way.",
};

chrome.action.onClicked.addListener(async (tab) => {
  try {
    if (!PAGE_URL.test(tab.url ?? "")) throw new Error("unsupported page");
    await chrome.scripting.executeScript({ target: { tabId: tab.id }, files: ["overlay.js"] });
    await chrome.action.setBadgeText({ tabId: tab.id, text: "" });
    await chrome.action.setTitle({ tabId: tab.id, title: ACTION_TITLE });
  } catch {
    await chrome.action.setBadgeText({ tabId: tab.id, text: "!" });
    await chrome.action.setTitle({
      tabId: tab.id,
      title: "Page Chat is available on standard web pages. Open a website and try again.",
    });
  }
});

async function handleMessage(message, sender) {
  if (message.type === "page-chat-panel-size") {
    // Panel size is a layout preference, kept in the same trusted storage as the connection.
    const storage = await privateStorage();
    const { width, height } = message.size ?? {};
    const valid = (value) => Number.isFinite(value) && value >= 200 && value <= 4000;
    if (valid(width) && valid(height)) {
      await storage.set({ panelSize: { width: Math.round(width), height: Math.round(height) } });
    }
    const { panelSize } = await storage.get("panelSize");
    return { size: panelSize ?? null };
  }

  if (message.type === "page-chat-options") {
    await chrome.runtime.openOptionsPage();
    return {};
  }

  const storage = await privateStorage();
  const { connection } = await storage.get("connection");
  if (!connection) return { endpoint: null, error: "Connect to your EmbAId API first." };

  const { origin, key } = connection;
  const endpoint = origin + PAGE_CHAT_PATH;
  const granted = await chrome.permissions.contains({ origins: [hostPattern(origin)] });
  if (!granted) return { endpoint: null, error: "Grant access to your API in settings." };
  if (message.type === "page-chat-config") {
    const { acknowledgedEndpoint } = await storage.get("acknowledgedEndpoint");
    return { endpoint, acknowledged: acknowledgedEndpoint === endpoint };
  }

  if (message.endpoint !== endpoint) {
    return { error: "The API destination changed. Reopen Page Chat to review it before sending." };
  }
  if (message.type === "page-chat-acknowledge") {
    await storage.set({ acknowledgedEndpoint: endpoint });
    return {};
  }

  const question = message.question?.trim();
  const pageText = message.pageText?.trim();
  if (!question || question.length > 2000 || !pageText || pageText.length > 12000) {
    return { error: "Enter a question on a page with readable text." };
  }

  const url = new URL(sender.url);
  url.search = "";
  url.hash = "";
  url.username = "";
  url.password = "";
  try {
    const response = await fetch(endpoint, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-API-Key": key },
      body: JSON.stringify({ message: question, page_text: pageText, page_url: url.href }),
      credentials: "omit",
      cache: "no-store",
      redirect: "error",
      signal: AbortSignal.timeout(28000),
    });
    if (!response.ok) {
      let code;
      try {
        code = (await response.json())?.detail?.code;
      } catch {
        // Not JSON: fall back to the status code.
      }
      return {
        error: MODEL_ERRORS[code] ?? HTTP_ERRORS[response.status] ?? "The API could not answer. Try again.",
      };
    }
    const { answer } = await response.json();
    if (typeof answer !== "string" || !answer.trim()) {
      return { error: "The API returned an empty answer." };
    }
    return { answer, source: url.href };
  } catch (error) {
    if (error?.name === "TimeoutError") {
      return { error: "Your EmbAId API did not respond within 28 seconds. Check that it is running." };
    }
    return { error: "Could not reach your EmbAId API. Check the address and try again." };
  }
}

chrome.runtime.onMessage.addListener((message, sender, respond) => {
  if (
    sender.id !== chrome.runtime.id ||
    !sender.tab ||
    sender.frameId !== 0 ||
    !PAGE_URL.test(sender.url ?? "") ||
    ![
      "page-chat-config", "page-chat-options", "page-chat-send", "page-chat-acknowledge",
      "page-chat-panel-size",
    ]
      .includes(message?.type)
  ) {
    return false;
  }
  handleMessage(message, sender).then(respond, () => {
    respond({ error: "Page Chat could not complete the request. Reopen it and try again." });
  });
  return true;
});
