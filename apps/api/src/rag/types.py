from dataclasses import dataclass, field
from typing import Any


@dataclass(slots=True)
class RetrievedChunk:
    chunk_id: str
    document_id: str
    document_title: str
    document_url: str | None
    content: str
    score: float
    vector_score: float | None = None
    lexical_score: float | None = None
    rerank_score: float | None = None
    trust_score: float = 1.0
    is_stale: bool = False
    # Pages of a PDF (1-based) and characters of the extracted text; None for passages
    # indexed before locations were recorded.
    page: int | None = None
    page_end: int | None = None
    start: int | None = None
    end: int | None = None


def chunk_location(meta: dict[str, Any] | None) -> dict[str, int]:
    """The page and character range stored with a chunk, for RetrievedChunk's fields."""
    return {
        key: value
        for key in ("page", "page_end", "start", "end")
        if isinstance(value := (meta or {}).get(key), int)
    }


@dataclass(slots=True)
class Citation:
    chunk_id: str
    document_id: str
    title: str
    url: str | None
    snippet: str
    page: int | None = None
    page_end: int | None = None
    start: int | None = None
    end: int | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "chunk_id": self.chunk_id,
            "document_id": self.document_id,
            "title": self.title,
            "url": self.url,
            "snippet": self.snippet,
            "page": self.page,
            "page_end": self.page_end,
            "start": self.start,
            "end": self.end,
        }


@dataclass(slots=True)
class RetrievalTrace:
    original_query: str
    rewritten_query: str | None = None
    # None when routing is off; otherwise "direct" (no retrieval) or "retrieve"
    route: str | None = None
    route_method: str | None = None
    vector_hits: list[dict[str, Any]] = field(default_factory=list)
    lexical_hits: list[dict[str, Any]] = field(default_factory=list)
    fused_hits: list[dict[str, Any]] = field(default_factory=list)
    reranked_hits: list[dict[str, Any]] = field(default_factory=list)
    confidence_score: float | None = None
    confidence_threshold: float | None = None
    # What decided whether to answer: "reranker" (score against the threshold), "model" (the
    # chat model judged the passages), "fused" (ranks only, neither was available) or "document"
    # (a request to summarise one document, answered from it without retrieval).
    evidence_check: str | None = None
    # Passages left out because a better-ranked one says the same.
    repeats_skipped: int = 0
    answered: bool = True
    refusal_reason: str | None = None
    # Why the model wrote no answer, when the visitor was shown the passages instead.
    model_failure: str | None = None
    timings_ms: dict[str, float] = field(default_factory=dict)
    # "provider/model" the project used for this answer, so history stays readable after the
    # project switches models.
    chat_model: str | None = None
    embedding_model: str | None = None
    # One entry per retrieval round when adaptive retrieval is on; empty otherwise.
    rounds: list[dict[str, Any]] = field(default_factory=list)
    # Time from starting the answer stream to its first text: the model reading the prompt.
    # Kept outside timings_ms, which it is part of ("generate"), so durations add up.
    first_token_ms: float | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "original_query": self.original_query,
            "rewritten_query": self.rewritten_query,
            "route": self.route,
            "route_method": self.route_method,
            "vector_hits": self.vector_hits,
            "lexical_hits": self.lexical_hits,
            "fused_hits": self.fused_hits,
            "reranked_hits": self.reranked_hits,
            "confidence_score": self.confidence_score,
            "confidence_threshold": self.confidence_threshold,
            "evidence_check": self.evidence_check,
            "repeats_skipped": self.repeats_skipped,
            "answered": self.answered,
            "refusal_reason": self.refusal_reason,
            "model_failure": self.model_failure,
            "timings_ms": dict(self.timings_ms),
            "first_token_ms": self.first_token_ms,
            "models": {"chat": self.chat_model, "embedding": self.embedding_model},
            "rounds": [dict(item) for item in self.rounds],
        }


@dataclass(slots=True)
class ChatTurn:
    role: str
    content: str
    # For assistant turns: how the reply was produced ("direct" or "retrieve"), from its
    # stored trace. None for user turns and for replies stored before routing existed.
    route: str | None = None
