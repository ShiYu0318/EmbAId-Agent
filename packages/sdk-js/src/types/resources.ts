import type { ChatProvider, EmbeddingProvider, JsonObject, Timestamp } from "./common";

export type KeyKind = "publishable" | "secret" | "sandbox";

export interface Project {
  id: string;
  org_id: string;
  name: string;
  template: string | null;
  system_prompt: string | null;
  chat_provider: ChatProvider;
  chat_model: string;
  embedding_provider: EmbeddingProvider;
  embedding_model: string;
  default_locale: string;
  widget_config: WidgetConfig;
  confidence_threshold: number;
  staleness_days: number;
  /** null keeps conversations until they are deleted by hand. */
  conversation_retention_days: number | null;
  /** null sets no limit. */
  monthly_token_limit: number | null;
  created_at: Timestamp;
}

export interface ProjectCreateParams {
  name: string;
  template?: string;
  chat_provider?: ChatProvider;
  chat_model?: string;
  embedding_provider?: EmbeddingProvider;
  embedding_model?: string;
  default_locale?: string;
  confidence_threshold?: number;
  staleness_days?: number;
  system_prompt?: string;
}

export type ProjectUpdateParams = Partial<Omit<ProjectCreateParams, "template">> & {
  conversation_retention_days?: number | null;
  monthly_token_limit?: number | null;
};

/** Tokens used by answers this calendar month, UTC. */
export interface Usage {
  month: string;
  prompt_tokens: number;
  completion_tokens: number;
  monthly_token_limit: number | null;
  limit_reached: boolean;
  resets_at: Timestamp;
}

export interface WidgetConfig {
  greeting: string;
  suggested_questions: string[];
  bot_name: string;
  bot_avatar_url: string | null;
  persona: string;
  accent_color: string;
  /** "browser" keeps a visitor's conversation across tabs and visits for a day. */
  conversation_memory?: "tab" | "browser";
  contact_form_enabled?: boolean;
  contact_privacy_notice?: string;
  contact_privacy_url?: string | null;
}

export interface ProjectTemplate {
  key: string;
  name: string;
  description: string;
}

export interface ApiKey {
  id: string;
  project_id: string;
  name: string;
  type: KeyKind;
  key_prefix: string;
  allowed_origins: string[];
  rate_limit_per_minute: number;
  revoked_at: Timestamp | null;
  created_at: Timestamp;
}

export interface ApiKeyCreated extends ApiKey {
  key: string;
}

export interface ApiKeyCreateParams {
  type: KeyKind;
  name?: string;
  allowed_origins?: string[];
  rate_limit_per_minute?: number;
}

export interface CrawlProgress {
  phase: "crawling" | "indexing" | "finished";
  pages_fetched: number;
  pages_failed: number;
  page_error?: string | null;
  documents_total: number;
  documents_indexed: number;
  documents_failed: number;
}

export interface Source {
  id: string;
  project_id: string;
  type: string;
  config: JsonObject;
  schedule: string | null;
  status: string;
  last_run_at: Timestamp | null;
  last_error: string | null;
  created_at: Timestamp;
  progress?: CrawlProgress | null;
}

export interface SourceCreateParams {
  type: "url_crawl" | "sitemap" | "notion" | "google_docs";
  config: JsonObject;
  schedule?: string;
}

export interface DocumentSummary {
  id: string;
  project_id: string;
  source_id: string | null;
  title: string;
  url: string | null;
  status: string;
  chunk_count: number;
  is_stale: boolean;
  last_verified_at: Timestamp | null;
  valid_from: Timestamp | null;
  /** The first moment no longer covered. */
  valid_until: Timestamp | null;
  /** False outside the validity period: kept, but not used in answers. */
  in_effect: boolean;
  created_at: Timestamp;
  tags: string[];
}

export interface DocumentUpdateParams {
  title?: string;
  enabled?: boolean;
  /** ISO 8601 with a time zone; null clears it. */
  valid_from?: Timestamp | null;
  valid_until?: Timestamp | null;
}

export interface Tag {
  id: string;
  project_id: string;
  name: string;
  created_at: Timestamp;
}

export interface KnowledgeGap {
  id: string;
  project_id: string;
  question_text: string;
  occurrence_count: number;
  draft_answer: string | null;
  status: "open" | "draft_ready" | "resolved";
  checked_at: Timestamp | null;
  /** Since when the knowledge base answers it; settle it with `knowledgeGaps.resolve`. */
  answerable_at: Timestamp | null;
  created_at: Timestamp;
  updated_at: Timestamp;
}

/** A visitor who asked for a person after a declined answer. */
export interface ContactRequest {
  id: string;
  project_id: string;
  conversation_id: string;
  message_id: string;
  channel: string;
  question_text: string;
  contact: string;
  note: string | null;
  status: "open" | "handled";
  created_at: Timestamp;
  updated_at: Timestamp;
}

export interface ContactRequestPage {
  items: ContactRequest[];
  total: number;
  limit: number;
  offset: number;
}

export type QualityExpected = "answer" | "refuse";

export interface QualityCase {
  id: string;
  project_id: string;
  question: string;
  expected: QualityExpected;
  document_id: string | null;
  document_title: string | null;
  created_at: Timestamp;
}

export interface QualityRunSettings {
  chat_model: string;
  embedding_model: string;
  confidence_threshold: number;
  candidates: number;
  top_k: number;
  system_prompt: string;
  documents: number;
}

export interface QualityRun {
  id: string;
  project_id: string;
  status: "queued" | "running" | "done" | "failed";
  error: string | null;
  settings: Partial<QualityRunSettings>;
  total: number;
  passed: number;
  created_at: Timestamp;
  updated_at: Timestamp;
}

export interface QualityResult {
  case_id: string | null;
  question: string;
  expected: QualityExpected;
  expected_title: string | null;
  passed: boolean;
  /** "refused", "answered", "wrong_source", "source_missing" or the code of a model failure. */
  reason: string | null;
  answer: string;
  confidence: number | null;
  sources: { document_id: string; title: string }[];
  duration_ms: number | null;
  change: "fixed" | "broken" | "same" | "new" | null;
  previous_answer: string | null;
  previous_reason: string | null;
}

export interface QualityRunDetail extends QualityRun {
  compared_with: QualityRun | null;
  results: QualityResult[];
}

export interface Analytics {
  project_id: string;
  range_days: number;
  conversations: number;
  messages: number;
  refusals: number;
  refusal_rate: number;
  thumbs_up: number;
  thumbs_down: number;
  /** How many times each reason was given with a thumbs down. */
  feedback_reasons: Record<string, number>;
  satisfaction_rate: number | null;
  average_confidence: number | null;
  prompt_tokens: number;
  completion_tokens: number;
  stale_documents: number;
}

export interface Webhook {
  id: string;
  project_id: string;
  url: string;
  subscribed_events: string[];
  active: boolean;
  created_at: Timestamp;
}

export interface WebhookCreated extends Webhook {
  secret: string;
}

export interface WebhookCreateParams {
  url: string;
  subscribed_events: string[];
}
