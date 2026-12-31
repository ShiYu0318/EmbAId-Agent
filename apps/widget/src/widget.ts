import { registerDraftTool } from "./webmcp";
import { ApiClient, DEFAULT_CONFIG } from "./api";
import { LAUNCHER_ICON_PATHS, clampSize, isDark, readableOn } from "./appearance";
import { createTranslator, format, resolveLocale, type MessageKey, type Translator } from "./i18n";
import { renderMarkdown, type CitationRenderer } from "./markdown";
import { STYLES } from "./styles";
import { ServerError } from "./types";
import type { Citation, DoneInfo, EmbedOptions, FeedbackReason, Transport, WidgetConfig } from "./types";

/** Dispatched on the document to open a floating widget from outside, e.g. the extension. */
export const OPEN_EVENT = "embaid:open";

const CONVERSATION_STORAGE_KEY = "embaid-conversation-id";
const PANEL_SIZE_STORAGE_KEY = "embaid-panel-size";
const RESIZE_STEP = 20;
// Enough to redraw a visit's conversation after a reload without growing sessionStorage forever.
const MAX_STORED_EXCHANGES = 30;

/** A finished question and answer, kept so a reload or a new page can draw it again. */
interface StoredExchange {
  question: string;
  answer: string;
  citations: Citation[];
  messageId: string | null;
  /** Set on a declined answer: whether the visitor has already asked for a person. */
  contact?: "offered" | "sent";
  /** The visitor stopped this answer before it was complete. */
  stopped?: boolean;
}
// How long a conversation kept in the browser outlives its last message.
const MEMORY_MS = 24 * 60 * 60 * 1000;
// The send button turns into the stop button, so a double click must not stop at once.
const STOP_GUARD_MS = 500;
const FEEDBACK_REASONS: Record<FeedbackReason, MessageKey> = {
  incorrect: "reasonIncorrect",
  incomplete: "reasonIncomplete",
  outdated: "reasonOutdated",
  irrelevant: "reasonIrrelevant",
};
// Each reported stage stays on screen at least this long, so fast pipelines still read as steps.
const MIN_STEP_MS = 320;
const TYPING_DELAY_MS = 250;
const OFFICIAL_SITE = "https://embaid-agent.vercel.app";

interface Stage {
  name: string;
  detail: Record<string, unknown>;
}

type QuestionSource = "typed" | "starter" | "clarification" | "follow-up";
type SuggestionSource = Exclude<QuestionSource, "typed">;

interface Turn {
  question: string;
  source: QuestionSource;
  controller: AbortController;
  userRow: HTMLElement;
  startedAt: number;
  typing: HTMLElement | null;
  typingTimer: number;
  thought: HTMLDetailsElement | null;
  steps: HTMLElement | null;
  title: HTMLElement | null;
  lastStep: HTMLElement | null;
  abstained: boolean;
  queue: Stage[];
  stepping: boolean;
  container: HTMLElement | null;
  bubble: HTMLElement | null;
  received: string;
  shown: number;
  revealTimer: number;
  streamDone: boolean;
  citations: Citation[];
  messageId: string | null;
  done: DoneInfo | null;
  quickReplies: string[];
  followUps: string[];
  stopped: boolean;
}

type IconKind = "chat" | "close" | "up" | "down" | "send" | "stop" | "restart";

export class ChatWidget {
  private readonly host: HTMLElement;
  private readonly shadow: ShadowRoot;
  private readonly api: ApiClient;
  private readonly doc: Document;
  private readonly options: EmbedOptions;
  private readonly inline: boolean;
  private persist = true;
  private toolLifetime: AbortController | null = null;

  private config: WidgetConfig = { ...DEFAULT_CONFIG };
  private t: Translator = createTranslator(DEFAULT_CONFIG.locale);
  private conversationId: string | null = null;
  private open = false;
  private busy = false;
  private reduceMotion = false;

  private root!: HTMLElement;
  private panel!: HTMLElement;
  private launcher!: HTMLButtonElement;
  private log!: HTMLElement;
  private input!: HTMLTextAreaElement;
  private sendButton!: HTMLButtonElement;
  private restartButton!: HTMLButtonElement;
  private status!: HTMLElement;
  private presence!: HTMLElement;
  private starterTray!: HTMLElement;
  private clarificationTray!: HTMLElement;
  private followUpTray!: HTMLElement;
  private suggestionBox!: HTMLElement;
  private remainingStarters: string[] = [];
  private activeTurn: Turn | null = null;
  /** The most recent turn; follow-ups arriving for any older one are dropped. */
  private latestTurn: Turn | null = null;
  private footerSeq = 0;

  constructor(options: EmbedOptions, doc: Document = document) {
    this.doc = doc;
    this.options = options;
    this.inline = options.mode === "inline";
    this.api = new ApiClient(options);
    this.host = doc.createElement("div");
    this.host.setAttribute("data-embaid-widget", "");
    if (this.inline) this.host.style.cssText = "display:block;height:100%;";
    this.shadow = this.host.attachShadow({ mode: "closed" });
  }

  get element(): HTMLElement {
    return this.host;
  }

  async mount(target: HTMLElement): Promise<void> {
    this.toolLifetime?.abort();
    const tools = this.options.webMcp ? new AbortController() : null;
    this.toolLifetime = tools;
    const base = this.options.fetchConfig === false ? { ...DEFAULT_CONFIG } : await this.api.loadConfig();
    if (tools?.signal.aborted) return;
    this.config = { ...base, ...this.options.config };
    this.persist = this.options.persist ?? !this.inline;
    this.conversationId = this.persist ? this.readStoredConversation() : null;
    this.reduceMotion = Boolean(
      this.doc.defaultView?.matchMedia?.("(prefers-reduced-motion: reduce)").matches,
    );
    this.render();
    target.appendChild(this.host);
    // The EmbAId browser extension cannot reach into the closed shadow root, so it asks
    // a site's own widget to open with this event instead.
    if (!this.inline) this.doc.addEventListener(OPEN_EVENT, this.onOpenRequest);
    if (this.persist) this.doc.defaultView?.addEventListener("storage", this.onStorage);
    if (tools) {
      await registerDraftTool(this.doc, tools.signal, (question) => {
        if (!this.panel.isConnected || this.busy || this.input.value !== "") return false;
        this.input.value = question;
        this.syncComposer();
        this.openPanel();
        return true;
      });
    }
  }

  /** Apply new settings in place (the conversation starts over). */
  update(config: Partial<WidgetConfig>): void {
    this.config = { ...this.config, ...config };
    this.reset();
  }

  /** Clear the conversation and show the greeting again. */
  reset(): void {
    this.conversationId = null;
    if (this.persist) this.forget(this.storage());
    this.render();
  }

  destroy(): void {
    this.toolLifetime?.abort();
    this.toolLifetime = null;
    this.doc.removeEventListener(OPEN_EVENT, this.onOpenRequest);
    this.doc.defaultView?.removeEventListener("storage", this.onStorage);
    this.generation += 1;
    this.cancelActiveTurn();
    this.host.remove();
  }

  /** Send a question as if the visitor asked it; `typed` plays it into the input first. */
  async ask(question: string, { typed = false }: { typed?: boolean } = {}): Promise<void> {
    if (this.busy) return;
    if (typed && !this.reduceMotion) {
      const generation = this.generation;
      this.input.value = "";
      for (const ch of question) {
        if (generation !== this.generation) return;
        this.input.value += ch;
        this.syncComposer();
        await new Promise<void>((resolve) => this.later(resolve, 40 + Math.random() * 50));
      }
      await new Promise<void>((resolve) => this.later(resolve, 220));
      if (generation !== this.generation) return;
    }
    this.input.value = question;
    await this.submit();
  }

