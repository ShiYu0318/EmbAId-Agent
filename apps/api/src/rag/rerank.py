import asyncio
import logging
import math
import os
import sys
import time
from typing import Any

import httpx

from ..config import get_settings
from .text import with_title
from .timing import elapsed_ms
from .types import RetrievalTrace, RetrievedChunk

logger = logging.getLogger(__name__)

_ENCODER_CACHE: dict[str, Any] = {}
RERANK_MAX_TOKENS = 512


def _device_type(encoder: Any) -> str | None:
    return getattr(getattr(encoder, "device", None), "type", None)


def _use_half_precision_on_gpu(encoder: Any) -> None:
    """Run the cross-encoder in float16 on a GPU (CUDA or Apple MPS).

    Half precision roughly triples throughput and halves memory, which matters on a Mac where
    the reranker shares unified memory with the local chat model; scores move by under 0.001.
    CPUs stay in float32, where float16 is slower.

    Convert here, on the GPU. Asking for float16 while loading converts on the CPU with torch's
    OpenMP threads, and on macOS those crash or hang the process when faiss is working in its own
    OpenMP runtime at the same time.
    """
    if _device_type(encoder) in {"cuda", "mps"}:
        encoder.model.half()
        _release_working_memory(encoder)


def _release_working_memory(encoder: Any) -> None:
    """Give a Mac's memory that PyTorch only keeps for later back to the other programs.

    That is the float32 weights after loading and about 1 GB after a batch. The chat model needs
    it first, and when memory runs out macOS swaps the reranker to disk, which made the next
    question wait many seconds. Allocating it again takes under 0.1 s.
    """
    if _device_type(encoder) == "mps":
        import torch

        torch.mps.empty_cache()


def _predict(encoder: Any, pairs: list[tuple[str, str]]) -> Any:
    scores = encoder.predict(pairs)
    _release_working_memory(encoder)
    return scores


def _import_cross_encoder() -> Any:
    if sys.platform == "darwin":
        # faiss and torch each ship their own libomp on macOS. Once faiss has run a search,
        # loading torch aborts the whole process with "OMP: Error #15" unless duplicates are
        # allowed. Respect an explicit value from the environment.
        os.environ.setdefault("KMP_DUPLICATE_LIB_OK", "TRUE")
    from sentence_transformers import CrossEncoder

    return CrossEncoder


def _load_encoder(model_name: str) -> Any:
    """Return a cross-encoder, or None when the optional extra is unavailable.

    A failed load is cached so the warning is emitted only once per model.
    """
    if model_name in _ENCODER_CACHE:
        return _ENCODER_CACHE[model_name]
    try:
        # Chunks are at most CHUNK_SIZE (800) characters, so 512 tokens holds a question and a
        # passage; the model's own limit (8192 for bge-reranker-v2-m3) only pads batches.
        encoder = _import_cross_encoder()(model_name, max_length=RERANK_MAX_TOKENS)
        _use_half_precision_on_gpu(encoder)
    except Exception as exc:
        logger.info(
            "reranker unavailable for model %s (%s); keeping fused order. "
            "Install the 'rerank' extra to enable it.",
            model_name,
            exc,
        )
        _ENCODER_CACHE[model_name] = None
        return None
    _ENCODER_CACHE[model_name] = encoder
    return encoder


async def warm_up() -> None:
    """Load the local cross-encoder at startup so the first visitor does not wait for it.

    Loading takes seconds (more the first time a GPU compiles its kernels), so without this the
    first question after a restart pays for it inside its rerank stage.
    """
    settings = get_settings()
    if not settings.rerank_enabled or settings.rerank_provider in HOSTED_RERANKERS:
        return
    encoder = await asyncio.to_thread(_load_encoder, settings.rerank_model)
    if encoder is None:
        return
    try:
        await asyncio.to_thread(_predict, encoder, [("warm up", "warm up")])
    except Exception as exc:
        logger.info("reranker warm-up failed (%s); it will load on first use", exc)


def _sigmoid(value: float) -> float:
    if value >= 0:
        return 1.0 / (1.0 + math.exp(-value))
    exponential = math.exp(value)
    return exponential / (1.0 + exponential)


def _as_probabilities(raw_scores: list[float]) -> list[float]:
    """Relevance between 0 and 1, whichever scale the encoder answered in.

    Single-label cross-encoders already return probabilities. Applying a sigmoid to
    those again squeezes every score into 0.5-0.73, above any confidence threshold, so
    the pipeline would never abstain. Only raw logits, recognisable by a value outside
    0-1, are converted.
    """
    if all(0.0 <= score <= 1.0 for score in raw_scores):
        return raw_scores
    return [_sigmoid(score) for score in raw_scores]


