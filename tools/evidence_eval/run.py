"""Can a score or the chat model tell answerable questions from unanswerable ones?

Uses the campus corpus of tools/ncu_eval. Retrieval is the real hybrid pipeline without a
reranker; the evidence check is the one the API runs. No answer is generated.
"""

import argparse
import asyncio
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from src.config import get_settings
from src.ingestion.chunking import chunk_text
from src.providers.registry import build_chat_model, build_embeddings
from src.rag import evidence as evidence_module
from src.rag.evidence import passages_answer
from src.rag.retriever import fuse
from src.rag.text import has_cjk, lexical_query, with_title
from src.rag.types import RetrievedChunk
from src.search.base import IndexedChunk
from src.search.sqlite_faiss import SqliteFaissBackend

NCU = Path(__file__).parents[1] / "ncu_eval"
LANGS = ("zh", "en")
TOP_K = 6


def questions(language: str | None) -> list[tuple[str, str, list[str]]]:
    answerable = json.loads((NCU / "questions.json").read_text())
    missing = json.loads((NCU / "negatives.json").read_text())
    unrelated = json.loads(Path(__file__).with_name("unrelated.json").read_text())
    rows = [
        *(("answerable", q[lang], q["evidence"]) for q in answerable.values() for lang in LANGS),
        *(("missing", text, []) for pair in missing.values() for text in pair),
        *(("unrelated", text, []) for text in unrelated),
    ]
    return [row for row in rows if language in (None, "zh" if has_cjk(row[1]) else "en")]


def separation(high: list[float], low: list[float]) -> float:
    """Chance that an answerable question scores above the other kind (0.5 is a coin flip)."""
    return sum((a > b) + 0.5 * (a == b) for a in high for b in low) / (len(high) * len(low))


async def main(args: argparse.Namespace) -> None:
    # A slow machine should show up in the timing, not as missing verdicts.
    evidence_module.CHECK_TIMEOUT_SECONDS = 900
    if args.embedding_url:
        os.environ["OPENAI_COMPATIBLE_BASE_URL"] = args.embedding_url
        get_settings.cache_clear()
    embeddings = build_embeddings(args.embedding_provider, args.embedding_model)
    if args.chat_url:
        os.environ["OPENAI_COMPATIBLE_BASE_URL"] = args.chat_url
        get_settings.cache_clear()
    model = None
    if args.chat_model:
        model = build_chat_model(args.chat_provider, args.chat_model, streaming=False)

    chunks: dict[str, RetrievedChunk] = {}
    for line in (args.data / "corpus.jsonl").read_text().splitlines():
        row = json.loads(line)
        for index, content in enumerate(chunk_text(row["text"])):
            chunk_id = f"{row['_id']}-{index}"
            chunks[chunk_id] = RetrievedChunk(
                chunk_id, row["_id"], row["title"], None, content, 0.0
            )
    texts = [with_title(chunk.document_title, chunk.content) for chunk in chunks.values()]
    vectors: list[list[float]] = []
    for start in range(0, len(texts), 16):
        vectors += await embeddings.aembed_documents(texts[start : start + 16])

    cosine: dict[str, list[float]] = {}
    fused: dict[str, list[float]] = {}
    verdicts: dict[str, list[bool | None]] = {}
    seconds: list[float] = []
    # Answerable questions whose evidence is, or is not, in the passages: [passed, asked].
    found, lost = [0, 0], [0, 0]
    with TemporaryDirectory() as folder:
        backend = SqliteFaissBackend(folder)
        await backend.upsert(
            [
                IndexedChunk(chunk.chunk_id, "eval", chunk.document_id, text, vector)
                for chunk, text, vector in zip(chunks.values(), texts, vectors, strict=True)
            ]
        )
        for kind, question, evidence in questions(args.language):
            vector = await embeddings.aembed_query(question)
            dense = await backend.vector_search("eval", vector, 30)
            hits = fuse(dense, await backend.lexical_search("eval", lexical_query(question), 30))
            cosine.setdefault(kind, []).append(dense[0].score)
            fused.setdefault(kind, []).append(hits[0].rrf_score)
            if model is None:
                continue
            started = perf_counter()
            passages = [chunks[hit.chunk_id] for hit in hits[:TOP_K]]
            verdict = await passages_answer(model, question, passages)
            seconds.append(perf_counter() - started)
            verdicts.setdefault(kind, []).append(verdict)
            if evidence:
                text = "".join("".join(passage.content.split()) for passage in passages)
                counts = found if all("".join(e.split()) in text for e in evidence) else lost
                counts[0] += verdict is True
                counts[1] += 1
            print(json.dumps([kind, question, verdict], ensure_ascii=False), flush=True)
        await backend.aclose()

    threshold = get_settings().confidence_threshold
    summary = {
        kind: {
            "questions": len(scores),
            "passed_by_fused_score": sum(score >= threshold for score in scores),
            "top_cosine": [round(min(cosine[kind]), 3), round(max(cosine[kind]), 3)],
            **(
                {
                    "passed_by_model": sum(v is True for v in verdicts[kind]),
                    "no_verdict": sum(v is None for v in verdicts[kind]),
                }
                if verdicts
                else {}
            ),
        }
        for kind, scores in fused.items()
    }
    summary["cosine_separation"] = {
        kind: round(separation(cosine["answerable"], cosine[kind]), 3)
        for kind in ("missing", "unrelated")
    }
    if seconds:
        summary["answerable_evidence_retrieved"] = {"passed": found[0], "questions": found[1]}
        summary["answerable_evidence_not_retrieved"] = {"passed": lost[0], "questions": lost[1]}
        summary["median_check_seconds"] = round(sorted(seconds)[len(seconds) // 2], 2)
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("data", type=Path, help="directory written by tools/ncu_eval/build.py")
    parser.add_argument("--language", choices=LANGS)
    parser.add_argument("--embedding-provider", default="ollama")
    parser.add_argument("--embedding-model", default="nomic-embed-text")
    parser.add_argument("--embedding-url", help="address for the openai_compatible provider")
    parser.add_argument("--chat-provider", default="ollama")
    parser.add_argument("--chat-model", help="leave out to measure the scores only")
    parser.add_argument("--chat-url", help="address for the openai_compatible provider")
    asyncio.run(main(parser.parse_args()))