  private readonly onOpenRequest = (): void => this.openPanel();

  /** Another tab continued, or cleared, the conversation this one shows. */
  private readonly onStorage = (event: StorageEvent): void => {
    if (this.config.conversationMemory !== "browser") return;
    if (event.key !== this.conversationStorageKey() && event.key !== this.transcriptStorageKey()) return;
    // Never under a reply being written or a contact form being filled in.
    if (this.busy || this.log.querySelector(".contact-form")) return;
    this.conversationId = this.readStoredConversation();
    this.latestTurn = null;
    this.remainingStarters = this.starters();
    this.log.replaceChildren();
    this.showSuggestions([], "clarification");
    this.showFollowUps([]);
    this.restartButton.hidden = true;
    this.renderGreeting();
    this.replayTranscript();
    this.scroll();
  };

  /** Open the floating chat from a host control. */
  openPanel(): void {
    if (this.panel?.isConnected) this.setOpen(true);
  }

  get isBusy(): boolean {
    return this.busy;
  }

  // Bumped on every render so async work from an old layout stops touching the new one.
  private generation = 0;

  private render(): void {
    this.generation += 1;
    this.cancelActiveTurn();
    this.busy = false;
    this.remainingStarters = this.starters();
    this.t = createTranslator(resolveLocale(this.config.locale));
    this.shadow.replaceChildren();
    this.build();
    this.applyTheme();
  }

  private starters(): string[] {
    return this.config.starterQuestions.map((question) => question.trim()).filter(Boolean);
  }

  // ---------- stored conversation ----------

  /** Where the conversation is kept; null when the browser blocks storage. */
  private storage(memory = this.config.conversationMemory): Storage | null {
    try {
      const view = this.doc.defaultView;
      return (memory === "browser" ? view?.localStorage : view?.sessionStorage) ?? null;
    } catch {
      return null;
    }
  }

  private forget(storage: Storage | null): void {
    try {
      storage?.removeItem(this.conversationStorageKey());
      storage?.removeItem(this.transcriptStorageKey());
      storage?.removeItem(this.activityStorageKey());
    } catch {
      // storage unavailable: nothing to clear
    }
  }

  private activityStorageKey(): string {
    return `${this.conversationStorageKey()}:active-at`;
  }

  private conversationStorageKey(): string {
    const scope = [this.options.apiUrl.replace(/\/+$/, ""), this.options.projectId];
    return `${CONVERSATION_STORAGE_KEY}:${JSON.stringify(scope)}`;
  }

  private transcriptStorageKey(): string {
    return `${this.conversationStorageKey()}:transcript`;
  }

  private readTranscript(): StoredExchange[] {
    if (!this.persist || !this.conversationId) return [];
    try {
      const raw = this.storage()?.getItem(this.transcriptStorageKey());
      const parsed: unknown = raw ? JSON.parse(raw) : [];
      return Array.isArray(parsed)
        ? parsed.filter((item): item is StoredExchange =>
          typeof item?.question === "string" && typeof item?.answer === "string")
        : [];
    } catch {
      return [];
    }
  }

  private storeExchange(exchange: StoredExchange): void {
    if (!this.persist) return;
    // Another tab may have started a new conversation meanwhile; its transcript is not ours.
    if (!this.conversationId || this.storedConversationId() !== this.conversationId) return;
    const transcript = [...this.readTranscript(), exchange].slice(-MAX_STORED_EXCHANGES);
    try {
      this.storage()?.setItem(this.transcriptStorageKey(), JSON.stringify(transcript));
    } catch {
      // storage full or unavailable: the conversation still works, it just won't be redrawn
    }
  }

  private markContactSent(messageId: string): void {
    if (!this.persist) return;
    const transcript = this.readTranscript().map((exchange) =>
      exchange.messageId === messageId ? { ...exchange, contact: "sent" as const } : exchange);
    try {
      this.storage()?.setItem(this.transcriptStorageKey(), JSON.stringify(transcript));
    } catch {
      // storage unavailable: a reload offers the form again, and sending it again is harmless
    }
  }

  /** Draw the stored exchanges of the current conversation under the greeting. */
  private replayTranscript(): void {
    const transcript = this.readTranscript();
    for (const exchange of transcript) {
      const userRow = this.messageRow("user");
      const question = this.el("div", "bubble");
      question.textContent = exchange.question;
      userRow.appendChild(question);
      const answerRow = this.messageRow("assistant");
      const answer = this.el("div", "bubble");
      const citations = Array.isArray(exchange.citations) ? exchange.citations : [];
      answer.appendChild(renderMarkdown(exchange.answer, this.doc, this.citationRenderer(answerRow, citations, exchange.stopped)));
      answerRow.appendChild(answer);
      this.log.append(userRow, answerRow);
      this.renderFooter(
        answerRow,
        citations,
        null,
        exchange.messageId ?? null,
      );
      if (exchange.stopped) this.renderStopped(answerRow);
      if (exchange.contact && exchange.messageId) {
        this.renderContact(answerRow, exchange.messageId, exchange.contact === "sent");
      }
    }
    if (transcript.length > 0) {
      // Starters introduce a new conversation; this one is already under way.
      this.remainingStarters = [];
      this.showSuggestions([], "starter");
      this.restartButton.hidden = false;
    }
  }

  private storedConversationId(): string | null {
    try {
      return this.storage()?.getItem(this.conversationStorageKey()) ?? null;
    } catch {
      return null;
    }
  }

  private readStoredConversation(): string | null {
    if (this.config.conversationMemory !== "browser") {
      // Left over from before the owner chose to end conversations with the tab.
      this.forget(this.storage("browser"));
      return this.storedConversationId();
    }
    try {
      const activeAt = Number(this.storage()?.getItem(this.activityStorageKey()));
      if (!(Date.now() - activeAt < MEMORY_MS)) this.forget(this.storage());
    } catch {
      return null;
    }
    return this.storedConversationId();
  }

  private storeConversation(id: string): void {
    this.conversationId = id;
    try {
      // A new conversation (the stored one expired or was never there) starts a new transcript.
      if (this.storedConversationId() !== id) this.storage()?.removeItem(this.transcriptStorageKey());
      this.storage()?.setItem(this.conversationStorageKey(), id);
      if (this.config.conversationMemory === "browser") {
        this.storage()?.setItem(this.activityStorageKey(), String(Date.now()));
      }
    } catch {
      return;
    }
  }

  // ---------- layout ----------

