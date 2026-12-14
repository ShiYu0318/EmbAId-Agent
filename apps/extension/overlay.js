(() => {
  const PAGE_TEXT_LIMIT = 12000;
  const IGNORE = [
    "script", "style", "noscript", "template", "svg", "canvas", "iframe",
    "nav", '[role="navigation"]', "aside", "form", "button", "textarea",
    "input", "select", "footer", "[contenteditable]", "[hidden]",
    "[data-embaid-page-chat]",
  ].join(",");

  function readPage() {
    const root = document.querySelector('main, [role="main"]') ??
      document.querySelector("article") ?? document.body;
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_ELEMENT | NodeFilter.SHOW_TEXT, {
      acceptNode(node) {
        if (node.nodeType === Node.ELEMENT_NODE) {
          const style = getComputedStyle(node);
          return node.matches(IGNORE) || style.display === "none" ||
            style.contentVisibility === "hidden" || style.opacity === "0"
            ? NodeFilter.FILTER_REJECT
            : NodeFilter.FILTER_ACCEPT;
        }
        return NodeFilter.FILTER_ACCEPT;
      },
    });
    const range = document.createRange();
    const chunks = [];
    let length = 0;
    let visited = 0;
    for (
      let node = walker.nextNode();
      node && length < PAGE_TEXT_LIMIT && visited < 20000;
      node = walker.nextNode()
    ) {
      visited += 1;
      if (node.nodeType !== Node.TEXT_NODE || !node.data.trim()) continue;
      if (getComputedStyle(node.parentElement).visibility !== "visible") continue;
      range.selectNodeContents(node);
      if (!Array.from(range.getClientRects()).some(({ width, height }) => width > 0 && height > 0)) {
        continue;
      }
      const text = node.data.replace(/\s+/g, " ").trim();
      chunks.push(text);
      length += text.length + 1;
    }
    return chunks.join(" ").slice(0, PAGE_TEXT_LIMIT).replace(/[\uD800-\uDBFF]$/, "").trim();
  }

  if (globalThis.embaidPageChat?.host.isConnected) {
    globalThis.embaidPageChat.focus();
    return;
  }

  const previousFocus = document.activeElement;
  const host = document.createElement("div");
  host.dataset.embaidPageChat = "";
  const shadow = host.attachShadow({ mode: "closed" });
  const sheet = new CSSStyleSheet();
  sheet.replaceSync([
    ":host { all: initial !important; position: fixed !important; z-index: 2147483647 !important; right: 1rem !important; bottom: 1rem !important; }",
    "* { box-sizing: border-box; }",
    "section { position: relative; display: flex; flex-direction: column; width: min(23rem, calc(100vw - 2rem)); max-width: calc(100vw - 2rem); max-height: calc(100dvh - 2rem); overflow: hidden; border: 1px solid #64748b; border-radius: 16px; color: #f8fafc; background: #172033; box-shadow: 0 12px 40px #0007; font: 14px/1.5 system-ui, sans-serif; color-scheme: dark; }",
    "#content { flex: 1; min-height: 0; overflow: auto; padding: 1rem; }",
    "header { display: flex; align-items: center; justify-content: space-between; gap: 1rem; }",
    "h2, p { margin: 0; }",
    "h2 { font-size: 1.05rem; }",
    "#disclosure { margin: .65rem 0; color: #cbd5e1; overflow-wrap: anywhere; }",
    "#destination { border: none; padding: 0; color: #cbd5e1; text-align: start; text-decoration: underline dotted; }",
    "#destination svg { width: 1em; height: 1em; margin-inline-end: .3em; vertical-align: -.125em; }",
    "#acknowledge { margin-top: .4rem; }",
    "#resize { position: absolute; top: 3px; left: 3px; width: 16px; height: 16px; padding: 0; border: none; border-radius: 13px 0 0 0; border-top: 2px solid #94a3b8; border-left: 2px solid #94a3b8; cursor: nwse-resize; touch-action: none; }",
    "#resize:hover, #resize:focus-visible { border-color: #a4c5ff; }",
    "label { display: block; margin-bottom: .25rem; }",
    "input { width: 100%; font: inherit; background: #101727; color: inherit; border: 1px solid #64748b; border-radius: 8px; padding: .55rem; }",
    "button { font: inherit; color: inherit; background: none; border: 1px solid #64748b; border-radius: 8px; padding: .35rem .7rem; cursor: pointer; }",
    "button[type=submit] { color: #111827; background: #a4c5ff; border-color: transparent; font-weight: 650; }",
    "button:disabled { opacity: .55; cursor: default; }",
    "button:focus-visible, input:focus-visible, a:focus-visible { outline: 2px solid #a4c5ff; outline-offset: 2px; }",
    "#actions { display: flex; gap: .5rem; flex-wrap: wrap; margin-top: .6rem; }",
    "#result, #status { overflow-wrap: anywhere; }",
    "#status:not(:empty), #result:not([hidden]) { margin-top: .75rem; }",
    "#answer { white-space: pre-wrap; }",
    "a { color: #a4c5ff; }",
  ].join("\n"));
  shadow.adoptedStyleSheets = [sheet];
  function element(tag, attributes = {}, text) {
    const node = document.createElement(tag);
    for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, value);
    if (text) node.textContent = text;
    return node;
  }

  function lockIcon() {
    const ns = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(ns, "svg");
    const attributes = {
      viewBox: "0 0 24 24", fill: "none", stroke: "currentColor", "stroke-width": "2",
      "stroke-linecap": "round", "stroke-linejoin": "round", "aria-hidden": "true", focusable: "false",
    };
    for (const [name, value] of Object.entries(attributes)) svg.setAttribute(name, value);
    const body = document.createElementNS(ns, "rect");
    for (const [name, value] of Object.entries({ x: "5", y: "11", width: "14", height: "10", rx: "2" })) {
      body.setAttribute(name, value);
    }
    const shackle = document.createElementNS(ns, "path");
    shackle.setAttribute("d", "M8 11V7a4 4 0 0 1 8 0v4");
    svg.append(body, shackle);
    return svg;
  }

  const panel = element("section", { "aria-labelledby": "title" });
  const header = element("header");
  const title = element("h2", { id: "title" }, "Ask this page");
  const close = element("button", { type: "button", "aria-label": "Close Page Chat" }, "×");
  header.append(title, close);
  const resize = element("button", {
    type: "button", id: "resize", title: "Drag to resize",
    "aria-label": "Resize panel. Arrow keys change the size.",
  });
  const disclosure = element("div", { id: "disclosure" });
  const destination = element("button", {
    type: "button", id: "destination", "aria-expanded": "false", "aria-controls": "notice", hidden: "",
  });
  const notice = element("p", { id: "notice" }, "Checking your EmbAId connection…");
  const acknowledge = element("button", { type: "button", id: "acknowledge", hidden: "" }, "Got it");
  disclosure.append(destination, notice, acknowledge);
  const form = element("form");
  const question = element("input", { id: "question", maxlength: "2000", required: "" });
  const actions = element("div", { id: "actions" });
  const send = element("button", { type: "submit", disabled: "" }, "Send");
  const settings = element("button", { type: "button" }, "API settings");
  actions.append(send, settings);
  form.append(element("label", { for: "question" }, "Question"), question, actions);
  const status = element("p", { id: "status", role: "status" });
  const result = element("div", { id: "result", "aria-live": "polite", hidden: "" });
  const answer = element("p", { id: "answer" });
  const source = element("a", { target: "_blank", rel: "noreferrer" }, "Source page");
  result.append(answer, source);
  // Only the content scrolls, so the resize handle stays pinned to the panel frame.
  const content = element("div", { id: "content" });
  content.append(header, disclosure, form, status, result);
  panel.append(resize, content);
  shadow.append(panel);
  let endpoint;

  const focus = () => (endpoint ? question : settings).focus();
  globalThis.embaidPageChat = { host, focus };
  document.documentElement.append(host);
  focus();

  function dismiss() {
    host.remove();
    delete globalThis.embaidPageChat;
    previousFocus?.focus();
  }

  close.addEventListener("click", (event) => {
    if (event.isTrusted) dismiss();
  });
  panel.addEventListener("keydown", (event) => {
    if (event.key === "Escape") {
      event.stopPropagation();
      dismiss();
    }
  });
  settings.addEventListener("click", async (event) => {
    if (!event.isTrusted) return;
    try {
      const reply = await chrome.runtime.sendMessage({ type: "page-chat-options" });
      if (reply.error) status.textContent = reply.error;
    } catch {
      status.textContent = "Open the extension’s Options page from Chrome’s extensions menu.";
    }
  });

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (!event.isTrusted || !endpoint || send.disabled || !question.value.trim()) return;
    const pageText = readPage();
    if (!pageText) {
      status.textContent = "No readable text was found on this page.";
      return;
    }
    const pageAtSend = location.pathname + location.search;
    send.disabled = true;
    result.hidden = true;
    status.textContent = "Reading the page and preparing an answer…";
    try {
      const reply = await chrome.runtime.sendMessage({
        type: "page-chat-send",
        endpoint,
        question: question.value,
        pageText,
      });
      if (reply.error) {
        status.textContent = reply.error;
        return;
      }

      if (pageAtSend !== location.pathname + location.search) {
        status.textContent = "The page changed while the answer was prepared. Send a new question.";
        return;
      }
      status.textContent = "";
      answer.textContent = reply.answer;
      source.href = reply.source;
      result.hidden = false;
    } catch {
      status.textContent = "The connection ended. Reopen Page Chat and try again.";
    } finally {
      send.disabled = false;
    }
  });

  // The panel is pinned to the bottom-right corner, so the handle sits top-left: dragging up
  // and left makes it larger. The size is clamped to the viewport and remembered.
  const MIN_WIDTH = 320;
  const MIN_HEIGHT = 220;
  const MARGIN = 32;
  const KEY_STEP = 24;

  function applySize(width, height) {
    const maxWidth = Math.max(MIN_WIDTH, innerWidth - MARGIN);
    const maxHeight = Math.max(MIN_HEIGHT, innerHeight - MARGIN);
    const w = Math.round(Math.min(Math.max(width, MIN_WIDTH), maxWidth));
    const h = Math.round(Math.min(Math.max(height, MIN_HEIGHT), maxHeight));
    panel.style.width = w + "px";
    panel.style.height = h + "px";
    return { width: w, height: h };
  }

  function saveSize(size) {
    chrome.runtime.sendMessage({ type: "page-chat-panel-size", size }).catch(() => {});
  }

  let drag = null;
  resize.addEventListener("pointerdown", (event) => {
    if (!event.isTrusted || event.button !== 0) return;
    const rect = panel.getBoundingClientRect();
    drag = { x: event.clientX, y: event.clientY, width: rect.width, height: rect.height, size: null };
    resize.setPointerCapture(event.pointerId);
    event.preventDefault();
  });
  resize.addEventListener("pointermove", (event) => {
    if (!drag) return;
    drag.size = applySize(
      drag.width + (drag.x - event.clientX),
      drag.height + (drag.y - event.clientY),
    );
  });
  const endDrag = () => {
    if (drag?.size) saveSize(drag.size);
    drag = null;
  };
  resize.addEventListener("pointerup", endDrag);
  resize.addEventListener("pointercancel", endDrag);
  resize.addEventListener("keydown", (event) => {
    const delta = {
      ArrowLeft: [KEY_STEP, 0], ArrowRight: [-KEY_STEP, 0],
      ArrowUp: [0, KEY_STEP], ArrowDown: [0, -KEY_STEP],
    }[event.key];
    if (!event.isTrusted || !delta) return;
    event.preventDefault();
    const rect = panel.getBoundingClientRect();
    saveSize(applySize(rect.width + delta[0], rect.height + delta[1]));
  });

  chrome.runtime.sendMessage({ type: "page-chat-panel-size" }).then((reply) => {
    if (reply?.size) applySize(reply.size.width, reply.size.height);
  }).catch(() => {});

  // The full notice shows until the user acknowledges it for this destination. After that a
  // one-line summary keeps the destination visible before Send and expands to the full notice.
  function showNotice(expanded) {
    notice.hidden = !expanded;
    destination.setAttribute("aria-expanded", String(expanded));
  }

  function collapseNotice() {
    acknowledge.hidden = true;
    destination.hidden = false;
    showNotice(false);
  }

  destination.addEventListener("click", (event) => {
    if (event.isTrusted) showNotice(notice.hidden);
  });

  acknowledge.addEventListener("click", async (event) => {
    if (!event.isTrusted || !endpoint) return;
    collapseNotice();
    destination.focus();
    try {
      await chrome.runtime.sendMessage({ type: "page-chat-acknowledge", endpoint });
    } catch {
      // Not remembered; the full notice shows again next time.
    }
  });

  chrome.runtime.sendMessage({ type: "page-chat-config" }).then((reply) => {
    endpoint = reply.endpoint;
    if (endpoint) {
      notice.textContent = "Send shares your question and this page’s readable text and URL with " +
        endpoint + " and the project’s model provider.";
      destination.replaceChildren(lockIcon(), "Sends to " + new URL(endpoint).origin);
      if (reply.acknowledged) collapseNotice();
      else acknowledge.hidden = false;
      send.disabled = false;
      if (shadow.activeElement === settings) focus();
    } else {
      notice.textContent = reply.error;
    }
  }).catch(() => {
    notice.textContent = "Could not check the connection. Reopen Page Chat or check API settings.";
  });
})();
