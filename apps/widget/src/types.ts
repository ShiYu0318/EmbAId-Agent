export type Corner = "bottom-right" | "bottom-left" | "top-right" | "top-left";

export type ThemeMode = "light" | "dark" | "auto";

export type LauncherIcon = "chat" | "sparkle" | "help" | "bot";

export interface LauncherConfig {
  kind: "icon" | "emoji" | "mascot";
  icon: LauncherIcon;
  emoji: string;
  /** null uses the accent colour. */
  color: string | null;
  mascotUrl: string | null;
  /** Mascot height in px. */
  mascotSize: number;
}

export type Locale = "zh-TW" | "en";

export interface WidgetConfig {
  primaryColor: string;
  position: Corner;
  greeting: string;
  starterQuestions: string[];
  botName: string;
  botAvatarUrl: string | null;
  theme: ThemeMode;
  locale: Locale;
  /** null follows the light/dark theme. */
  panelBackground: string | null;
  launcher: LauncherConfig;
  /** The owner's default; a visitor's own resize wins. */
  windowSize: { width: number; height: number };
  /**
   * "tab": the conversation ends with the tab. "browser": it follows the visitor across tabs
   * and visits until a day after the last message.
   */
  conversationMemory: "tab" | "browser";
  /** Lets a visitor ask for a person when an answer was declined. */
  contactForm: ContactFormConfig;
}

export interface ContactFormConfig {
  enabled: boolean;
  /** Empty shows the widget's own sentence. */
  privacyNotice: string;
  privacyUrl: string | null;
}

export interface DoneInfo {
  answered: boolean;
  /** Best evidence score, 0–1, when the server reports it. */
  confidence: number | null;
  /** True when the question was logged as a knowledge gap. */
  flagged: boolean;
}

/** A failure the server reported in the stream, as opposed to a lost connection. */
export class ServerError extends Error {
  constructor(message: string, readonly code: string) {
    super(message);
    this.name = "ServerError";
  }
}

export interface StreamHandlers {
  onConversation?(conversationId: string, messageId: string): void;
  onStatus?(stage: string, detail: Record<string, unknown>): void;
  onToken?(text: string): void;
  onCitations?(citations: Citation[]): void;
  onQuickReplies?(items: string[]): void;
  /** Follow-up suggestions; may arrive after onDone. */
  onFollowUps?(items: string[]): void;
  onDone?(info: DoneInfo): void;
  onError?(error: Error): void;
}

/** Produces one reply. The default talks to /v1/chat; hosts can script it instead. */
export type Transport = (
  message: string,
  conversationId: string | null,
  handlers: StreamHandlers,
) => Promise<void>;

export interface EmbedOptions {
  apiKey: string;
  projectId: string;
  apiUrl: string;
  /** Settings layered over the server's widget config. */
  config?: Partial<WidgetConfig>;
  /** Fetch /v1/widget-config before mounting (default true). */
  fetchConfig?: boolean;
  /** "floating" (default): launcher plus popover. "inline": fills its container, always open. */
  mode?: "floating" | "inline";
  /** Replace the network call, e.g. for scripted demos and previews. */
  transport?: Transport;
  /** Keep the conversation id in sessionStorage (default true for floating). */
  persist?: boolean;
  /** Allow WebMCP to stage an editable question without sending it (default false). */
  webMcp?: boolean;
}

export interface Citation {
  chunkId: string;
  documentId: string;
  title: string;
  url: string | null;
  snippet: string;
  /** Page of a PDF, 1-based; absent for web pages and older documents. */
  page?: number | null;
  pageEnd?: number | null;
}

export type Feedback = "up" | "down";

/** Why an answer did not help; goes with a thumbs down. */
export type FeedbackReason = "incorrect" | "incomplete" | "outdated" | "irrelevant";