  private build(): void {
    const style = this.doc.createElement("style");
    style.textContent = STYLES;
    this.shadow.appendChild(style);

    this.root = this.el("div", "root");
    this.root.setAttribute("data-position", this.config.position);
    this.root.setAttribute("data-mode", this.inline ? "inline" : "floating");
    this.applyColors();

    this.panel = this.el("div", "panel");
    this.panel.setAttribute("role", "dialog");
    this.panel.setAttribute("aria-modal", "false");
    this.panel.setAttribute("aria-label", this.t("panelLabel"));
    this.panel.setAttribute("data-open", String(this.inline || this.open));
    this.panel.addEventListener("keydown", (event) => {
      if (!this.inline && (event as KeyboardEvent).key === "Escape") {
        this.setOpen(false);
        this.launcher.focus();
      }
    });

    this.panel.appendChild(this.buildHeader());
    if (!this.inline) {
      this.applyPanelSize(this.readPanelSize() ?? this.config.windowSize);
      this.panel.appendChild(this.buildResizeHandle());
    }

    this.log = this.el("div", "log");
    this.log.setAttribute("role", "log");
    this.log.setAttribute("aria-live", "polite");
    this.log.setAttribute("aria-label", this.t("logLabel"));
    this.panel.appendChild(this.log);

    this.status = this.el("div", "status");
    this.status.setAttribute("aria-live", "polite");
    this.panel.appendChild(this.status);

    const footer = this.el("div", "composer-footer");
    // The outer box folds (grid rows 1fr -> 0fr) while a reply is written; the inner one scrolls.
    const suggestions = this.el("div", "suggestions");
    suggestions.setAttribute("data-folded", "false");
    const trays = this.el("div", "suggestions-inner");
    this.followUpTray = this.el("div", "tray tray--follow");
    this.starterTray = this.el("div", "tray");
    this.clarificationTray = this.el("div", "tray tray--clarify");
    trays.append(this.followUpTray, this.starterTray, this.clarificationTray);
    suggestions.appendChild(trays);
    this.suggestionBox = suggestions;
    this.latestTurn = null;
    footer.append(suggestions, this.buildComposer(), this.buildBranding());
    this.panel.appendChild(footer);

    this.launcher = this.buildLauncher();

    this.root.appendChild(this.panel);
    if (!this.inline) this.root.appendChild(this.launcher);
    this.shadow.appendChild(this.root);

    this.renderGreeting();
    this.replayTranscript();
  }

  /** Accent, launcher and panel colours, each with text picked for contrast. */
  private applyColors(): void {
    const style = this.root.style;
    const { primaryColor, launcher, panelBackground } = this.config;
    style.setProperty("--paw-primary", primaryColor);
    style.setProperty("--paw-on-primary", readableOn(primaryColor));
    const launcherColor = launcher.color || primaryColor;
    style.setProperty("--paw-launcher", launcherColor);
    style.setProperty("--paw-on-launcher", readableOn(launcherColor));
    this.root.setAttribute("data-launcher", launcher.kind);
    if (launcher.kind === "mascot") style.setProperty("--paw-mascot", `${launcher.mascotSize}px`);
    if (panelBackground) {
      style.setProperty("--paw-surface", panelBackground);
      style.setProperty("--paw-surface-raised", panelBackground);
      style.setProperty("--paw-surface-alt", `color-mix(in srgb, ${panelBackground} 90%, ${readableOn(panelBackground)})`);
    }
  }

  private buildLauncher(): HTMLButtonElement {
    const { launcher } = this.config;
    const button = this.doc.createElement("button");
    button.className = "launcher";
    button.type = "button";
    button.setAttribute("aria-label", this.t(this.open ? "launcherClose" : "launcherOpen"));
    button.setAttribute("aria-expanded", String(this.open));
    button.addEventListener("click", () => this.setOpen(!this.open));

    if (launcher.kind === "mascot" && launcher.mascotUrl) {
      // The mascot stays itself when the panel opens; the panel's close button closes it.
      button.classList.add("mascot");
      const image = this.doc.createElement("img");
      image.setAttribute("src", launcher.mascotUrl);
      image.setAttribute("alt", "");
      image.draggable = false;
      if (this.reduceMotion) this.freezeAnimation(image);
      button.appendChild(image);
      return button;
    }

    if (launcher.kind === "emoji" && launcher.emoji) {
      const face = this.el("span", "launcher-emoji icon-chat");
      face.setAttribute("aria-hidden", "true");
      face.textContent = launcher.emoji;
      button.appendChild(face);
    } else {
      button.appendChild(this.launcherIcon(launcher.icon));
    }
    button.appendChild(this.icon("close", 22, "icon-close"));
    return button;
  }

  private launcherIcon(kind: keyof typeof LAUNCHER_ICON_PATHS): SVGElement {
    const svg = this.icon("chat", 24, "icon-chat");
    svg.querySelector("path")?.setAttribute("d", LAUNCHER_ICON_PATHS[kind]);
    return svg;
  }

  /** Under reduced motion an animated GIF or WebP shows its first frame only. */
  private freezeAnimation(image: HTMLImageElement): void {
    image.addEventListener("load", () => {
      const canvas = this.doc.createElement("canvas");
      canvas.width = image.naturalWidth;
      canvas.height = image.naturalHeight;
      try {
        canvas.getContext("2d")?.drawImage(image, 0, 0);
        canvas.setAttribute("aria-hidden", "true");
        image.replaceWith(canvas);
      } catch {
        // drawing failed: keep the moving image rather than nothing
      }
    }, { once: true });
  }

  // ---------- panel size ----------

  private panelSizeStorageKey(): string {
    const scope = [this.options.apiUrl.replace(/\/+$/, ""), this.options.projectId];
    return `${PANEL_SIZE_STORAGE_KEY}:${JSON.stringify(scope)}`;
  }

  private readPanelSize(): { width: number; height: number } | null {
    try {
      const raw = this.doc.defaultView?.localStorage.getItem(this.panelSizeStorageKey());
      const parsed = raw ? (JSON.parse(raw) as { width?: unknown; height?: unknown }) : null;
      if (parsed && typeof parsed.width === "number" && typeof parsed.height === "number") {
        return clampSize(parsed.width, parsed.height);
      }
    } catch {
      // unreadable or unavailable storage: use the owner's default
    }
    return null;
  }

  private applyPanelSize(size: { width: number; height: number }): { width: number; height: number } {
    const next = clampSize(size.width, size.height);
    // Variables rather than width/height, so the phone layout's own sizes still win.
    this.panel.style.setProperty("--paw-w", `${next.width}px`);
    this.panel.style.setProperty("--paw-h", `${next.height}px`);
    return next;
  }

  private currentPanelSize(): { width: number; height: number } {
    return {
      width: parseFloat(this.panel.style.getPropertyValue("--paw-w")) || this.config.windowSize.width,
      height: parseFloat(this.panel.style.getPropertyValue("--paw-h")) || this.config.windowSize.height,
    };
  }

  private storePanelSize(size: { width: number; height: number }): void {
    try {
      this.doc.defaultView?.localStorage.setItem(this.panelSizeStorageKey(), JSON.stringify(size));
    } catch {
      // storage unavailable: the size lasts for this page only
    }
  }

