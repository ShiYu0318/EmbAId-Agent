export type ChatProvider =
  | "anthropic"
  | "openai"
  | "ollama"
  | "openrouter"
  | "groq"
  | "gemini"
  | "mistral"
  | "deepseek"
  | "openai_compatible"
  | "azure_openai"
  | "bedrock"
  | "vertex";
export type EmbeddingProvider =
  | "openai"
  | "ollama"
  | "gemini"
  | "openai_compatible"
  | "azure_openai"
  | "bedrock"
  | "vertex";
export type ApiKeyType = "publishable" | "secret" | "sandbox";
export type SourceType = "url_crawl" | "sitemap" | "notion" | "google_docs";
export type DocumentStatus = "pending" | "processing" | "ready" | "failed";
export type GapStatus = "open" | "draft_ready" | "resolved";
export type FeedbackValue = "up" | "down";

export type FeedbackReason = "incorrect" | "incomplete" | "outdated" | "irrelevant";

export interface AuthUser {
  id: string;
  email: string;
  display_name: string | null;
  avatar_url: string | null;
  locale: string;
  /** False for accounts created through Google that have not set a password. */
  has_password?: boolean;
}

export interface Organization {
  id: string;
  name: string;
  created_at: string;
}

export interface TokenResponse {
  access_token: string;
  refresh_token: string;
  token_type: string;
  user: AuthUser;
}

export interface SignupBody {
  email: string;
  password: string;
  display_name?: string;
  organization_name?: string;
}

export interface LoginBody {
  email: string;
  password: string;
}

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
  /** Retrieval overrides; null follows the server default in retrieval_defaults. */
  retrieval_candidates?: number | null;
  retrieval_top_k?: number | null;
  rerank_min_score?: number | null;
  /** null keeps conversations until they are deleted by hand. */
  conversation_retention_days?: number | null;
  /** null sets no limit. */
  monthly_token_limit?: number | null;
  retrieval_defaults?: { candidates: number; top_k: number; rerank_min_score: number };
  created_at: string;
}

export interface ProjectCreateBody {
  name: string;
  template?: string | null;
  system_prompt?: string | null;
  chat_provider?: ChatProvider;
  chat_model?: string;
  embedding_provider?: EmbeddingProvider;
  embedding_model?: string;
  default_locale?: string;
  confidence_threshold?: number;
  staleness_days?: number;
}

export interface ProjectUpdateBody {
  name?: string;
  system_prompt?: string | null;
  chat_provider?: ChatProvider;
  chat_model?: string;
  embedding_provider?: EmbeddingProvider;
  embedding_model?: string;
  default_locale?: string;
  confidence_threshold?: number;
  staleness_days?: number;
  retrieval_candidates?: number | null;
  retrieval_top_k?: number | null;
  rerank_min_score?: number | null;
  conversation_retention_days?: number | null;
  monthly_token_limit?: number | null;
}

/** Tokens used by answers this calendar month, UTC. */
export interface Usage {
  month: string;
  prompt_tokens: number;
  completion_tokens: number;
  monthly_token_limit: number | null;
  limit_reached: boolean;
  resets_at: string;
}

/** Starter questions the API wrote from the crawled site, offered as drafts. */
export interface GeneratedQuestions {
  questions: string[];
  generated_at: string | null;
}

export interface WidgetConfig {
  greeting: string;
  suggested_questions: string[];
  bot_name: string;
  bot_avatar_url: string | null;
  persona: string;
  accent_color: string;
  theme: "light" | "dark" | "auto";
  position: "bottom-right" | "bottom-left" | "top-right" | "top-left";
  /** null follows the light/dark theme. */
  panel_background: string | null;
  launcher_kind: "icon" | "emoji" | "mascot";
  launcher_icon: "chat" | "sparkle" | "help" | "bot";
  launcher_emoji: string;
  /** null uses the accent colour. */
  launcher_color: string | null;
  mascot_url: string | null;
  mascot_size: number;
  window_width: number;
  window_height: number;
  /** "browser" keeps a visitor's conversation across tabs and visits for a day. */
  conversation_memory: "tab" | "browser";
  contact_form_enabled: boolean;
  /** Empty shows the widget's own sentence. */
  contact_privacy_notice: string;
  contact_privacy_url: string | null;
}

export interface ProjectTemplate {
  key: string;
  name: string;
  description: string;
  system_prompt: string;
  greeting: string;
  suggested_questions: string[];
  bot_name: string;
  persona: string;
}

