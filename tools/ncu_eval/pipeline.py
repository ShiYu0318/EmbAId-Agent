"""Run actual retrieval, confidence gating and streamed generation against isolated SQLite."""

import argparse
import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from langchain_ollama import ChatOllama, OllamaEmbeddings
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from src.config import get_settings
from src.db.models import Base, Document, DocumentChunk, Organization, Project, User
from src.ingestion.chunking import chunk_text
from src.providers.embedding_tasks import with_task_prefixes
from src.rag.pipeline import RagRuntime, prepare, stream_answer
from src.rag.text import with_title
from src.search.base import IndexedChunk
from src.search.sqlite_faiss import SqliteFaissBackend

HOST = "http://127.0.0.1:11434"


async def evaluate(args, session, backend):
    settings = get_settings()
    settings.rerank_provider = "local"
    settings.rerank_enabled = args.rerank
    settings.rerank_model = "BAAI/bge-reranker-v2-m3"
    settings.context_compression_enabled = args.compress
    settings.adaptive_retrieval_enabled = args.retry
    settings.query_routing_enabled = False
    project = Project(
        id="ncu",
        org_id="demo",
        name="NCU",
        chat_provider="ollama",
        chat_model=args.model,
        embedding_provider="ollama",
        embedding_model="nomic-embed-text",
        retrieval_top_k=args.top_k,
        confidence_threshold=args.threshold,
        rerank_min_score=args.min_score,
    )
    session.add_all(
        [
            User(id="demo", email="demo@example.invalid"),
            Organization(id="demo", name="Replay", owner_user_id="demo"),
            project,
        ]
    )
    await session.flush()
    model = ChatOllama(
        model=args.model,
        base_url=HOST,
        temperature=0,
        seed=42,
        num_ctx=8192,
        num_predict=200,
        reasoning=False,
    )
    embed = with_task_prefixes(
        OllamaEmbeddings(model=project.embedding_model, base_url=HOST), project.embedding_model
    )
    runtime = RagRuntime(search=backend, embeddings=embed, chat_model=model)
    chunks = []
    for line in (args.data / "corpus.jsonl").read_text().splitlines():
        row = json.loads(line)
        did = row["_id"]
        session.add(
            Document(
                id=did,
                project_id=project.id,
                title=row["title"],
                url=row["metadata"]["url"],
                status="ready",
            )
        )
        for i, content in enumerate(chunk_text(row["text"], strategy=args.strategy)):
            cid = f"{did}-{i}"
            session.add(
                DocumentChunk(
                    id=cid, project_id=project.id, document_id=did, ordinal=i, content=content
                )
            )
            chunks.append(IndexedChunk(cid, project.id, did, with_title(row["title"], content), []))
    await session.flush()
    for offset in range(0, len(chunks), 16):
        batch = chunks[offset : offset + 16]
        for chunk, vector in zip(
            batch, await embed.aembed_documents([c.text for c in batch]), strict=True
        ):
            chunk.embedding = vector
    await backend.upsert(chunks)
    questions = [
        json.loads(line) for line in (args.data / "queries.jsonl").read_text().splitlines()
    ]
    if args.negatives:
        for label, pair in json.loads(
            Path(__file__).with_name("negatives.json").read_text()
        ).items():
            for lang, question in zip(("zh", "en"), pair, strict=True):
                questions.append(
                    {
                        "_id": f"negative-{label}-{lang}",
                        "text": question,
                        "metadata": {"language": lang},
                    }
                )
    for row in questions:
        qid = row["_id"]
        if args.language and row["metadata"]["language"] != args.language:
            continue
        start = perf_counter()
        answer = await prepare(session, project, runtime, row["text"])
        if args.rerank and not answer.trace.reranked_hits:
            raise RuntimeError("Cross-encoder unavailable; refusing to score fallback")
        sources = [chunk.document_id for chunk in answer.chunks]
        generated = (
            ""
            if args.search_only
            else "".join([part async for part in stream_answer(runtime, answer)])
        )
        result = {
            "id": qid,
            "question": row["text"],
            "answer": generated,
            "sources": sources,
            "expected": None if qid.startswith("negative-") else qid.rsplit("-", 1)[0],
            "accepted": answer.trace.answered,
            "urls": [c.url for c in answer.citations],
            "score": answer.confidence,
            "tokens": answer.prompt_tokens,
            "ms": round((perf_counter() - start) * 1000),
            "timings": answer.trace.timings_ms,
        }
        print(json.dumps(result, ensure_ascii=False), flush=True)


async def main(args):
    engine = create_async_engine("sqlite+aiosqlite://")
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        with TemporaryDirectory() as temp:
            backend = SqliteFaissBackend(temp)
            try:
                async with AsyncSession(engine, expire_on_commit=False) as session:
                    await evaluate(args, session, backend)
            finally:
                await backend.aclose()
    finally:
        await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("data", type=Path)
    parser.add_argument("--language", choices=["zh", "en"])
    parser.add_argument("--model", default="llama3.2:3b")
    parser.add_argument("--threshold", type=float, default=0.35)
    parser.add_argument("--negatives", action="store_true")
    parser.add_argument("--top-k", type=int, default=6)
    parser.add_argument("--min-score", type=float, default=0.0)
    parser.add_argument("--strategy", choices=["auto", "adaptive", "recursive"], default="recursive")
    for name in ("rerank", "compress", "retry", "search-only"):
        parser.add_argument("--" + name, action="store_true")
    asyncio.run(main(parser.parse_args()))