  /**
   * A grip on the panel corner away from the launcher. Dragging it (or arrow keys) grows the
   * panel towards the page, and the size is remembered for this site.
   */
  private buildResizeHandle(): HTMLElement {
    const handle = this.el("div", "resize-handle");
    handle.setAttribute("role", "separator");
    handle.setAttribute("aria-label", this.t("resizeLabel"));
    handle.tabIndex = 0;
    const onLeft = this.config.position.endsWith("right");
    const onTop = this.config.position.startsWith("bottom");

    handle.addEventListener("keydown", (event) => {
      const key = (event as KeyboardEvent).key;
      const grow = { ArrowLeft: [onLeft ? 1 : -1, 0], ArrowRight: [onLeft ? -1 : 1, 0], ArrowUp: [0, onTop ? 1 : -1], ArrowDown: [0, onTop ? -1 : 1] }[key];
      if (!grow) return;
      event.preventDefault();
      const size = this.currentPanelSize();
      this.storePanelSize(this.applyPanelSize({
        width: size.width + grow[0]! * RESIZE_STEP,
        height: size.height + grow[1]! * RESIZE_STEP,
      }));
    });

    handle.addEventListener("pointerdown", (event) => {
      const start = event as PointerEvent;
      start.preventDefault();
      const rect = this.panel.getBoundingClientRect();
      const origin = { x: start.clientX, y: start.clientY, width: rect.width, height: rect.height };
      handle.setPointerCapture?.(start.pointerId);
      this.panel.setAttribute("data-resizing", "true");
      let last = this.currentPanelSize();
      const move = (e: Event): void => {
        const p = e as PointerEvent;
        const dx = p.clientX - origin.x;
        const dy = p.clientY - origin.y;
        last = this.applyPanelSize({
          width: origin.width + (onLeft ? -dx : dx),
          height: origin.height + (onTop ? -dy : dy),
        });
      };
      const end = (): void => {
        handle.removeEventListener("pointermove", move);
        this.panel.removeAttribute("data-resizing");
        this.storePanelSize(last);
      };
      handle.addEventListener("pointermove", move);
      handle.addEventListener("pointerup", end, { once: true });
      handle.addEventListener("pointercancel", end, { once: true });
    });
    return handle;
  }

  private buildHeader(): HTMLElement {
    const header = this.el("div", "header");

    const avatar = this.el("div", "avatar");
    if (this.config.botAvatarUrl) {
      const image = this.doc.createElement("img");
      image.setAttribute("src", this.config.botAvatarUrl);
      image.setAttribute("alt", "");
      avatar.appendChild(image);
    } else {
      avatar.textContent = (this.config.botName || this.t("botNameDefault")).slice(0, 1);
    }
    avatar.appendChild(this.el("span", "dot"));

    const titleWrap = this.el("div", "title-wrap");
    const title = this.el("div", "title");
    title.textContent = this.config.botName || this.t("botNameDefault");
    this.presence = this.el("div", "presence");
    this.setPresence("presenceOnline");
    titleWrap.append(title, this.presence);

    const close = this.doc.createElement("button");
    close.className = "icon-button";
    close.type = "button";
    close.setAttribute("aria-label", this.t("close"));
    close.appendChild(this.icon("close", 18));
    close.addEventListener("click", () => this.setOpen(false));

    this.restartButton = this.doc.createElement("button");
    this.restartButton.className = "icon-button restart";
    this.restartButton.type = "button";
    this.restartButton.hidden = true;
    this.restartButton.title = this.t("newConversation");
    this.restartButton.setAttribute("aria-label", this.t("newConversation"));
    this.restartButton.appendChild(this.icon("restart", 16));
    this.restartButton.addEventListener("click", () => {
      this.reset();
      this.input.focus();
    });

    header.append(avatar, titleWrap, this.restartButton);
    if (!this.inline) header.append(close);
    return header;
  }

  private buildComposer(): HTMLElement {
    const composer = this.el("div", "composer");

    this.input = this.doc.createElement("textarea");
    this.input.rows = 1;
    this.input.setAttribute("aria-label", this.t("inputLabel"));
    this.input.placeholder = this.t("inputPlaceholder");
    this.input.addEventListener("keydown", (event) => {
      const keyboard = event as KeyboardEvent;
      if (keyboard.key === "Enter" && !keyboard.shiftKey && !keyboard.isComposing) {
        keyboard.preventDefault();
        void this.submit();
      }
    });
    this.input.addEventListener("input", () => this.syncComposer());

    this.sendButton = this.doc.createElement("button");
    this.sendButton.className = "send";
    this.sendButton.type = "button";
    this.sendButton.addEventListener("click", () => {
      if (this.busy) this.stop();
      else void this.submit();
    });

    composer.append(this.input, this.sendButton);
    this.syncComposer();
    return composer;
  }

  private syncComposer(): void {
    this.input.style.height = "auto";
    this.input.style.height = `${Math.min(this.input.scrollHeight, 120)}px`;
    this.sendButton.disabled = !this.busy && this.input.value.trim() === "";
    const action = this.busy ? "stop" : "send";
    if (this.sendButton.dataset.action === action) return;
    this.sendButton.dataset.action = action;
    this.sendButton.setAttribute("aria-label", this.t(action));
    this.sendButton.replaceChildren(this.icon(action, 17));
  }

  private buildBranding(): HTMLElement {
    const branding = this.el("div", "branding");
    branding.append(this.doc.createTextNode(`${this.t("poweredBy")} `));
    const brand = this.doc.createElement("a");
    brand.className = "brand";
    brand.textContent = "EmbAId";
    brand.setAttribute("href", OFFICIAL_SITE);
    brand.setAttribute("target", "_blank");
    brand.setAttribute("rel", "noopener noreferrer");
    branding.appendChild(brand);
    return branding;
  }

  private renderGreeting(): void {
    const greeting = this.config.greeting || this.t("greetingDefault");
    const row = this.messageRow("assistant");
    const bubble = this.el("div", "bubble");
    bubble.appendChild(renderMarkdown(greeting, this.doc));
    row.appendChild(bubble);
    this.log.appendChild(row);

    this.showSuggestions(this.remainingStarters, "starter");
  }

  private showSuggestions(items: string[], source: SuggestionSource): void {
    const tray = { starter: this.starterTray, clarification: this.clarificationTray, "follow-up": this.followUpTray }[source];
    tray.replaceChildren();
    tray.removeAttribute("aria-label");
    tray.removeAttribute("role");
    if (items.length === 0) return;
    tray.setAttribute("role", "group");
    const labels = { starter: "startersLabel", clarification: "quickRepliesLabel", "follow-up": "followUpsLabel" } as const;
    tray.setAttribute("aria-label", this.t(labels[source]));
    items.forEach((text, index) => {
      const chip = this.doc.createElement("button");
      chip.className = "starter";
      chip.type = "button";
      chip.style.setProperty("--i", String(index));
      chip.textContent = text;
      chip.addEventListener("click", () => {
        this.input.focus();
        void this.send(text, source);
      });
      tray.appendChild(chip);
    });
  }

  private setOpen(open: boolean): void {
    if (this.inline) return;
    this.open = open;
    this.panel.setAttribute("data-open", String(open));
    this.launcher.setAttribute("aria-expanded", String(open));
    this.launcher.setAttribute("aria-label", this.t(open ? "launcherClose" : "launcherOpen"));
    if (open) this.input.focus();
  }

  private applyTheme(): void {
    // A custom background decides the palette, so text always reads on it.
    if (this.config.panelBackground) {
      this.host.setAttribute("data-theme", isDark(this.config.panelBackground) ? "dark" : "light");
      return;
    }
    const view = this.doc.defaultView;
    const prefersDark =
      this.config.theme === "dark" ||
      (this.config.theme === "auto" &&
        Boolean(view?.matchMedia?.("(prefers-color-scheme: dark)").matches));
    this.host.setAttribute("data-theme", prefersDark ? "dark" : "light");
  }

  private setPresence(key: MessageKey): void {
    this.presence.textContent = this.t(key);
    this.presence.setAttribute("data-busy", String(key !== "presenceOnline"));
  }

  // ---------- primitives ----------

  private el(tag: string, className: string): HTMLElement {
    const element = this.doc.createElement(tag);
    element.className = className;
    return element;
  }

