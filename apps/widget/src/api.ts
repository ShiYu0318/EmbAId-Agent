import { SseParser } from "./sse";
import { ServerError } from "./types";
import type { Citation, EmbedOptions, Feedback, FeedbackReason, StreamHandlers, WidgetConfig } from "./types";

export const DEFAULT_CONFIG: WidgetConfig = {
  primaryColor: "#0033ff",
  position: "bottom-right",
  // Empty on purpose: the widget falls back to its own copy in the visitor's language.
  greeting: "",
  starterQuestions: [],
  botName: "",
  botAvatarUrl: null,
  theme: "auto",
  locale: "zh-TW",
  panelBackground: null,
  launcher: { kind: "icon", icon: "chat", emoji: "", color: null, mascotUrl: null, mascotSize: 120 },
  windowSize: { width: 400, height: 640 },
  conversationMemory: "tab",
  contactForm: { enabled: false, privacyNotice: "", privacyUrl: null },
};

const LAUNCHER_KINDS = new Set(["icon", "emoji", "mascot"]);
const LAUNCHER_ICONS = new Set(["chat", "sparkle", "help", "bot"]);
const text = (value: unknown): string | null => (typeof value === "string" && value ? value : null);
const size = (value: unknown, fallback: number): number =>
  typeof value === "number" && Number.isFinite(value) ? value : fallback;

function normalizeLauncher(raw: unknown): WidgetConfig["launcher"] {
  const base = DEFAULT_CONFIG.launcher;
  if (!raw || typeof raw !== "object") return { ...base };
  const r = raw as Record<string, unknown>;
  const launcher = {
    kind: LAUNCHER_KINDS.has(String(r.kind)) ? (r.kind as WidgetConfig["launcher"]["kind"]) : base.kind,
    icon: LAUNCHER_ICONS.has(String(r.icon)) ? (r.icon as WidgetConfig["launcher"]["icon"]) : base.icon,
    emoji: text(r.emoji) ?? "",
    color: text(r.color),
    mascotUrl: text(r.mascot_url),
    mascotSize: size(r.mascot_size, base.mascotSize),
  };
  // A launcher missing what it needs falls back to the plain icon rather than an empty button.
  if ((launcher.kind === "emoji" && !launcher.emoji) || (launcher.kind === "mascot" && !launcher.mascotUrl)) {
    launcher.kind = "icon";
  }
  return launcher;
}

export type { StreamHandlers } from "./types";

function normalizeConfig(raw: Record<string, unknown>): WidgetConfig {
  const config = { ...DEFAULT_CONFIG };
  if (typeof raw.primary_color === "string") config.primaryColor = raw.primary_color;
  if (typeof raw.position === "string") config.position = raw.position as WidgetConfig["position"];
  if (typeof raw.greeting === "string") config.greeting = raw.greeting;
  if (Array.isArray(raw.starter_questions)) {
    config.starterQuestions = raw.starter_questions.filter(
      (item): item is string => typeof item === "string",
    );
  }
  if (typeof raw.bot_name === "string") config.botName = raw.bot_name;
  if (typeof raw.bot_avatar_url === "string") config.botAvatarUrl = raw.bot_avatar_url;
  if (typeof raw.theme === "string") config.theme = raw.theme as WidgetConfig["theme"];
  if (typeof raw.locale === "string") config.locale = raw.locale as WidgetConfig["locale"];
  config.panelBackground = text(raw.panel_background);
  config.launcher = normalizeLauncher(raw.launcher);
  const windowSize = (raw.window_size ?? {}) as Record<string, unknown>;
  config.windowSize = {
    width: size(windowSize.width, DEFAULT_CONFIG.windowSize.width),
    height: size(windowSize.height, DEFAULT_CONFIG.windowSize.height),
  };
  config.conversationMemory = raw.conversation_memory === "browser" ? "browser" : "tab";
  const contactForm = (raw.contact_form ?? {}) as Record<string, unknown>;
  const privacyUrl = text(contactForm.privacy_url);
  config.contactForm = {
    enabled: contactForm.enabled === true,
    privacyNotice: text(contactForm.privacy_notice) ?? "",
    privacyUrl: privacyUrl && /^https?:\/\//i.test(privacyUrl) ? privacyUrl : null,
  };
  return config;
}

function parseCitations(payload: unknown): Citation[] {
  if (!payload || typeof payload !== "object") return [];
  const items = (payload as { items?: unknown }).items;
  if (!Array.isArray(items)) return [];

  return items.flatMap((item) => {
    if (!item || typeof item !== "object") return [];
    const record = item as Record<string, unknown>;
    return [
      {
        chunkId: String(record.chunk_id ?? ""),
        documentId: String(record.document_id ?? ""),
        title: String(record.title ?? ""),
        url: typeof record.url === "string" ? record.url : null,
        snippet: String(record.snippet ?? ""),
        page: typeof record.page === "number" ? record.page : null,
        pageEnd: typeof record.page_end === "number" ? record.page_end : null,
      },
    ];
  });
}

