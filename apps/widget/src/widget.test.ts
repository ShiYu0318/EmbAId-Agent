import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ServerError } from "./types";
import type { EmbedOptions, StreamHandlers, Transport } from "./types";
import { ChatWidget, OPEN_EVENT } from "./widget";

const done = { answered: true, confidence: null, flagged: false };
const starters = ["Who wrote this?", "How do I get started?", "Where is the SDK?"];
const widgets: ChatWidget[] = [];

beforeEach(() => {
  const attachShadow = Element.prototype.attachShadow;
  vi.spyOn(Element.prototype, "attachShadow").mockImplementation(function (
    this: Element,
    options: ShadowRootInit,
  ) {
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
  sessionStorage.clear();
});

afterEach(() => {
  for (const widget of widgets.splice(0)) widget.destroy();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

async function mount(transport?: Transport, overrides: Partial<EmbedOptions> = {}) {
  const widget = new ChatWidget({
    apiKey: "pub_test",
    projectId: "test-project",
    apiUrl: "https://example.test",
    fetchConfig: false,
    mode: "inline",
    config: { starterQuestions: starters, locale: "en" },
    ...(transport ? { transport } : {}),
    ...overrides,
  });
  widgets.push(widget);
  await widget.mount(document.body);
  const root = widget.element.shadowRoot!;
  return { widget, root };
}

function suggestions(root: ShadowRoot): string[] {
  return Array.from(root.querySelectorAll(".starter"), (button) => button.textContent ?? "");
}

function lastBubble(root: ShadowRoot): string {
  return Array.from(root.querySelectorAll(".bubble")).at(-1)?.textContent ?? "";
}

function click(root: ShadowRoot, selector: string, text?: string) {
  const button = Array.from(root.querySelectorAll<HTMLButtonElement>(selector))
    .find((element) => text === undefined || element.textContent === text);
  expect(button, `missing button ${text ?? selector}`).toBeDefined();
  button!.click();
}

describe("conversation starter questions", () => {
  it("keeps unused starters after each suggested question and hides them after a successful typed question", async () => {
    const transport = vi.fn<Transport>(async (text, _id, handlers) => {
      handlers.onToken?.(`Reply to: ${text}`);
      handlers.onDone?.(done);
    });
    const { widget, root } = await mount(transport);

    expect(suggestions(root)).toEqual(starters);
    click(root, ".starter", starters[0]);
    expect(suggestions(root)).toEqual(starters.slice(1));
    click(root, ".starter", starters[1]);
    expect(suggestions(root)).toEqual(starters.slice(2));

    await widget.ask("My own question");
    expect(suggestions(root)).toEqual([]);
    expect(transport.mock.calls.map(([text]) => text)).toEqual([
      starters[0], starters[1], "My own question",
    ]);
    widget.reset();
    expect(suggestions(root)).toEqual(starters);
  });

  it("keeps model clarification choices separate from the remaining starters", async () => {
    const { root } = await mount(async (text, _id, handlers) => {
      handlers.onToken?.("Reply");
      if (text === starters[0]) handlers.onQuickReplies?.(["Personal", "Business"]);
      handlers.onDone?.(done);
    });

    click(root, ".starter", starters[0]);
    expect(suggestions(root)).toEqual([...starters.slice(1), "Personal", "Business"]);
    click(root, ".starter", "Personal");
    expect(suggestions(root)).toEqual(starters.slice(1));
  });

  it("preserves suggestions on failure and consumes a retried starter only on success", async () => {
    let fail = true;
    const { root } = await mount(async (_text, _id, handlers) => {
      if (fail) {
        handlers.onError?.(new Error("network"));
        return;
      }
      handlers.onToken?.("Reply");
      handlers.onDone?.(done);
    });

    click(root, ".starter", starters[0]);
    expect(suggestions(root)).toEqual(starters);
    fail = false;
    click(root, ".retry");
    expect(suggestions(root)).toEqual(starters.slice(1));
  });

  it("links each number to its source and names the page", async () => {
    const { root } = await mount(async (_text, _id, handlers) => {
      handlers.onToken?.("Seven days[1]. Shipping is free[2]. Not a source [3].");
      handlers.onCitations?.([
        { chunkId: "a", documentId: "d", title: "Returns", url: "https://example.test/returns", snippet: "7 days" },
        { chunkId: "b", documentId: "e", title: "Handbook", url: null, snippet: "free", page: 4, pageEnd: 5 },
      ]);
      handlers.onDone?.(done);
    });
    click(root, ".starter", starters[0]);

    const [link, button, ...rest] = Array.from(root.querySelectorAll<HTMLElement>(".cite > *"));
    expect(rest).toEqual([]);
    expect(link?.getAttribute("href")).toBe("https://example.test/returns");
    expect(link?.getAttribute("rel")).toContain("noopener");
    expect(button?.getAttribute("aria-label")).toBe("Source 2: Handbook · p. 4–5");
    expect(lastBubble(root)).toContain("Not a source [3].");
    // A source without an address opens the list, where its page is shown.
    expect(root.querySelector(".sources-toggle")?.getAttribute("aria-expanded")).toBe("false");
    button?.click();
    expect(root.querySelector(".sources-toggle")?.getAttribute("aria-expanded")).toBe("true");
    expect(root.querySelector(".citations")?.textContent).toContain("Handbook · p. 4–5");
  });

  it("tells a failing assistant apart from a lost connection", async () => {
    let error: Error = new ServerError("quota reached", "provider_rate_limited");
    const { root } = await mount(async (_text, _id, handlers) => handlers.onError?.(error));

    click(root, ".starter", starters[0]);
    expect(lastBubble(root)).toContain("can't answer right now");
    // The cause is for the site's owner, not for visitors.
    expect(root.textContent).not.toContain("quota");
    error = new Error("offline");
    click(root, ".retry");
    expect(lastBubble(root)).toContain("Connection problem");
  });

  it("uses the same composing footer in floating and inline layouts", async () => {
    for (const mode of ["floating", "inline"] as const) {
      const { root } = await mount(async () => undefined, { mode });
      const tray = root.querySelector(".suggestions");
      expect(tray?.nextElementSibling).toBe(root.querySelector(".composer"));
      expect(tray?.parentElement).toBe(root.querySelector(".composer-footer"));
    }
  });

  it("retains starters if the transport completes without a visible reply", async () => {
    const { root } = await mount(async (_text, _id, handlers) => {
      handlers.onDone?.(done);
    });

    click(root, ".starter", starters[0]);
    expect(suggestions(root)).toEqual(starters);
  });

  it("opens the floating panel for a host action", async () => {
    const { widget, root } = await mount(async () => undefined, { mode: "floating" });
    expect(root.querySelector(".panel")?.getAttribute("data-open")).toBe("false");
    widget.openPanel();
    expect(root.querySelector(".panel")?.getAttribute("data-open")).toBe("true");
    expect(root.querySelector(".launcher")?.getAttribute("aria-expanded")).toBe("true");
  });

  it("opens when the extension asks on the document, until it is destroyed", async () => {
    const { widget, root } = await mount(async () => undefined, { mode: "floating" });
    document.dispatchEvent(new Event(OPEN_EVENT));
    expect(root.querySelector(".panel")?.getAttribute("data-open")).toBe("true");

    const inline = await mount(async () => undefined, { mode: "inline" });
    expect(() => document.dispatchEvent(new Event(OPEN_EVENT))).not.toThrow();
    inline.widget.destroy();

    widget.destroy();
    root.querySelector(".panel")?.setAttribute("data-open", "false");
    document.dispatchEvent(new Event(OPEN_EVENT));
    expect(root.querySelector(".panel")?.getAttribute("data-open")).toBe("false");
  });
});

describe("turn isolation", () => {
  it("leaves no stale typing or reply in a reset conversation", async () => {
    vi.useFakeTimers();
    const callbacks: StreamHandlers[] = [];
    const completions: (() => void)[] = [];
    const { widget, root } = await mount((_text, _id, handlers) => {
      callbacks.push(handlers);
      return new Promise<void>((resolve) => completions.push(resolve));
    });

    const old = widget.ask("Old question");
    widget.reset();
    await vi.advanceTimersByTimeAsync(500);
    expect(root.querySelector(".typing")).toBeNull();
    const current = widget.ask("Current question");
    callbacks[0]!.onConversation?.("old-conversation", "old-message");
    callbacks[0]!.onToken?.("Old answer");
    callbacks[0]!.onDone?.(done);
    completions[0]!();
    await old;
    expect(widget.isBusy).toBe(true);
    expect(root.querySelector(".log")?.textContent).not.toContain("Old answer");

    callbacks[1]!.onToken?.("Current answer");
    callbacks[1]!.onDone?.(done);
    completions[1]!();
    await current;
    expect(root.querySelector(".log")?.textContent).toContain("Current answer");
  });

  it("keeps stored conversations scoped to the API and project", async () => {
    const first = await mount(async (_text, _id, handlers) => {
      handlers.onConversation?.("first-conversation", "message");
      handlers.onToken?.("Reply");
      handlers.onDone?.(done);
    }, { persist: true, projectId: "first" });
    await first.widget.ask("First");

    const transport = vi.fn<Transport>(async (_text, _id, handlers) => {
      handlers.onToken?.("Reply");
      handlers.onDone?.(done);
    });
    const second = await mount(transport, { persist: true, projectId: "second" });
    await second.widget.ask("Second");
    const firstAgain = await mount(transport, { persist: true, projectId: "first" });
    await firstAgain.widget.ask("Follow-up");
    const otherApi = await mount(transport, { persist: true, projectId: "first", apiUrl: "https://other.test" });
    await otherApi.widget.ask("Other API");

    expect(transport.mock.calls.map(([, id]) => id)).toEqual([null, "first-conversation", null]);
  });

  it("redraws the stored conversation after a reload", async () => {
    const answer = async (text: string, _id: string | null, handlers: Parameters<Transport>[2]) => {
      handlers.onConversation?.("kept-conversation", `message-${text}`);
      handlers.onToken?.(`Answer to ${text}`);
      handlers.onCitations?.([{ chunkId: "c1", documentId: "d1", title: "Fees page", url: null, snippet: "" }]);
      handlers.onDone?.(done);
    };
    const before = await mount(answer, { persist: true, projectId: "reload" });
    await before.widget.ask("Tuition?");
    await before.widget.ask("Deadline?");

    const after = await mount(answer, { persist: true, projectId: "reload" });
    const log = after.root.querySelector(".log")?.textContent ?? "";

    expect(log).toContain("Tuition?");
    expect(log).toContain("Answer to Deadline?");
    expect(log).toContain("Fees page");
    expect(after.root.querySelectorAll(".tray button").length).toBe(0);
  });

  it("forgets the transcript when the conversation is reset", async () => {
    const answer: Transport = async (_text, _id, handlers) => {
      handlers.onConversation?.("reset-conversation", "message");
      handlers.onToken?.("Old answer");
      handlers.onDone?.(done);
    };
    const before = await mount(answer, { persist: true, projectId: "reset" });
    await before.widget.ask("Old question");
    before.widget.reset();

    const after = await mount(answer, { persist: true, projectId: "reset" });

    expect(after.root.querySelector(".log")?.textContent).not.toContain("Old answer");
  });
});

describe("completed network replies", () => {
  it("reports completed answers to the host and lets visitors retry an interrupted response", async () => {
    const fetch = vi.fn()
      .mockImplementationOnce(async () => new Response('event: token\ndata: {"text":"Partial"}\n\n'))
      .mockImplementationOnce(async () => new Response(
        'event: token\ndata: {"text":"Full reply"}\n\nevent: done\ndata: {"answered":true}\n\n',
      ));
    vi.stubGlobal("fetch", fetch);
    const { root, widget } = await mount();
    const onAnswer = vi.fn();
    widget.element.addEventListener("embaid:answer-completed", onAnswer);

    await widget.ask("My question");
    expect(root.querySelector(".retry")).not.toBeNull();
    expect(suggestions(root)).toEqual(starters);
    expect(onAnswer).not.toHaveBeenCalled();

    click(root, ".retry");
    await vi.waitFor(() => expect(onAnswer).toHaveBeenCalledOnce());
    expect(onAnswer.mock.calls[0]![0].detail).toEqual({ projectId: "test-project" });
    expect(root.querySelector(".log")?.textContent).toContain("Full reply");
    expect(suggestions(root)).toEqual([]);
  });
});

describe("thinking steps", () => {
  it("labels a direct reply to small talk without the not-enough-evidence warning", async () => {
    const { widget, root } = await mount(async (_text, _id, handlers) => {
      handlers.onStatus?.("understand", {});
      handlers.onStatus?.("direct", { intent: "greeting" });
      handlers.onToken?.("Hi! What can I help you with?");
      handlers.onDone?.(done);
    });

    await widget.ask("Hello");

    const steps = Array.from(root.querySelectorAll(".step"), (step) => step.textContent);
    expect(steps).toEqual(["Understanding your question", "Small talk, no search needed"]);
    expect(root.querySelector(".thought")?.getAttribute("data-state")).toBe("done");
  });

  it("shows a retry round as its own step, without the not-enough-evidence warning", async () => {
    const { widget, root } = await mount(async (_text, _id, handlers) => {
      handlers.onStatus?.("understand", {});
      handlers.onStatus?.("search", { query: "Sukayo reward" });
      handlers.onStatus?.("rerank", { candidates: 4 });
      handlers.onStatus?.("retry", { round: 2, confidence: 0.12, threshold: 0.35 });
      handlers.onStatus?.("search", { query: "brass whistle Captain Hana", round: 2 });
      handlers.onStatus?.("rerank", { candidates: 6, round: 2 });
      handlers.onStatus?.("compose", { sources: 2, confidence: 0.81 });
      handlers.onToken?.("A brass whistle from Captain Hana.");
      handlers.onDone?.(done);
    });

    await widget.ask("What did Sukayo get?");

    const steps = Array.from(root.querySelectorAll(".step"), (step) => step.textContent);
    expect(steps[3]).toBe("Not enough yet, searching againBest match 0.12, below threshold 0.35");
    expect(steps[4]).toContain("brass whistle Captain Hana");
    expect(root.querySelector(".thought")?.getAttribute("data-state")).toBe("done");
  });
});

describe("follow-up suggestions", () => {
  const citation = (n: number) => ({
    chunkId: `c${n}`,
    documentId: `d${n}`,
    title: `Source ${n}`,
    url: `https://example.test/${n}`,
    snippet: "",
  });

  it("offer the next two questions in place of the starters, folding while a reply is written", async () => {
    let release = (): void => undefined;
    const { widget, root } = await mount(async (text, _id, handlers) => {
      handlers.onToken?.(`Reply to: ${text}`);
      if (text === "Next A?") await new Promise<void>((resolve) => { release = resolve; });
      handlers.onDone?.(done);
      handlers.onFollowUps?.(text === "First" ? ["Next A?", "Next B?"] : ["Then C?", "Then D?"]);
    });

    await widget.ask("First");
    expect(suggestions(root)).toEqual(["Next A?", "Next B?"]);
    const box = root.querySelector(".suggestions")!;
    expect(box.getAttribute("data-folded")).toBe("false");

    click(root, ".starter", "Next A?");
    expect(box.getAttribute("data-folded")).toBe("true");
    release();
    await vi.waitFor(() => expect(suggestions(root)).toEqual(["Then C?", "Then D?"]));
    expect(box.getAttribute("data-folded")).toBe("false");
  });

  it("ignore suggestions that arrive after a newer question was sent", async () => {
    const late: Array<() => void> = [];
    const { widget, root } = await mount(async (text, _id, handlers) => {
      handlers.onToken?.("Reply");
      handlers.onDone?.(done);
      late.push(() => handlers.onFollowUps?.([`After ${text}?`, "Other?"]));
    });

    await widget.ask("One");
    await widget.ask("Two");
    late[0]!();
    expect(suggestions(root)).not.toContain("After One?");
    late[1]!();
    expect(suggestions(root)).toEqual(["After Two?", "Other?"]);
  });

  it("shows no score when the chat model judged the evidence", async () => {
    const { widget, root } = await mount(async (_text, _id, handlers) => {
      handlers.onConversation?.("conv-1", "msg-1");
      handlers.onStatus?.("retry", { round: 2, confidence: null, threshold: 0.35 });
      handlers.onStatus?.("abstain", { confidence: null, threshold: 0.35 });
      handlers.onToken?.("I could not find that.");
      handlers.onDone?.({ answered: false, confidence: null, flagged: true });
    });

    await widget.ask("Question");

    const steps = Array.from(root.querySelectorAll(".step"), (step) => step.textContent);
    expect(steps).toEqual(["Not enough yet, searching again", "Not enough evidence to answer"]);
    expect(root.querySelector(".thought")?.getAttribute("data-state")).toBe("warn");
    expect(root.querySelector(".confidence")).toBeNull();
    expect(root.querySelector(".meta-row .feedback")).not.toBeNull();
  });

  it("gather confidence, folded sources and feedback in one footer row", async () => {
    const { widget, root } = await mount(async (_text, _id, handlers) => {
      handlers.onConversation?.("conv-1", "msg-1");
      handlers.onToken?.("Answer");
      handlers.onCitations?.([citation(1), citation(2), citation(3)]);
      handlers.onDone?.({ answered: true, confidence: 0.86, flagged: false });
    });

    await widget.ask("Question");

    const footer = root.querySelector(".meta-row")!;
    expect(footer.querySelector(".confidence")?.textContent).toContain("86%");
    const toggle = footer.querySelector<HTMLButtonElement>("button.sources-toggle")!;
    expect(toggle.textContent).toContain("3 sources");
    expect(toggle.getAttribute("aria-expanded")).toBe("false");
    expect(footer.querySelectorAll(".feedback button")).toHaveLength(2);

    const panel = root.getElementById(toggle.getAttribute("aria-controls")!)!;
    expect(panel.hasAttribute("inert")).toBe(true);
    toggle.click();
    expect(toggle.getAttribute("aria-expanded")).toBe("true");
    expect(panel.hasAttribute("inert")).toBe(false);
    expect(panel.querySelectorAll("a.citation")).toHaveLength(3);
  });
});

describe("branding", () => {
  it("links the EmbAId name to the official site in a new tab", async () => {
    const { root } = await mount(async () => undefined);

    const link = root.querySelector<HTMLAnchorElement>(".branding a.brand")!;
    expect(link.textContent).toBe("EmbAId");
    expect(link.getAttribute("href")).toBe("https://embaid-agent.vercel.app");
    expect(link.getAttribute("target")).toBe("_blank");
    expect(link.getAttribute("rel")).toBe("noopener noreferrer");
  });
});

describe("appearance", () => {
  const launcher = {
    kind: "icon" as const,
    icon: "chat" as const,
    emoji: "",
    color: null,
    mascotUrl: null,
    mascotSize: 120,
  };
  const floating = (config: Record<string, unknown>) =>
    mount(async () => undefined, {
      mode: "floating",
      config: { starterQuestions: starters, locale: "en", ...config },
    });

  it("shows an emoji launcher in its own colour", async () => {
    const { root } = await floating({ launcher: { ...launcher, kind: "emoji", emoji: "🦊", color: "#ff8800" } });

    const button = root.querySelector<HTMLElement>(".launcher")!;
    expect(button.querySelector(".launcher-emoji")?.textContent).toBe("🦊");
    expect(root.querySelector<HTMLElement>(".root")!.style.getPropertyValue("--paw-launcher")).toBe("#ff8800");
  });

  it("stands a mascot on the page instead of a round button", async () => {
    const { root } = await floating({
      launcher: { ...launcher, kind: "mascot", mascotUrl: "https://cdn.example.com/fox.png", mascotSize: 150 },
    });

    const button = root.querySelector<HTMLElement>(".launcher")!;
    expect(button.classList.contains("mascot")).toBe(true);
    expect(button.querySelector("img")?.getAttribute("src")).toBe("https://cdn.example.com/fox.png");
    expect(root.querySelector<HTMLElement>(".root")!.getAttribute("data-launcher")).toBe("mascot");
    expect(root.querySelector<HTMLElement>(".root")!.style.getPropertyValue("--paw-mascot")).toBe("150px");
  });

  it("picks readable text for a custom panel background", async () => {
    const dark = await floating({ panelBackground: "#1b1b3a" });
    expect(dark.widget.element.getAttribute("data-theme")).toBe("dark");
    expect(dark.root.querySelector<HTMLElement>(".root")!.style.getPropertyValue("--paw-surface")).toBe("#1b1b3a");

    const light = await floating({ panelBackground: "#fdf6e3", theme: "dark" });
    expect(light.widget.element.getAttribute("data-theme")).toBe("light");
  });

  it("puts dark text on a light accent colour", async () => {
    const { root } = await floating({ primaryColor: "#ffe14d" });
    expect(root.querySelector<HTMLElement>(".root")!.style.getPropertyValue("--paw-on-primary")).toBe("#1d1c22");
  });

  it("resizes from its inner corner and remembers the size", async () => {
    localStorage.clear();
    const first = await floating({ windowSize: { width: 400, height: 640 } });
    const handle = first.root.querySelector<HTMLElement>(".resize-handle")!;
    expect(handle.getAttribute("role")).toBe("separator");

    handle.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowLeft", bubbles: true }));
    handle.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowUp", bubbles: true }));
    const panel = first.root.querySelector<HTMLElement>(".panel")!;
    expect(panel.style.getPropertyValue("--paw-w")).toBe("420px");
    expect(panel.style.getPropertyValue("--paw-h")).toBe("660px");

    const second = await floating({ windowSize: { width: 400, height: 640 } });
    expect(second.root.querySelector<HTMLElement>(".panel")!.style.getPropertyValue("--paw-w")).toBe("420px");
  });

  it("offers no resize handle inline", async () => {
    const { root } = await mount(async () => undefined);
    expect(root.querySelector(".resize-handle")).toBeNull();
  });
});

describe("WebMCP question drafts", () => {
  type Tool = {
    execute(input: { question: string }, options?: { signal: AbortSignal }): Promise<string>;
  };

  function install() {
    const registerTool = vi.fn<(_tool: Tool, _options: { signal: AbortSignal }) => Promise<void>>()
      .mockResolvedValue(undefined);
    Object.defineProperty(document, "modelContext", { configurable: true, value: { registerTool } });
    return registerTool;
  }

  afterEach(() => {
    Reflect.deleteProperty(document, "modelContext");
  });

  it("registers only on opt-in and stages an editable draft until the visitor submits", async () => {
    const register = install();
    await mount();
    expect(register).not.toHaveBeenCalled();
    const transport = vi.fn<Transport>(async () => undefined);
    const { root } = await mount(transport, { mode: "floating", webMcp: true });
    const [tool] = register.mock.calls[0]!;
    expect(tool).toMatchObject({ name: "embaid_draft_question" });
    const input = root.querySelector("textarea")!;
    await tool.execute({ question: "課程如何加選？" });
    expect(root.querySelector(".panel")?.getAttribute("data-open")).toBe("true");
    expect(input.value).toBe("課程如何加選？");
    expect(transport).not.toHaveBeenCalled();
    input.value = "visitor edit";
    await tool.execute({ question: "replacement" });
    expect(input.value).toBe("visitor edit");
    expect(transport).not.toHaveBeenCalled();
    click(root, ".send");
    expect(transport.mock.calls[0]?.[0]).toBe("visitor edit");
  });

  it("handles cancellation, invalid text, rerenders and cleanup without leaking drafts", async () => {
    const register = install();
    const { widget, root } = await mount(undefined, { webMcp: true });
    const [tool, { signal }] = register.mock.calls[0]!;
    const abort = new AbortController();
    abort.abort();
    await tool.execute({ question: "cancelled" }, { signal: abort.signal });
    await tool.execute({ question: "  " });
    await tool.execute({ question: "x".repeat(4001) });
    expect(root.querySelector("textarea")!.value).toBe("");
    widget.reset();
    const input = root.querySelector("textarea")!;
    input.value = " ";
    expect(await tool.execute({ question: "replacement" })).not.toContain("replacement");
    expect(input.value).toBe(" ");
    input.value = "";
    await tool.execute({ question: "new" });
    expect(input.value).toBe("new");
    expect(register).toHaveBeenCalledTimes(1);
    widget.destroy();
    expect(signal.aborted).toBe(true);
    input.value = "";
    await tool.execute({ question: "stale" });
    expect(input.value).toBe("");
  });

  it("does not revive a widget destroyed while loading configuration", async () => {
    const register = install();
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ ok: false }));
    const widget = new ChatWidget({
      apiKey: "pub_test", projectId: "test", apiUrl: "https://example.test", webMcp: true,
    });
    const pending = widget.mount(document.body);
    widget.destroy();
    await pending;
    expect(widget.element.isConnected).toBe(false);
    expect(register).not.toHaveBeenCalled();
  });

  it("leaves the composer untouched during an active reply", async () => {
    const register = install();
    let complete!: () => void;
    const { widget, root } = await mount(
      () => new Promise<void>((resolve) => { complete = resolve; }),
      { webMcp: true },
    );
    const pending = widget.ask("sent by the visitor");
    const [tool] = register.mock.calls[0]!;
    await tool.execute({ question: "another" });
    expect(root.querySelector("textarea")!.value).toBe("");
    complete();
    await pending;
  });

  it("leaves normal chat available when unsupported or registration is rejected", async () => {
    const unsupported = await mount(undefined, { webMcp: true });
    expect(unsupported.root.querySelector("textarea")).toBeTruthy();
    install().mockRejectedValueOnce(new Error("already registered"));
    const transport = vi.fn<Transport>(async () => undefined);
    const { widget } = await mount(transport, { webMcp: true });
    await widget.ask("manual");
    expect(transport.mock.calls[0]?.[0]).toBe("manual");
  });
});