  private messageRow(role: "user" | "assistant"): HTMLElement {
    const row = this.el("div", "message");
    row.setAttribute("data-role", role);
    // The assistant speaks with a face: its avatar sits beside each of its messages.
    if (role === "assistant") row.appendChild(this.speakerAvatar());
    return row;
  }

  private speakerAvatar(): HTMLElement {
    const who = this.el("div", "who");
    who.setAttribute("aria-hidden", "true");
    if (this.config.botAvatarUrl) {
      const image = this.doc.createElement("img");
      image.setAttribute("src", this.config.botAvatarUrl);
      image.setAttribute("alt", "");
      who.appendChild(image);
    } else {
      who.textContent = (this.config.botName || this.t("botNameDefault")).slice(0, 1);
    }
    return who;
  }

  private icon(kind: IconKind, size = 22, className = ""): SVGElement {
    const svg = this.doc.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("width", String(size));
    svg.setAttribute("height", String(size));
    svg.setAttribute("fill", "none");
    svg.setAttribute("stroke", "currentColor");
    svg.setAttribute("stroke-width", kind === "up" || kind === "down" ? "1.7" : "2");
    svg.setAttribute("stroke-linecap", "round");
    svg.setAttribute("stroke-linejoin", "round");
    svg.setAttribute("aria-hidden", "true");
    if (className) svg.setAttribute("class", className);

    const paths: Record<IconKind, string> = {
      chat: "M21 12a8 8 0 0 1-11.6 7.1L4 20l1-4.6A8 8 0 1 1 21 12z",
      close: "M6 6l12 12M18 6 6 18",
      up: "M7 10v12 M15 5.88 14 10h5.83a2 2 0 0 1 1.92 2.56l-2.33 8A2 2 0 0 1 17.5 22H4a2 2 0 0 1-2-2v-8a2 2 0 0 1 2-2h2.76a2 2 0 0 0 1.79-1.11L12 2a3.13 3.13 0 0 1 3 3.88Z",
      down: "M17 14V2 M9 18.12 10 14H4.17a2 2 0 0 1-1.92-2.56l2.33-8A2 2 0 0 1 6.5 2H20a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2h-2.76a2 2 0 0 0-1.79 1.11L12 22a3.13 3.13 0 0 1-3 3.88Z",
      send: "M12 19V5 M5 12l7-7 7 7",
      stop: "M8 8h8v8H8z",
      restart: "M3 12a9 9 0 1 0 3-6.7L3 8 M3 3v5h5",
    };
    const path = this.doc.createElementNS("http://www.w3.org/2000/svg", "path");
    path.setAttribute("d", paths[kind]);
    svg.appendChild(path);
    return svg;
  }

  private scroll(): void {
    this.log.scrollTop = this.log.scrollHeight;
  }

  private later(fn: () => void, ms: number): number {
    return this.doc.defaultView?.setTimeout(fn, ms) ?? 0;
  }

  private setBusy(busy: boolean): void {
    this.busy = busy;
    this.status.textContent = busy ? this.t("thinking") : "";
    for (const tray of [this.followUpTray, this.starterTray, this.clarificationTray]) {
      for (const button of tray.querySelectorAll("button")) button.disabled = busy;
    }
    this.suggestionBox.setAttribute("data-folded", String(busy));
    this.syncComposer();
  }

  // ---------- thinking ----------

  private quote(text: string): string {
    return resolveLocale(this.config.locale) === "zh-TW" ? `「${text}」` : `“${text}”`;
  }

  private stageText(stage: Stage): { label: string; note: string; warn: boolean } {
    const d = stage.detail;
    // A host (e.g. a scripted demo) may word a step itself.
    if (typeof d.label === "string" && d.label) {
      return { label: d.label, note: typeof d.note === "string" ? d.note : "", warn: Boolean(d.warn) };
    }
    const n = (key: string): number => Number(d[key] ?? 0);
    // Without a reranker the chat model judges the evidence, and there is no score to show.
    const score = (key: MessageKey): string =>
      typeof d.confidence === "number"
        ? format(this.t(key), { c: d.confidence.toFixed(2), t: n("threshold").toFixed(2) })
        : "";
    switch (stage.name) {
      case "understand":
        return { label: this.t("stageUnderstand"), note: "", warn: false };
      case "search":
        return {
          label: this.t("stageSearch"),
          note: typeof d.query === "string" && d.query ? this.quote(d.query) : "",
          warn: false,
        };
      case "rerank":
        return { label: format(this.t(n("candidates") === 1 ? "stageRerankOne" : "stageRerank"), { n: n("candidates") }), note: "", warn: false };
      case "compose":
        return { label: format(this.t(n("sources") === 1 ? "stageComposeOne" : "stageCompose"), { n: n("sources") }), note: "", warn: false };
      case "direct":
        return { label: this.t("stageDirect"), note: "", warn: false };
      case "retry":
        return {
          label: this.t("stageRetry"),
          note: score("stageRetryDetail"),
          warn: false,
        };
      case "abstain":
        return {
          label: this.t("stageAbstain"),
          note: score("stageAbstainDetail"),
          warn: true,
        };
      default:
        return { label: this.t("stageWorking"), note: "", warn: false };
    }
  }

  private ensureThought(turn: Turn): void {
    if (turn.thought) return;
    this.clearTyping(turn);

    const details = this.doc.createElement("details");
    details.className = "thought";
    details.open = true;
    details.setAttribute("data-state", "active");

    const summary = this.doc.createElement("summary");
    summary.append(this.el("span", "orb"));
    const title = this.el("span", "thought-title");
    title.textContent = this.t("thoughtActive");
    summary.append(title, this.el("span", "chev"));

    const steps = this.el("ol", "steps");
    details.append(summary, steps);
    this.log.appendChild(details);

    turn.thought = details;
    turn.steps = steps;
    turn.title = title;
    this.setPresence("presenceThinking");
    this.scroll();
  }

  private pushStage(turn: Turn, stage: Stage): void {
    turn.queue.push(stage);
    if (!turn.stepping) void this.drainStages(turn);
  }

  private async drainStages(turn: Turn): Promise<void> {
    turn.stepping = true;
    while (this.activeTurn === turn && turn.queue.length > 0) {
      const stage = turn.queue.shift() as Stage;
      this.ensureThought(turn);
      if (turn.lastStep) turn.lastStep.setAttribute("data-state", "done");

      const { label, note, warn } = this.stageText(stage);
      const step = this.el("li", "step");
      step.setAttribute("data-state", "active");
      step.appendChild(this.el("span", "tick"));
      const body = this.doc.createElement("div");
      body.textContent = label;
      if (note) {
        const small = this.doc.createElement("small");
        small.textContent = note;
        body.appendChild(small);
      }
      step.appendChild(body);
      turn.steps?.appendChild(step);
      turn.lastStep = step;
      if (warn) turn.abstained = true;
      this.scroll();

      if (!this.reduceMotion) {
        await new Promise<void>((resolve) => this.later(resolve, MIN_STEP_MS));
      }
    }
    turn.stepping = false;
    this.reveal(turn);
  }