export interface ApiKey {
  id: string;
  project_id: string;
  name: string;
  type: ApiKeyType;
  key_prefix: string;
  allowed_origins: string[];
  rate_limit_per_minute: number;
  revoked_at: string | null;
  created_at: string;
}

export interface ApiKeyCreated extends ApiKey {
  key: string;
}

export type AllowedOriginType = "website" | "app";
type AllowedOriginInput = string | { type: AllowedOriginType; value: string };

export interface ApiKeyCreateBody {
  type: ApiKeyType;
  name: string;
  allowed_origins?: AllowedOriginInput[];
  rate_limit_per_minute?: number;
}

export interface ApiKeyUpdateBody {
  name?: string;
  allowed_origins?: AllowedOriginInput[];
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

export type IngestionStep = "fetch" | "parse" | "ocr" | "embed" | "store";

export type SourceSchedule = "daily" | "weekly";

export interface Source {
  id: string;
  project_id: string;
  type: string;
  config: Record<string, unknown>;
  schedule: SourceSchedule | null;
  status: string;
  last_run_at: string | null;
  last_error: string | null;
  current_step?: IngestionStep | null;
  failed_step?: IngestionStep | null;
  created_at: string;
  progress?: CrawlProgress | null;
}

export interface SourceCreateBody {
  type: SourceType;
  config: Record<string, unknown>;
  schedule?: SourceSchedule | null;
}

export interface DocumentSummary {
  current_step?: IngestionStep | null;
  failed_step?: IngestionStep | null;
  id: string;
  project_id: string;
  source_id: string | null;
  title: string;
  url: string | null;
  status: string;
  error: string | null;
  enabled: boolean;
  chunk_count: number;
  token_count: number;
  is_stale: boolean;
  last_verified_at: string | null;
  valid_from?: string | null;
  /** The first moment no longer covered. */
  valid_until?: string | null;
  /** False outside the validity period: kept, but not used in answers. */
  in_effect?: boolean;
  created_at: string;
  tags: string[];
}

export interface DocumentUpdateBody {
  title?: string;
  enabled?: boolean;
  valid_from?: string | null;
  valid_until?: string | null;
}

export interface DocumentChunk {
  id: string;
  ordinal: number;
  content: string;
  trust_score: number;
  page?: number | null;
  page_end?: number | null;
}

export interface DocumentDetail extends DocumentSummary {
  chunks: DocumentChunk[];
}

export interface Tag {
  id: string;
  project_id: string;
  name: string;
  created_at: string;
}

export interface Citation {
  chunk_id: string;
  document_id: string;
  title: string;
  url: string | null;
  snippet: string;
  page?: number | null;
  page_end?: number | null;
}

/** A cited sentence with figures that its sources do not contain. */
export interface CitationCheck {
  sentence: string;
  citations: number[];
  figures: string[];
}

export interface MessageCitations {
  /** Item n (1-based) is what [n] in the message refers to. */
  items: Citation[];
  checks?: CitationCheck[];
}

export interface ConversationMessage {
  id: string;
  role: string;
  content: string;
  citations: MessageCitations | Record<string, never>;
  confidence_score: number | null;
  feedback: FeedbackValue | null;
  feedback_reason?: FeedbackReason | null;
  /** The visitor stopped this answer or left while it was written. */
  stopped?: boolean;
  prompt_tokens: number;
  completion_tokens: number;
  /** "provider/model" that wrote the answer; absent for refusals and older messages. */
  chat_model?: string | null;
  refused?: boolean;
  /** Sum of the pipeline's stage timings for this answer. */
  duration_ms?: number | null;
  thinking_ms?: number | null;
  created_at: string;
}

export interface ConversationSummary {
  id: string;
  project_id: string;
  channel: string;
  visitor_id: string | null;
  is_sandbox: boolean;
  title: string | null;
  locale: string;
  started_at: string;
  last_message_at: string;
  message_count: number;
}

export interface ConversationDetail extends ConversationSummary {
  messages: ConversationMessage[];
}

export interface ConversationPage {
  items: ConversationSummary[];
  total: number;
  limit: number;
  offset: number;
}

export interface ConversationQuery {
  project_id: string;
  channel?: string;
  is_sandbox?: boolean;
  completed_only?: boolean;
  start?: string;
  end?: string;
  q?: string;
  limit?: number;
  offset?: number;
}

export interface VectorHit {
  chunk_id: string;
  document_id: string;
  score: number;
  rank: number;
}

export interface FusedHit {
  chunk_id: string;
  document_id: string;
  rrf_score: number;
  score: number;
  vector_rank: number | null;
  lexical_rank: number | null;
  trust_score: number;
  is_stale: boolean;
}

export interface RerankedHit {
  chunk_id: string;
  document_id: string;
  rerank_score: number;
}

export interface RetrievalRound {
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
}

export interface RetrievalTrace {
  original_query: string;
  rewritten_query: string | null;
  /** Absent in traces stored before routing existed; null when routing is off. */
  route?: "direct" | "retrieve" | null;
  route_method?: "rule" | "model" | "default" | null;
  vector_hits: VectorHit[];
  lexical_hits: VectorHit[];
  fused_hits: FusedHit[];
  reranked_hits: RerankedHit[];
  confidence_score: number | null;
  confidence_threshold: number | null;
  answered: boolean;
  refusal_reason: string | null;
  model_failure?: string | null;
  evidence_check?: "reranker" | "model" | "fused" | "document" | null;
  /** Passages left out because a better-ranked one says the same. */
  repeats_skipped?: number;
  timings_ms: Record<string, number>;
  /** "provider/model" used for this answer; absent in traces stored before it was recorded. */
  models?: { chat: string | null; embedding: string | null };
  /** One entry per retrieval round when adaptive retrieval is on; absent in older traces. */
  rounds?: RetrievalRound[];
}

export interface TracePayload {
  message_id: string;
  conversation_id: string;
  confidence_score: number | null;
  created_at: string;
  trace: RetrievalTrace;
  /** The retrieved chunks that still exist, by id. */
  chunks?: Record<string, TraceChunk>;
}

export interface TraceChunk {
  document_title: string;
  excerpt: string;
}

export interface KnowledgeGap {
  id: string;
  project_id: string;
  question_text: string;
  occurrence_count: number;
  draft_answer: string | null;
  status: GapStatus;
  checked_at: string | null;
  /** Since when the knowledge base answers it. */
  answerable_at: string | null;
  created_at: string;
  updated_at: string;
}

export type ContactStatus = "open" | "handled";

export interface ContactRequest {
  id: string;
  project_id: string;
  conversation_id: string;
  message_id: string;
  channel: string;
  question_text: string;
  contact: string;
  note: string | null;
  status: ContactStatus;
  created_at: string;
  updated_at: string;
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
  created_at: string;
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
  created_at: string;
  updated_at: string;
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

export interface GapDraft {
  id: string;
  draft_answer: string;
  status: string;
}

export interface GapApproved {
  id: string;
  status: string;
  document_id: string;
}

export interface DailyPoint {
  date: string;
  value: number;
}

export interface TopQuestion {
  question: string;
  count: number;
}

export interface Analytics {
  project_id: string;
  range_days: number;
  conversations: number;
  messages: number;
  questions: number;
  answers: number;
  refusals: number;
  refusal_rate: number;
  thumbs_up: number;
  thumbs_down: number;
  feedback_reasons?: Partial<Record<FeedbackReason, number>>;
  satisfaction_rate: number | null;
  average_confidence: number | null;
  prompt_tokens: number;
  completion_tokens: number;
  stale_documents: number;
  conversations_by_day: DailyPoint[];
  messages_by_day: DailyPoint[];
  top_questions: TopQuestion[];
  answers_by_day: DailyPoint[];
  refusals_by_day: DailyPoint[];
  confidence_threshold: number;
  confidence_histogram: number[];
  channels: { label: string; count: number }[];
  previous: {
    conversations: number;
    messages: number;
    answers: number;
    refusal_rate: number;
    satisfaction_rate: number | null;
    average_confidence: number | null;
  } | null;
}

export interface Webhook {
  id: string;
  project_id: string;
  url: string;
  subscribed_events: string[];
  active: boolean;
  created_at: string;
}

export interface WebhookCreated extends Webhook {
  secret: string;
}

export interface WebhookCreateBody {
  url: string;
  subscribed_events: string[];
}

export interface WebhookUpdateBody {
  url?: string;
  subscribed_events?: string[];
  active?: boolean;
}

export interface WebhookDelivery {
  id: string;
  endpoint_id: string;
  event: string;
  status_code: number | null;
  attempts: number;
  error: string | null;
  created_at: string;
}

export interface UploadResult {
  document_id: string;
  status: string;
}
