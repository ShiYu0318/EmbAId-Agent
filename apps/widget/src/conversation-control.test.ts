import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { EmbedOptions, StreamHandlers, Transport } from "./types";
import { ChatWidget } from "./widget";

const widgets: ChatWidget[] = [];
const done = { answered: true, confidence: null, flagged: false };
let now = 0;

beforeEach(() => {
  const attachShadow = Element.prototype.attachShadow;
  vi.spyOn(Element.prototype, "attachShadow").mockImplementation(function (this: Element, options: ShadowRootInit) {
    return attachShadow.call(this, { ...options, mode: "open" });
  });
  vi.spyOn(window, "matchMedia").mockImplementation((query) => ({
    matches: true,
    media: query,
    onchange: null,
    addListener: () => undefined,
    removeListener: () => undefined,
    addEventListener: () => undefined,
    removeEventListener: () => undefined,
    dispatchEvent: () => false,
  }));
  now = 0;
  vi.spyOn(performance, "now").mockImplementation(() => now);
  sessionStorage.clear();
  localStorage.clear();
});

afterEach(() => {
  for (const widget of widgets.splice(0)) widget.destroy();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

async function mount(overrides: Partial<EmbedOptions> = {}) {
  const widget = new ChatWidget({
    apiKey: "pub_test",
    projectId: "control",
    apiUrl: "https://example.test",
    fetchConfig: false,
    config: { locale: "en" },
    ...overrides,
  });
  widgets.push(widget);
  await widget.mount(document.body);
  return { widget, root: widget.element.shadowRoot! };
}

/** A reply the test writes piece by piece. */
function manual() {
  const calls: { handlers: StreamHandlers; conversationId: string | null }[] = [];
  const transport: Transport = (_text, conversationId, handlers) => {
    calls.push({ handlers, conversationId });
    return new Promise(() => undefined);
  };
  return { transport, calls };
}

const answering = (id = "conv-1"): Transport => async (text, _id, handlers) => {
  handlers.onConversation?.(id, `msg-${text}`);
  handlers.onToken?.(`Answer to ${text}`);
  handlers.onDone?.(done);
};

const log = (root: ShadowRoot) => root.querySelector(".log")?.textContent ?? "";
const send = (root: ShadowRoot) => root.querySelector<HTMLButtonElement>(".send")!;

describe("stopping an answer", () => {
  it("keeps what has arrived and is ready for the next question", async () => {
    const { transport, calls } = manual();
    const { widget, root } = await mount({ transport });
    expect(send(root).getAttribute("aria-label")).toBe("Send");
    void widget.ask("Refunds?");
    const { handlers } = calls[0]!;
    handlers.onConversation?.("conv-1", "msg-1");
    handlers.onToken?.("Within 30 days[1]. Then [2");
    expect(send(root).disabled).toBe(false);
    expect(send(root).getAttribute("aria-label")).toBe("Stop answering");

    now = 1000;
    send(root).click();

    expect(widget.isBusy).toBe(false);
    const answer = Array.from(root.querySelectorAll('.message[data-role="assistant"]')).at(-1)!;
    // Numbers without sources would lead nowhere.
    expect(answer.querySelector(".bubble")?.textContent).toBe("Within 30 days. Then");
    expect(answer.querySelector(".stopped-note")?.textContent).toBe("Stopped");
    expect(answer.querySelector(".feedback")).not.toBeNull();
    expect(root.querySelector(".caret")).toBeNull();
    expect(root.activeElement).toBe(root.querySelector("textarea"));

    // The rest of the reply changes nothing any more.
    handlers.onToken?.(" more");
    handlers.onDone?.(done);
    handlers.onFollowUps?.(["And then?"]);
    expect(log(root)).not.toContain("more");
    expect(root.querySelectorAll(".starter")).toHaveLength(0);

    void widget.ask("Next");
    expect(calls[1]!.conversationId).toBe("conv-1");
  });

  it("offers the question again when nothing had arrived", async () => {
    const { transport, calls } = manual();
    const { widget, root } = await mount({ transport });
    void widget.ask("Refunds?");
    calls[0]!.handlers.onStatus?.("search", {});
    now = 1000;
    send(root).click();
    expect(root.querySelector(".stopped-note")?.textContent).toBe("Stopped");

    root.querySelector<HTMLButtonElement>(".retry")!.click();

    expect(calls).toHaveLength(2);
    expect(root.querySelector(".stopped-note")).toBeNull();
    expect(root.querySelectorAll('.message[data-role="user"]')).toHaveLength(1);
  });

  it("is not triggered by a double click on send", async () => {
    const { transport } = manual();
    const { widget, root } = await mount({ transport });
    root.querySelector("textarea")!.value = "Refunds?";
    root.querySelector("textarea")!.dispatchEvent(new Event("input"));
    send(root).click();
    now = 200;
    send(root).click();
    expect(widget.isBusy).toBe(true);
  });

  it("closes the request, so the server stops writing", async () => {
    let signal: AbortSignal | undefined;
    vi.stubGlobal("fetch", vi.fn((_url: string, init: RequestInit) => {
      signal = init.signal ?? undefined;
      return new Promise((_resolve, reject) => {
        signal?.addEventListener("abort", () => reject(new DOMException("stopped", "AbortError")));
      });
    }));
    const { widget, root } = await mount();
    const asked = widget.ask("Refunds?");
    now = 1000;
    send(root).click();
    await asked;
    expect(signal?.aborted).toBe(true);
    expect(log(root)).not.toContain("Connection problem");
  });

  it("is drawn as stopped after a reload", async () => {
    const { transport, calls } = manual();
    const { widget, root } = await mount({ transport });
    void widget.ask("Refunds?");
    calls[0]!.handlers.onConversation?.("conv-1", "msg-1");
    calls[0]!.handlers.onToken?.("Within 30 days[1]");
    now = 1000;
    send(root).click();

    const after = await mount({ transport });
    expect(log(after.root)).toContain("Within 30 days");
    expect(log(after.root)).not.toContain("[1]");
    expect(after.root.querySelector(".stopped-note")).not.toBeNull();
  });
});

describe("remembering a conversation", () => {
  const browser = { locale: "en", conversationMemory: "browser" } as const;

  it("ends with the tab unless the owner says otherwise", async () => {
    const { widget } = await mount({ transport: answering() });
    await widget.ask("First");
    expect(localStorage).toHaveLength(0);
    expect(sessionStorage.length).toBeGreaterThan(0);
  });

  it("follows the visitor into a new tab for a day", async () => {
    vi.useFakeTimers({ toFake: ["Date"], now: new Date("2026-12-28T10:00:00Z") });
    const { widget } = await mount({ transport: answering(), config: browser });
    await widget.ask("First");
    sessionStorage.clear(); // a new tab starts without one

    vi.setSystemTime(new Date("2026-12-29T09:00:00Z"));
    expect(log((await mount({ transport: answering(), config: browser })).root)).toContain("Answer to First");

    vi.setSystemTime(new Date("2026-12-29T10:00:01Z"));
    expect(log((await mount({ transport: answering(), config: browser })).root)).not.toContain("First");
    expect(localStorage).toHaveLength(0);
  });

  it("clears what is kept once the owner turns it off", async () => {
    const { widget } = await mount({ transport: answering(), config: browser });
    await widget.ask("First");
    const { root } = await mount({ transport: answering() });
    expect(log(root)).not.toContain("First");
    expect(localStorage).toHaveLength(0);
  });

  it("shows what another tab added, but not while a reply is written", async () => {
    const { transport } = manual();
    const here = await mount({ transport, config: browser });
    const there = await mount({ transport: answering(), config: browser });
    const changed = () => {
      const key = Object.keys(localStorage).find((name) => name.endsWith(":transcript"))!;
      window.dispatchEvent(new StorageEvent("storage", { key }));
    };
    await there.widget.ask("First");
    changed();
    expect(log(here.root)).toContain("Answer to First");

    void here.widget.ask("Mine");
    await there.widget.ask("Second");
    changed();
    expect(log(here.root)).toContain("Mine");
    expect(log(here.root)).not.toContain("Second");
  });

  it("does not mix two conversations started at the same time", async () => {
    const { transport, calls } = manual();
    const here = await mount({ transport, config: browser });
    const there = await mount({ transport: answering("conv-there"), config: browser });
    void here.widget.ask("Mine");
    calls[0]!.handlers.onConversation?.("conv-here", "msg-1");
    await there.widget.ask("Theirs");
    calls[0]!.handlers.onToken?.("Mine is answered");
    calls[0]!.handlers.onDone?.(done);

    const later = await mount({ transport, config: browser });
    expect(log(later.root)).toContain("Theirs");
    expect(log(later.root)).not.toContain("Mine");
  });

  it("starts over on request and stays open", async () => {
    const { widget, root } = await mount({ transport: answering() });
    widget.openPanel();
    const restart = root.querySelector<HTMLButtonElement>(".restart")!;
    expect(restart.hidden).toBe(true);
    await widget.ask("First");
    expect(restart.hidden).toBe(false);

    restart.click();

    expect(log(root)).not.toContain("First");
    expect(root.querySelector<HTMLButtonElement>(".restart")!.hidden).toBe(true);
    expect(root.querySelector(".launcher")!.getAttribute("aria-expanded")).toBe("true");
    expect(root.querySelector(".launcher")!.getAttribute("aria-label")).toBe("Collapse chat");
    expect(sessionStorage).toHaveLength(0);
  });
});

describe("the server's answers", () => {
  const stream = (body: string) => new Response(body, { headers: { "Content-Type": "text/event-stream" } });

  it("starts a new conversation when the remembered one was deleted", async () => {
    const bodies: { conversation_id: string | null }[] = [];
    vi.stubGlobal("fetch", vi.fn(async (_url: string, init: RequestInit) => {
      const body = JSON.parse(String(init.body)) as { conversation_id: string | null };
      bodies.push(body);
      if (body.conversation_id === "gone") return new Response("{}", { status: 404 });
      return stream('event: conversation\ndata: {"conversation_id":"new","message_id":"m"}\n\n'
        + 'event: token\ndata: {"text":"Hello"}\n\nevent: done\ndata: {"answered":true}\n\n');
    }));
    sessionStorage.setItem(`embaid-conversation-id:${JSON.stringify(["https://example.test", "control"])}`, "gone");
    const { widget, root } = await mount();
    await widget.ask("Hi");
    expect(bodies.map((body) => body.conversation_id)).toEqual(["gone", null]);
    expect(log(root)).toContain("Hello");
  });

  it("says when messages were sent too quickly", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response("{}", { status: 429 })));
    const { widget, root } = await mount();
    await widget.ask("Hi");
    expect(log(root)).toContain("Too many messages");
    expect(log(root)).not.toContain("Connection problem");
  });

  it("does not blame the visitor's network when the month's tokens are used up", async () => {
    vi.stubGlobal("fetch", vi.fn(async () =>
      new Response(JSON.stringify({ detail: { code: "usage_limit_reached" } }), { status: 403 })));
    const { widget, root } = await mount();
    await widget.ask("Hi");
    expect(log(root)).toContain("can't answer right now");
    expect(log(root)).not.toContain("Connection problem");
  });

  it("asks why after a thumbs down, and takes the question back after a thumbs up", async () => {
    const sent: unknown[] = [];
    vi.stubGlobal("fetch", vi.fn(async (_url: string, init: RequestInit) => {
      sent.push(JSON.parse(String(init.body)));
      return new Response("{}");
    }));
    const { widget, root } = await mount({ transport: answering() });
    await widget.ask("First");
    const thumb = (value: string) => root.querySelector<HTMLButtonElement>(`.feedback [data-value="${value}"]`)!;
    expect(root.querySelector(".reasons")).toBeNull();

    thumb("down").click();
    const reasons = Array.from(root.querySelectorAll<HTMLButtonElement>(".reasons button"));
    expect(reasons.map((button) => button.textContent)).toEqual([
      "Not correct", "Incomplete", "Out of date", "Not what I asked",
    ]);
    reasons[2]!.click();
    expect(reasons[2]!.getAttribute("aria-pressed")).toBe("true");
    thumb("up").click();
    expect(root.querySelector(".reasons")).toBeNull();

    await vi.waitFor(() => expect(sent).toHaveLength(3));
    expect(sent).toEqual([{ value: "down" }, { value: "down", reason: "outdated" }, { value: "up" }]);
  });
});