  private settleThought(turn: Turn): void {
    if (!turn.thought || turn.thought.getAttribute("data-state") !== "active") return;
    const seconds = ((performance.now() - turn.startedAt) / 1000).toFixed(1);
    turn.lastStep?.setAttribute("data-state", turn.abstained ? "warn" : "done");
    turn.thought.setAttribute("data-state", turn.abstained ? "warn" : "done");
    if (turn.title) {
      turn.title.textContent = format(this.t(turn.abstained ? "thoughtWarn" : "thoughtDone"), {
        s: seconds,
        n: turn.steps?.children.length ?? 0,
      });
    }
    turn.thought.open = false;
  }

  private clearTyping(turn: Turn): void {
    this.doc.defaultView?.clearTimeout(turn.typingTimer);
    turn.typing?.remove();
    turn.typing = null;
  }

  // ---------- answer reveal ----------

  private ensureAnswer(turn: Turn): void {
    if (turn.container) return;
    this.clearTyping(turn);
    this.settleThought(turn);
    const row = this.messageRow("assistant");
    const bubble = this.el("div", "bubble");
    row.appendChild(bubble);
    this.log.appendChild(row);
    turn.container = row;
    turn.bubble = bubble;
    this.setPresence("presenceTyping");
  }

  private paint(turn: Turn, withCaret: boolean): void {
    if (!turn.bubble) return;
    // A number still being revealed would flash as "[1" before it closes.
    const text = turn.received.slice(0, turn.shown).replace(withCaret ? /\[\d{0,2}$/ : /$^/, "");
    const fragment = renderMarkdown(
      text,
      this.doc,
      // The sources arrive after the text, so numbers are plain until the answer is complete.
      withCaret ? (n) => this.citationMark(n) : this.citationRenderer(turn.container, turn.citations, turn.stopped),
    );
    turn.bubble.replaceChildren(fragment);
    if (withCaret) {
      const caret = this.el("span", "caret");
      const last = turn.bubble.lastElementChild ?? turn.bubble;
      last.appendChild(caret);
    }
    this.scroll();
  }

  private reveal(turn: Turn): void {
    if (this.activeTurn !== turn || turn.stepping || turn.revealTimer) return;
    if (turn.received.length === 0) {
      if (turn.streamDone) this.finish(turn);
      return;
    }
    this.ensureAnswer(turn);

    if (this.reduceMotion) {
      turn.shown = turn.received.length;
      this.paint(turn, !turn.streamDone);
      if (turn.streamDone) this.finish(turn);
      return;
    }

    const tick = (): void => {
      turn.revealTimer = 0;
      if (this.activeTurn !== turn) return;
      const backlog = turn.received.length - turn.shown;
      if (backlog <= 0) {
        if (turn.streamDone) this.finish(turn);
        return;
      }
      const step = backlog > 200 ? Math.ceil(backlog / 8) : backlog > 60 ? 4 : backlog > 20 ? 2 : 1;
      turn.shown += step;
      this.paint(turn, true);
      const last = turn.received[turn.shown - 1] ?? "";
      const pause = /[，。、！？：；,.!?:;\n]/.test(last) && backlog < 80;
      turn.revealTimer = this.later(tick, pause ? 110 + Math.random() * 90 : 18 + Math.random() * 16);
    };
    tick();
  }

  private finish(turn: Turn): void {
    if (this.activeTurn !== turn) return;
    this.activeTurn = null;
    this.clearTyping(turn);
    this.settleThought(turn);
    if (turn.container && turn.bubble) {
      this.paint(turn, false);
      this.renderFooter(turn.container, turn.citations, turn.done, turn.messageId);
      if (turn.done?.flagged && turn.messageId) this.renderContact(turn.container, turn.messageId, false);
    }
    const hasReply = Boolean(turn.received.trim());
    if (hasReply && turn.done) {
      this.storeExchange({
        question: turn.question,
        answer: turn.received,
        citations: turn.citations,
        messageId: turn.messageId,
        ...(turn.done.flagged ? { contact: "offered" as const } : {}),
      });
    }
    if (hasReply && turn.source !== "clarification") {
      this.remainingStarters = turn.source === "typed"
        ? []
        : this.remainingStarters.filter((question) => question !== turn.question);
      this.showSuggestions(this.remainingStarters, "starter");
    }
    this.showSuggestions(turn.quickReplies, "clarification");
    this.showFollowUps(hasReply ? turn.followUps : []);
    this.setPresence("presenceOnline");
    this.setBusy(false);
    this.scroll();
    if (hasReply && turn.done && !this.options.transport) {
      this.host.dispatchEvent(new CustomEvent("embaid:answer-completed", {
        bubbles: true,
        detail: { projectId: this.options.projectId },
      }));
    }
  }

  private cancelActiveTurn(): void {
    const turn = this.activeTurn;
    if (!turn) return;
    this.activeTurn = null;
    turn.controller.abort();
    this.doc.defaultView?.clearTimeout(turn.revealTimer);
    this.clearTyping(turn);
  }

  /** Stop the reply being written and keep what has arrived, as the server does. */
  private stop(): void {
    const turn = this.activeTurn;
    if (!turn || performance.now() - turn.startedAt < STOP_GUARD_MS) return;
    turn.queue = [];
    if (turn.streamDone) {
      // Everything is here already; only the typing animation is skipped.
      this.doc.defaultView?.clearTimeout(turn.revealTimer);
      if (turn.received) this.ensureAnswer(turn);
      turn.shown = turn.received.length;
      this.finish(turn);
      return;
    }

    turn.stopped = true;
    this.cancelActiveTurn();
    this.settleThought(turn);
    turn.received = turn.received.replace(/\[\d{0,2}$/, "").trimEnd();
    if (turn.received) {
      this.ensureAnswer(turn);
      turn.shown = turn.received.length;
      this.paint(turn, false);
      this.renderFooter(turn.container!, turn.citations, null, turn.messageId);
      this.renderStopped(turn.container!);
      this.storeExchange({
        question: turn.question,
        answer: turn.received,
        citations: turn.citations,
        messageId: turn.messageId,
        stopped: true,
      });
    } else {
      const row = this.messageRow("assistant");
      this.renderStopped(row);
      row.appendChild(this.retryButton(turn, row));
      this.log.appendChild(row);
    }
    this.setPresence("presenceOnline");
    this.setBusy(false);
    this.status.textContent = this.t("stopped");
    this.input.focus();
    this.scroll();
  }

  private renderStopped(row: HTMLElement): void {
    const note = this.el("div", "stopped-note");
    note.textContent = this.t("stopped");
    row.appendChild(note);
  }

  private retryButton(turn: Turn, row: HTMLElement): HTMLButtonElement {
    const retry = this.doc.createElement("button");
    retry.className = "retry";
    retry.type = "button";
    retry.textContent = this.t("retry");
    retry.addEventListener("click", () => {
      if (this.busy) return;
      row.remove();
      turn.thought?.remove();
      turn.userRow.remove();
      this.input.focus();
      void this.send(turn.question, turn.source);
    });
    return retry;
  }

  private fail(turn: Turn, error?: Error): void {
    if (this.activeTurn !== turn) return;
    this.cancelActiveTurn();
    this.settleThought(turn);
    const row = turn.container ?? this.messageRow("assistant");
    const bubble = turn.bubble ?? this.el("div", "bubble");
    const known = error instanceof ServerError;
    bubble.textContent = this.t(
      known ? (error.code === "rate_limited" ? "errorBusy" : "errorAssistant") : "errorNetwork",
    );
    if (!turn.container) {
      row.appendChild(bubble);
      this.log.appendChild(row);
    }
    row.appendChild(this.retryButton(turn, row));
    this.setPresence("presenceOnline");
    this.setBusy(false);
    this.scroll();
  }

  /** Follow-up suggestions take the starters' place; without them the starters come back. */
  private showFollowUps(items: string[]): void {
    this.showSuggestions(items, "follow-up");
    this.starterTray.hidden = items.length > 0;
  }

  /**
   * One quiet row under an answer: confidence, a sources toggle and feedback. The sources
   * list folds open below it, so a long list never pushes the next question away.
   */
  private renderFooter(
    target: HTMLElement,
    citations: Citation[],
    done: DoneInfo | null,
    messageId: string | null,
  ): void {
    const row = this.el("div", "meta-row");

    if (done?.confidence !== null && done?.confidence !== undefined) {
      const value = Math.max(0, Math.min(1, done.confidence));
      const pill = this.el("span", "confidence");
      pill.setAttribute("data-level", !done.answered ? "low" : value >= 0.7 ? "high" : "mid");
      pill.title = `${this.t("confidence")} ${value.toFixed(2)}`;
      pill.append(this.el("i", "confidence-dot"), `${this.t("confidence")} ${Math.round(value * 100)}%`);
      row.appendChild(pill);
    }

    let panel: HTMLElement | null = null;
    if (citations.length > 0) {
      this.footerSeq += 1;
      const panelId = `paw-sources-${this.footerSeq}`;
      const toggle = this.doc.createElement("button");
      toggle.type = "button";
      toggle.className = "sources-toggle";
      toggle.setAttribute("aria-expanded", "false");
      toggle.setAttribute("aria-controls", panelId);
      toggle.append(
        citations.length === 1 ? this.t("sourcesOne") : format(this.t("sourcesMany"), { n: citations.length }),
        this.el("span", "chev"),
      );

      panel = this.el("div", "fold sources");
      panel.id = panelId;
      panel.setAttribute("data-open", "false");
      panel.setAttribute("inert", "");
      const inner = this.el("div", "fold-inner");
      inner.appendChild(this.citationList(citations));
      panel.appendChild(inner);

      toggle.addEventListener("click", () => {
        const open = toggle.getAttribute("aria-expanded") !== "true";
        toggle.setAttribute("aria-expanded", String(open));
        panel?.setAttribute("data-open", String(open));
        panel?.toggleAttribute("inert", !open);
        if (open) this.later(() => this.scrollIntoViewIfLast(target), 220);
      });
      row.appendChild(toggle);
    }

    if (messageId) row.appendChild(this.feedbackButtons(messageId, target));
    if (row.childElementCount > 0) target.appendChild(row);
    if (panel) target.appendChild(panel);

    if (done?.flagged) {
      const note = this.el("div", "gap-note");
      note.textContent = this.t("gapLogged");
      target.appendChild(note);
    }
  }

  private scrollIntoViewIfLast(row: HTMLElement): void {
    if (row === this.log.lastElementChild) this.scroll();
  }

  private citationMark(number: number): HTMLElement {
    const mark = this.el("sup", "cite");
    mark.textContent = String(number);
    return mark;
  }

  private citationTitle(citation: Citation): string {
    const title = citation.title || citation.url || "";
    if (!citation.page) return title;
    const last = citation.pageEnd ?? citation.page;
    const pages = last > citation.page ? `${citation.page}–${last}` : String(citation.page);
    return `${title} · ${format(this.t("citationPage"), { p: pages })}`;
  }

  /** Numbers that lead to their source: its page when it has one, else the source list. */
  private citationRenderer(row: HTMLElement | null, citations: Citation[], stopped = false): CitationRenderer {
    return (number) => {
      const citation = citations[number - 1];
      // The sources of a stopped answer never arrived, so its numbers lead nowhere.
      if (!citation) return stopped ? this.doc.createTextNode("") : null;
      const mark = this.citationMark(number);
      mark.textContent = "";
      const target = this.doc.createElement(citation.url ? "a" : "button");
      if (citation.url) {
        target.setAttribute("href", citation.url);
        target.setAttribute("target", "_blank");
        target.setAttribute("rel", "noopener noreferrer");
      } else {
        target.setAttribute("type", "button");
        target.addEventListener("click", () => {
          const toggle = row?.querySelector<HTMLButtonElement>(".sources-toggle");
          if (toggle?.getAttribute("aria-expanded") === "false") toggle.click();
        });
      }
      target.textContent = String(number);
      target.title = citation.snippet;
      target.setAttribute("aria-label", format(this.t("citationNumber"), { n: number, title: this.citationTitle(citation) }));
      mark.appendChild(target);
      return mark;
    };
  }

  private citationList(citations: Citation[]): HTMLElement {
    const block = this.el("div", "citations");
    block.setAttribute("aria-label", this.t("citationsLabel"));
    citations.forEach((citation, index) => {
      const chip = citation.url ? this.doc.createElement("a") : this.doc.createElement("span");
      chip.className = "citation";
      chip.style.setProperty("--i", String(index));
      if (citation.url) {
        chip.setAttribute("href", citation.url);
        chip.setAttribute("target", "_blank");
        chip.setAttribute("rel", "noopener noreferrer");
      }
      chip.title = citation.snippet;
      const number = this.el("span", "n");
      number.textContent = String(index + 1);
      const label = this.doc.createElement("span");
      label.textContent = this.citationTitle(citation);
      chip.append(number, label);
      block.appendChild(chip);
    });
    return block;
  }

  /** A button that unfolds into a short form, or the thanks once it has been sent. */
  private renderContact(row: HTMLElement, messageId: string, sent: boolean): void {
    const settings = this.config.contactForm;
    if (!settings.enabled) return;
    const box = this.el("div", "contact");
    row.appendChild(box);

    const showSent = (): void => {
      const thanks = this.el("div", "contact-sent");
      thanks.textContent = this.t("contactSent");
      box.replaceChildren(thanks);
    };
    if (sent) {
      showSent();
      return;
    }

    const open = this.doc.createElement("button");
    open.type = "button";
    open.className = "contact-open";
    open.textContent = this.t("contactOpen");
    open.addEventListener("click", () => {
      const form = this.contactForm(messageId, showSent, () => {
        box.replaceChildren(open);
        open.focus();
      });
      box.replaceChildren(form);
      form.querySelector("input")?.focus();
      this.scrollIntoViewIfLast(row);
    });
    box.appendChild(open);
  }

  private contactForm(messageId: string, onSent: () => void, onCancel: () => void): HTMLFormElement {
    const { privacyNotice, privacyUrl } = this.config.contactForm;
    const form = this.doc.createElement("form");
    form.className = "contact-form";
    form.noValidate = true;

    const labelled = <K extends "input" | "textarea">(tag: K, label: string, limit: number): HTMLElementTagNameMap[K] => {
      const wrapper = this.doc.createElement("label");
      const caption = this.el("span", "contact-label");
      caption.textContent = label;
      const field = this.doc.createElement(tag);
      field.maxLength = limit;
      wrapper.append(caption, field);
      form.appendChild(wrapper);
      return field;
    };
    const contact = labelled("input", this.t("contactLabel"), 200);
    contact.type = "text";
    contact.required = true;
    contact.placeholder = this.t("contactPlaceholder");
    contact.setAttribute("autocomplete", "email");
    const note = labelled("textarea", this.t("contactNoteLabel"), 1000);
    note.rows = 2;

    const notice = this.el("p", "contact-notice");
    notice.textContent = privacyNotice || this.t("contactPrivacy");
    if (privacyUrl) {
      const link = this.doc.createElement("a");
      link.href = privacyUrl;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      link.textContent = this.t("contactPrivacyLink");
      notice.append(" ", link);
    }
    const error = this.el("p", "contact-error");
    error.setAttribute("role", "alert");

    const actions = this.el("div", "contact-actions");
    const cancel = this.doc.createElement("button");
    cancel.type = "button";
    cancel.className = "contact-cancel";
    cancel.textContent = this.t("contactCancel");
    cancel.addEventListener("click", onCancel);
    const send = this.doc.createElement("button");
    send.type = "submit";
    send.className = "contact-send";
    send.textContent = this.t("contactSend");
    actions.append(cancel, send);
    form.append(notice, error, actions);

    form.addEventListener("submit", (event) => {
      event.preventDefault();
      if (send.disabled) return;
      const value = contact.value.trim();
      const usable = value.length >= 3;
      contact.setAttribute("aria-invalid", String(!usable));
      error.textContent = usable ? "" : this.t("contactInvalid");
      if (!usable) {
        contact.focus();
        return;
      }
      send.disabled = cancel.disabled = true;
      void this.api.sendContact(messageId, value, note.value.trim()).then((stored) => {
        if (stored) {
          this.markContactSent(messageId);
          onSent();
          return;
        }
        send.disabled = cancel.disabled = false;
        error.textContent = this.t("contactFailed");
      });
    });
    return form;
  }

  private feedbackButtons(messageId: string, target: HTMLElement): HTMLElement {
    const row = this.el("div", "feedback");
    for (const value of ["up", "down"] as const) {
      const button = this.doc.createElement("button");
      button.type = "button";
      button.appendChild(this.icon(value, 15));
      button.setAttribute("aria-label", this.t(value === "up" ? "feedbackUp" : "feedbackDown"));
      button.setAttribute("aria-pressed", "false");
      button.dataset.value = value;
      button.addEventListener("animationend", (event) => {
        if (event.target === button || (event.target as Element).localName === "svg") delete button.dataset.pop;
      });
      button.addEventListener("click", () => {
        if (button.getAttribute("aria-pressed") === "true") return;
        for (const sibling of Array.from(row.children)) {
          sibling.setAttribute("aria-pressed", "false");
        }
        button.setAttribute("aria-pressed", "true");
        // Restart the press animation even on a quick second tap.
        delete button.dataset.pop;
        void button.offsetWidth;
        button.dataset.pop = value;
        this.status.textContent = this.t("feedbackThanks");
        void this.api.sendFeedback(messageId, value);
        target.querySelector(".reasons")?.remove();
        if (value === "down") {
          target.appendChild(this.feedbackReasons(messageId));
          this.scrollIntoViewIfLast(target);
        }
      });
      row.appendChild(button);
    }
    return row;
  }

  private feedbackReasons(messageId: string): HTMLElement {
    const box = this.el("div", "reasons");
    box.setAttribute("role", "group");
    box.setAttribute("aria-label", this.t("reasonsLabel"));
    const label = this.el("span", "reasons-label");
    label.setAttribute("aria-hidden", "true");
    label.textContent = this.t("reasonsLabel");
    box.appendChild(label);
    for (const [reason, key] of Object.entries(FEEDBACK_REASONS) as [FeedbackReason, MessageKey][]) {
      const button = this.doc.createElement("button");
      button.type = "button";
      button.textContent = this.t(key);
      button.setAttribute("aria-pressed", "false");
      button.addEventListener("click", () => {
        if (button.getAttribute("aria-pressed") === "true") return;
        for (const other of box.querySelectorAll("button")) other.setAttribute("aria-pressed", String(other === button));
        this.status.textContent = this.t("feedbackThanks");
        void this.api.sendFeedback(messageId, "down", reason);
      });
      box.appendChild(button);
    }
    return box;
  }

  // ---------- send ----------

  async submit(): Promise<void> {
    await this.send(this.input.value.trim(), "typed");
  }

  private async send(message: string, source: QuestionSource): Promise<void> {
    if (!message || this.busy) return;
    if (source === "typed" && this.input.value.trim() === message) this.input.value = "";

    const userRow = this.messageRow("user");
    const bubble = this.el("div", "bubble");
    bubble.textContent = message;
    userRow.appendChild(bubble);
    this.log.appendChild(userRow);
    this.restartButton.hidden = false;
    this.setBusy(true);
    this.scroll();

    const turn: Turn = {
      question: message,
      source,
      controller: new AbortController(),
      userRow,
      startedAt: performance.now(),
      typing: null,
      typingTimer: 0,
      thought: null,
      steps: null,
      title: null,
      lastStep: null,
      abstained: false,
      queue: [],
      stepping: false,
      container: null,
      bubble: null,
      received: "",
      shown: 0,
      revealTimer: 0,
      streamDone: false,
      citations: [],
      messageId: null,
      done: null,
      quickReplies: [],
      followUps: [],
      stopped: false,
    };

    this.activeTurn = turn;
    this.latestTurn = turn;
    turn.typingTimer = this.later(() => {
      if (this.activeTurn !== turn || turn.thought || turn.container) return;
      const typing = this.el("div", "typing");
      typing.setAttribute("aria-hidden", "true");
      typing.append(this.el("i", ""), this.el("i", ""), this.el("i", ""));
      this.log.appendChild(typing);
      turn.typing = typing;
      this.setPresence("presenceThinking");
      this.scroll();
    }, TYPING_DELAY_MS);

    const transport: Transport = this.options.transport
      ?? ((text, id, handlers) => this.api.stream(text, id, handlers, turn.controller.signal));
    const live = <A extends unknown[]>(fn: (...args: A) => void) => (...args: A): void => {
      if (this.activeTurn === turn && !turn.streamDone) fn(...args);
    };
    try {
      await transport(message, this.conversationId, {
        onConversation: live((conversationId, messageId) => {
          if (this.persist) this.storeConversation(conversationId);
          else this.conversationId = conversationId;
          turn.messageId = messageId;
          const receipt = this.el("div", "receipt");
          receipt.textContent = this.t("received");
          userRow.appendChild(receipt);
        }),
        onStatus: live((stage, detail) => {
          if (stage) this.pushStage(turn, { name: stage, detail });
        }),
        onToken: live((text) => {
          turn.received += text;
          this.reveal(turn);
        }),
        onCitations: live((citations) => {
          turn.citations = citations;
        }),
        onQuickReplies: live((items) => {
          turn.quickReplies = items;
        }),
        onFollowUps: (items) => {
          // Sent after done, so it bypasses the live() gate; a newer turn or a reset wins.
          if (this.latestTurn !== turn || turn.stopped) return;
          turn.followUps = items.slice(0, 2);
          if (this.activeTurn !== turn && turn.received.trim()) this.showFollowUps(turn.followUps);
        },
        onDone: live((info) => {
          turn.done = info;
          turn.streamDone = true;
          this.reveal(turn);
        }),
        onError: live((error) => this.fail(turn, error)),
      });
    } catch {
      if (!turn.streamDone) this.fail(turn);
    }

    if (this.activeTurn !== turn || turn.streamDone) return;
    if (this.options.transport && turn.received.trim()) {
      // Embedded previews may provide text-only transports without a terminal event.
      turn.streamDone = true;
      this.reveal(turn);
    } else {
      this.fail(turn);
    }
  }
}