HOSTED_RERANKERS: dict[str, tuple[str, str, str]] = {
    # provider: (endpoint, key setting, default model)
    "voyage": ("https://api.voyageai.com/v1/rerank", "voyage_api_key", "rerank-2.5-lite"),
    "cohere": ("https://api.cohere.com/v2/rerank", "cohere_api_key", "rerank-v3.5"),
    "jina": ("https://api.jina.ai/v1/rerank", "jina_api_key", "jina-reranker-v2-base-multilingual"),
}


async def _hosted_scores(provider: str, query: str, documents: list[str]) -> list[float] | None:
    """Relevance per document from a hosted reranker, or None to keep the fused order."""
    settings = get_settings()
    endpoint, key_setting, default_model = HOSTED_RERANKERS[provider]
    key = getattr(settings, key_setting)
    if not key:
        logger.warning(
            "RERANK_PROVIDER=%s but %s is not set; keeping fused order", provider, key_setting
        )
        return None
    payload = {
        "model": settings.rerank_api_model or default_model,
        "query": query,
        "documents": documents,
        "top_k" if provider == "voyage" else "top_n": len(documents),
    }
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            response = await client.post(
                endpoint, json=payload, headers={"Authorization": f"Bearer {key}"}
            )
            response.raise_for_status()
            results = response.json()["data" if provider == "voyage" else "results"]
        # Partial responses would silently assign zero to passages and can cause a
        # false abstention. Accept one finite score per original candidate or none.
        if not isinstance(results, list) or len(results) != len(documents):
            raise ValueError("incomplete ranking")
        scores: dict[int, float] = {}
        for item in results:
            index = item["index"]
            score = item["relevance_score"]
            if type(index) is not int or not 0 <= index < len(documents) or index in scores:
                raise ValueError("invalid document index")
            if type(score) not in (int, float) or not 0 <= score <= 1:
                raise ValueError("invalid relevance score")
            scores[index] = score
        return [scores[i] for i in range(len(documents))]
    except (httpx.HTTPError, KeyError, ValueError, TypeError) as exc:
        logger.warning(
            "%s reranking failed (%s); keeping fused order", provider, type(exc).__name__
        )
        return None


def _passage(chunk: RetrievedChunk) -> str:
    return with_title(chunk.document_title, chunk.content)


async def rerank(
    query: str,
    chunks: list[RetrievedChunk],
    trace: RetrievalTrace,
    *,
    model_name: str,
    enabled: bool = True,
) -> list[RetrievedChunk]:
    if not enabled or not chunks:
        return chunks

    started = time.perf_counter()
    provider = get_settings().rerank_provider
    if provider in HOSTED_RERANKERS:
        scores = await _hosted_scores(provider, query, [_passage(chunk) for chunk in chunks])
        if scores is None:
            return chunks
    else:
        encoder = await asyncio.to_thread(_load_encoder, model_name)
        if encoder is None:
            return chunks
        pairs = [(query, _passage(chunk)) for chunk in chunks]
        try:
            raw_scores = await asyncio.to_thread(_predict, encoder, pairs)
        except Exception as exc:
            logger.warning("reranking failed (%s); keeping fused order", exc)
            return chunks
        scores = _as_probabilities([float(raw) for raw in raw_scores])

    for chunk, score in zip(chunks, scores, strict=False):
        chunk.rerank_score = score
        chunk.score = score

    ranked = sorted(chunks, key=lambda chunk: chunk.score, reverse=True)
    trace.timings_ms["rerank"] = elapsed_ms(started)
    trace.reranked_hits = [
        {
            "chunk_id": chunk.chunk_id,
            "document_id": chunk.document_id,
            "rerank_score": chunk.rerank_score,
        }
        for chunk in ranked
    ]
    return ranked


def drop_weak_passages(chunks: list[RetrievedChunk], min_score: float) -> list[RetrievedChunk]:
    """Keep the passages the reranker scored at least ``min_score``.

    The first (best) passage is always kept, so the confidence gate still sees it and decides
    whether to answer. Passages without a rerank score (reranking disabled or unavailable) are
    left alone, because fused scores are ranks rather than relevance.
    """
    if min_score <= 0 or not chunks:
        return chunks
    head, rest = chunks[0], chunks[1:]
    return [head] + [
        chunk for chunk in rest if chunk.rerank_score is None or chunk.rerank_score >= min_score
    ]
