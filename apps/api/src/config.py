from functools import lru_cache
from typing import Any, Literal

from pydantic import Field, ValidationInfo, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def strip_control_chars(value: str) -> str:
    """Strip non-printable ASCII control chars (e.g. \\x16 SYN) but keep standard whitespace."""
    return "".join(
        ch for ch in value if ch in ("\t", "\n", "\r") or (ord(ch) >= 32 and ord(ch) != 127)
    ).strip()


DEFAULT_LOCAL_CHAT_MODEL = "qwen3.5:4b"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    environment: Literal["development", "staging", "production"] = "development"
    api_public_url: str = "http://localhost:8000"
    dashboard_url: str = "http://localhost:3000"
    cors_origins: str = "http://localhost:3000"

    database_url: str = "sqlite+aiosqlite:///./data/embaid.sqlite"
    search_backend: Literal["sqlite_faiss", "sqlite_vec", "postgres", "qdrant"] = "sqlite_faiss"
    faiss_index_dir: str = "./data/indices"
    # SEARCH_BACKEND=qdrant (uv sync --extra qdrant); ":memory:" runs it in-process
    qdrant_url: str = "http://localhost:6333"
    qdrant_api_key: str | None = None
    qdrant_collection_prefix: str = "embaid"

    redis_url: str = "redis://localhost:6379"
    queue_enabled: bool = True

    jwt_secret: str = "change-me-in-production"
    jwt_access_ttl_minutes: int = 30
    jwt_refresh_ttl_days: int = 30

    storage_endpoint_url: str | None = None
    storage_bucket: str = "embaid"
    storage_access_key: str | None = None
    storage_secret_key: str | None = None
    storage_region: str = "us-east-1"

    anthropic_api_key: str | None = None
    openai_api_key: str | None = None
    ollama_base_url: str = "http://localhost:11434"
    # Context window requested from Ollama. Its server default (2048 tokens on many installs)
    # silently drops the start of a longer prompt, which holds the answering rules and the
    # best-ranked passage; a grounded prompt with six passages needs about 3000-5000.
    ollama_num_ctx: int = Field(default=8192, ge=2048, le=131072)
    ollama_reasoning: bool | None = None
    ollama_temperature: float | None = Field(default=None, ge=0.0, le=2.0)
    # OpenAI-compatible services (see providers/registry.py)
    openrouter_api_key: str | None = None
    groq_api_key: str | None = None
    gemini_api_key: str | None = None
    mistral_api_key: str | None = None
    deepseek_api_key: str | None = None
    openai_compatible_base_url: str | None = None
    openai_compatible_api_key: str | None = None
    # Enterprise clouds. Bedrock and Vertex use their standard credential chains
    # (AWS profiles or roles; gcloud application-default credentials or a service account).
    azure_openai_endpoint: str | None = None
    azure_openai_api_key: str | None = None
    azure_openai_api_version: str = "2024-10-21"
    aws_region: str | None = None
    google_cloud_project: str | None = None
    google_cloud_location: str = "us-central1"

    default_chat_provider: Literal[
        "anthropic",
        "openai",
        "ollama",
        "openrouter",
        "groq",
        "gemini",
        "deepseek",
        "mistral",
        "azure_openai",
        "bedrock",
        "vertex",
        "openai_compatible",
    ] = "anthropic"
    default_chat_model: str = "claude-sonnet-5-5"
    default_embedding_provider: Literal[
        "openai", "ollama", "gemini", "openai_compatible", "azure_openai", "bedrock", "vertex"
    ] = "openai"
    default_embedding_model: str = "text-embedding-3-small"
    embedding_dimensions: int = 1536

    rerank_enabled: bool = True
    # Drop reranked passages scoring below this before prompting and citing; the best passage
    # is always kept so the confidence gate still decides. 0 keeps every passage.
    rerank_min_score: float = Field(default=0.0, ge=0.0, le=1.0)
    rerank_model: str = "BAAI/bge-reranker-v2-m3"
    # local: the cross-encoder above (needs the rerank extra); cohere / jina / voyage: hosted APIs
    rerank_provider: Literal["local", "cohere", "jina", "voyage"] = "local"
    rerank_api_model: str | None = None
    cohere_api_key: str | None = None
    voyage_api_key: str | None = None
    jina_api_key: str | None = None
    # Without a working reranker the fused scores are ranks, not relevance. Ask the chat model
    # whether the passages hold the answer (one short extra call) before answering.
    evidence_check_enabled: bool = True
    retrieval_candidates: int = 30
    retrieval_top_k: int = 6
    confidence_threshold: float = 0.35
    # Skip retrieval for greetings, thanks and other small talk. The model check asks the
    # chat model about short messages the phrase rules don't recognise.
    query_routing_enabled: bool = False
    query_routing_model_check: bool = True
    # When the first retrieval round is below the confidence threshold, let the chat model
    # write a different search query and retrieve again. Rounds include the first (max 3).
    adaptive_retrieval_enabled: bool = False
    max_retrieval_rounds: int = 2
    contextual_embedding_enabled: bool = True
    context_compression_enabled: bool = True
    # Number the passages an answer uses, [1] [2], in its text. Off: the text carries no numbers
    # and every passage the model was given is listed as a source.
    inline_citations_enabled: bool = True
    chunk_strategy: Literal["auto", "recursive", "adaptive"] = "auto"
    # OCR for PDF pages without a text layer: a vision-capable chat model transcribes them.
    # Empty provider and model reuse the project's chat model. Needs the 'ocr' extra. Provider
    # "local" recognises the pages on this machine instead (the 'ocr-local' extra).
    ocr_enabled: bool = False
    ocr_provider: str = ""
    ocr_model: str = ""
    ocr_max_pages: int = 50
    document_staleness_days: int = 180
    # Open knowledge gaps asked again after the content of a project changed, the most asked
    # first. Each costs what declining a visitor's question costs; 0 turns it off.
    gap_recheck_limit: int = Field(default=20, ge=0, le=200)

    rate_limit_publishable: int = 20
    rate_limit_secret: int = 200
    # Ceiling per client address across all API keys; 0 disables it. Run the API with
    # proxy headers enabled when it sits behind a reverse proxy, or every visitor
    # shares the proxy's address.
    rate_limit_per_ip: int = 600
    # "memory" counts inside each API process. "redis" counts in Redis (REDIS_URL) so
    # every replica shares one window; it falls back to memory while Redis is unreachable.
    rate_limit_backend: Literal["memory", "redis"] = "memory"

    # Guest mode: the browser extension asks about any website without an account.
    # Each install gets an anonymous device token; questions are capped per device and
    # per client address (0 disables a cap). Crawled pages live in memory per device and
    # site, and are dropped after the idle timeout. Without a guest model the project
    # defaults above are used.
    guest_enabled: bool = True
    guest_chat_provider: str | None = None
    guest_chat_model: str | None = None
    guest_questions_per_device_hour: int = 30
    guest_questions_per_ip_day: int = 200
    guest_index_idle_seconds: int = 3600

    # Crawler, sitemap and webhook requests refuse loopback, private and link-local
    # targets. Enable only when the knowledge base lives on a trusted intranet.
    allow_private_network_targets: bool = False
    crawl_max_response_bytes: int = 5_000_000
    crawl_structured_content: bool = False
    crawl_content_selectors: dict[str, str] = Field(default_factory=dict)

    @field_validator("crawl_structured_content")
    @classmethod
    def _validate_structured_content(cls, enabled: bool) -> bool:
        if enabled:
            try:
                import markdownify  # noqa: F401
                import scrapling  # noqa: F401
            except ImportError as exc:
                raise ValueError(
                    "CRAWL_STRUCTURED_CONTENT requires uv sync --extra scrapling"
                ) from exc
        return enabled

    @field_validator("crawl_content_selectors")
    @classmethod
    def _validate_selectors(cls, rules: dict[str, str]) -> dict[str, str]:
        if not rules:
            return {}
        try:
            from cssselect import SelectorError
            from scrapling import Selector
        except ImportError as exc:
            raise ValueError("CRAWL_CONTENT_SELECTORS requires uv sync --extra scrapling") from exc
        probe = Selector("<main>sample</main>")
        for host, css in rules.items():
            if not host.strip() or not css.strip() or "::" in css:
                raise ValueError("Expected a hostname and an element selector")
            try:
                probe.css(css)
            except (SelectorError, ValueError) as exc:
                raise ValueError(f"Invalid content selector for {host}") from exc
        return {host.strip().lower(): css for host, css in rules.items()}

    google_client_id: str | None = None
    google_client_secret: str | None = None
    oauth_redirect_base: str = "http://localhost:8000"

    # Interactive API docs (/docs, /redoc, /openapi.json). Unset: on outside production,
    # off in production.
    api_docs_enabled: bool | None = None

    sentry_dsn: str | None = None
    # Built widget served at /widget.js; found automatically in the monorepo and Docker image.
    widget_bundle_path: str | None = None

    @field_validator("*", mode="before")
    @classmethod
    def _clean_env_strings(cls, value: Any, info: ValidationInfo) -> Any:
        if not isinstance(value, str):
            return value
        cleaned = strip_control_chars(value)
        # `KEY=   # note` reads as the value "# note" in a .env file: treat it as unset.
        if cleaned.startswith("#") and info.field_name is not None:
            return cls.model_fields[info.field_name].default
        return cleaned

    @property
    def google_oauth_enabled(self) -> bool:
        return bool(self.google_client_id and self.google_client_secret)

    @property
    def google_redirect_uri(self) -> str:
        return f"{self.oauth_redirect_base.rstrip('/')}/auth/oauth/google/callback"

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    @property
    def is_production(self) -> bool:
        return self.environment == "production"

    @property
    def docs_enabled(self) -> bool:
        if self.api_docs_enabled is not None:
            return self.api_docs_enabled
        return not self.is_production


@lru_cache
def get_settings() -> Settings:
    return Settings()
