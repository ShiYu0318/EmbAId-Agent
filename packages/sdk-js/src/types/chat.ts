import type { JsonObject, RequestOptions, Timestamp } from "./common.js";

export interface Citation {
  chunk_id: string;
  document_id: string;
  title: string;
  url: string | null;
  snippet: string;
  /** Pages of a PDF, 1-based; null for web pages and documents indexed before pages were kept. */
  page?: number | null;
  page_end?: number | null;
  /** Characters of the document's extracted text. */
  start?: number | null;
  end?: number | null;
}

export interface RetrievalHit {
  chunk_id: string;
  document_id: string;
  score: number;
  rank: number;
}

export interface RetrievalTrace {
  original_query: string;
  rewritten_query: string | null;
  /** Null when routing is off; "direct" means small talk answered without retrieval. */
  route?: "direct" | "retrieve" | null;
  route_method?: "rule" | "model" | "default" | null;
  vector_hits: RetrievalHit[];
  lexical_hits: RetrievalHit[];
  fused_hits: RetrievalHit[];
  reranked_hits: RetrievalHit[];
  confidence_score: number | null;
  confidence_threshold: number | null;
  answered: boolean;
  refusal_reason: string | null;
  /** Why the model wrote no answer, when the visitor was shown the passages instead. */
  model_failure?: string | null;
  /** What decided whether to answer. */
  evidence_check?: "reranker" | "model" | "fused" | "document" | null;
  /** Passages left out because a better-ranked one says the same. */
  repeats_skipped?: number;
  timings_ms: Record<string, number>;
  /** "provider/model" used for this answer; absent in traces stored before it was recorded. */
  models?: { chat: string | null; embedding: string | null };
  /** One entry per retrieval round when adaptive retrieval is on (round 1 included). */
  rounds?: Array<{
    round: number;
    query: string;
    new_candidates: number;
    pool: number;
    /** Null when the chat model judged the passages: its yes or no is not a score. */
    confidence: number | null;
    /** Retry rounds only: best score against the visitor's question and the reformulated query. */
    question_confidence?: number;
    query_confidence?: number;
    timings_ms: Record<string, number>;
  }>;
}

/** The stored trace of one message, with what each chunk id in it stands for. */
export interface MessageTrace {
  message_id: string;
  conversation_id: string;
  confidence_score: number | null;
  created_at: Timestamp;
  /** Empty for a message without retrieval. */
  trace: Partial<RetrievalTrace>;
  chunks: Record<string, { document_title: string; excerpt: string }>;
}

export interface ChatRequest {
  message: string;
  /** Continues an existing conversation. Omit to start a new one. */
  conversationId?: string;
  /** Stable identifier for the end user, used for analytics and rate limiting. */
  visitorId?: string;
  /** @deprecated Has no effect: the API derives the channel from the key and the origin. */
  channel?: "widget" | "api" | "slack" | "email";
  locale?: string;
  /**
   * Answers only from documents carrying all of these tag names. Whoever sends the question chooses
   * them, so they narrow an answer and do not protect a document.
   */
  tags?: string[];
  /** @deprecated Has no effect: the system prompt is a project setting. */
  systemPrompt?: string;
  /** @deprecated Has no effect: the stream always includes the `trace` event. */
  includeTrace?: boolean;
}

export type ChatOptions = ChatRequest & RequestOptions;

export interface ConversationEvent {
  type: "conversation";
  conversationId: string;
  messageId: string;
}

export interface TokenEvent {
  type: "token";
  /** Incremental text to append to what has already been received. */
  text: string;
}

export interface CitationsEvent {
  type: "citations";
  /** Item n (1-based) is what `[n]` in the answer refers to. */
  citations: Citation[];
}

export interface TraceEvent {
  type: "trace";
  trace: RetrievalTrace;
}

/** A retrieval stage has started, e.g. `searching` or `generating`. */
export interface StatusEvent {
  type: "status";
  stage: string;
  /** Everything the server sent with the stage, including `stage` itself. */
  detail: JsonObject;
}

/** Suggested follow-up choices the visitor can pick instead of typing. */
export interface QuickRepliesEvent {
  type: "quick_replies";
  items: string[];
}

export interface DoneEvent {
  type: "done";
  /** False when the assistant declined to answer. */
  answered: boolean;
  /**
   * Evidence score of the reply. Null when nothing was scored: small talk, a question about one
   * whole document, a search that found nothing, or evidence the chat model judged because no
   * reranker was available.
   */
  confidence: number | null;
  /** True when the question was logged as a knowledge gap. */
  flagged: boolean;
}

export interface ErrorEvent {
  type: "error";
  code: string;
  message: string;
}

/** An event the SDK does not model yet. Forward compatible by design. */
export interface UnknownEvent {
  type: "unknown";
  event: string;
  data: JsonObject | string;
}

export type ChatStreamEvent =
  | ConversationEvent
  | StatusEvent
  | TokenEvent
  | QuickRepliesEvent
  | CitationsEvent
  | TraceEvent
  | DoneEvent
  | ErrorEvent
  | UnknownEvent;

export interface ChatResult {
  answer: string;
  citations: Citation[];
  trace: RetrievalTrace | null;
  conversationId: string;
  messageId: string;
  /** False when the assistant declined to answer. */
  answered: boolean;
  /** True when the question was logged as a knowledge gap. */
  flagged: boolean;
  quickReplies: string[];
  /** Why the assistant declined, taken from the retrieval trace. */
  refusalReason: string | null;
  confidenceScore: number | null;
}

export type FeedbackValue = "up" | "down";

/** Why an answer did not help; goes with "down". */
export type FeedbackReason = "incorrect" | "incomplete" | "outdated" | "irrelevant";

export interface FeedbackResponse {
  message_id: string;
  feedback: FeedbackValue;
  reason: FeedbackReason | null;
}