export class ApiClient {
  private feedback: Promise<void> = Promise.resolve();

  constructor(private readonly options: EmbedOptions) {}

  private headers(): Record<string, string> {
    return {
      "Content-Type": "application/json",
      "X-API-Key": this.options.apiKey,
    };
  }

  async loadConfig(): Promise<WidgetConfig> {
    try {
      const response = await fetch(`${this.options.apiUrl}/v1/widget-config`, {
        headers: this.headers(),
      });
      if (!response.ok) return { ...DEFAULT_CONFIG };
      return normalizeConfig((await response.json()) as Record<string, unknown>);
    } catch {
      return { ...DEFAULT_CONFIG };
    }
  }

  sendFeedback(messageId: string, value: Feedback, reason?: FeedbackReason): Promise<void> {
    // One at a time: a reason follows its thumbs down, and the last press has to win.
    this.feedback = this.feedback.then(async () => {
      await fetch(`${this.options.apiUrl}/v1/messages/${messageId}/feedback`, {
        method: "POST",
        headers: this.headers(),
        body: JSON.stringify(reason ? { value, reason } : { value }),
      }).catch(() => undefined);
    });
    return this.feedback;
  }

  /** Whether the request was stored; the visitor is told when it was not. */
  async sendContact(messageId: string, contact: string, note: string): Promise<boolean> {
    try {
      const response = await fetch(`${this.options.apiUrl}/v1/messages/${messageId}/contact-request`, {
        method: "POST",
        headers: this.headers(),
        body: JSON.stringify({ contact, note: note || null }),
      });
      return response.ok;
    } catch {
      return false;
    }
  }

  async stream(
    message: string,
    conversationId: string | null,
    handlers: StreamHandlers,
    signal?: AbortSignal,
  ): Promise<void> {
    const post = (id: string | null): Promise<Response> =>
      fetch(`${this.options.apiUrl}/v1/chat`, {
        method: "POST",
        headers: this.headers(),
        body: JSON.stringify({ message, conversation_id: id }),
        ...(signal ? { signal } : {}),
      });
    let response: Response;
    try {
      response = await post(conversationId);
      // The owner deleted the conversation this browser still remembers: start a new one.
      if (response.status === 404 && conversationId) response = await post(null);
    } catch (error) {
      handlers.onError?.(error as Error);
      return;
    }

    if (response.status === 429) {
      handlers.onError?.(new ServerError("too many messages", "rate_limited"));
      return;
    }
    if (response.status === 403) {
      const detail = await response.json().then((body) => (body as { detail?: { code?: unknown } }).detail, () => null);
      if (detail?.code === "usage_limit_reached") {
        handlers.onError?.(new ServerError("the assistant is out of tokens", "usage_limit_reached"));
        return;
      }
    }
    if (!response.ok || !response.body) {
      handlers.onError?.(new Error(`request failed with status ${response.status}`));
      return;
    }

    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    const parser = new SseParser();

    const dispatch = (event: string, data: string): void => {
      let payload: unknown = null;
      try {
        payload = JSON.parse(data);
      } catch {
        return;
      }

      if (event === "conversation") {
        const record = payload as Record<string, string>;
        handlers.onConversation?.(record.conversation_id ?? "", record.message_id ?? "");
      } else if (event === "status") {
        const record = (payload ?? {}) as Record<string, unknown>;
        handlers.onStatus?.(String(record.stage ?? ""), record);
      } else if (event === "token") {
        handlers.onToken?.(String((payload as Record<string, unknown>).text ?? ""));
      } else if (event === "citations") {
        handlers.onCitations?.(parseCitations(payload));
      } else if (event === "quick_replies") {
        const items = (payload as { items?: unknown }).items;
        if (Array.isArray(items)) handlers.onQuickReplies?.(items.map(String).filter(Boolean));
      } else if (event === "follow_ups") {
        const items = (payload as { items?: unknown }).items;
        if (Array.isArray(items)) handlers.onFollowUps?.(items.map(String).filter(Boolean));
      } else if (event === "done") {
        const record = (payload ?? {}) as Record<string, unknown>;
        handlers.onDone?.({
          answered: Boolean(record.answered),
          confidence: typeof record.confidence === "number" ? record.confidence : null,
          flagged: Boolean(record.flagged),
        });
      } else if (event === "error") {
        // The server reports a failure mid-stream in-band, since the status is already sent.
        const record = (payload ?? {}) as Record<string, unknown>;
        handlers.onError?.(new ServerError(String(record.message ?? "stream failed"), String(record.code ?? "error")));
      }
    };

    try {
      for (;;) {
        const { done, value } = await reader.read();
        if (done) break;
        for (const frame of parser.push(decoder.decode(value, { stream: true }))) {
          dispatch(frame.event, frame.data);
        }
      }
      for (const frame of parser.flush()) {
        dispatch(frame.event, frame.data);
      }
    } catch (error) {
      handlers.onError?.(error as Error);
    }
  }
}
