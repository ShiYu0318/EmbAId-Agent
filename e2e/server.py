"""The real API on a throwaway database, with scripted models (#274).

Only the model providers are replaced, because they need keys and answer differently each time.
Routing, authentication, ingestion, SQLite, FAISS, full-text search, the evidence check, citation
numbering and streaming all run as they do in production.
"""

import asyncio
import hashlib
import os
import re
import tempfile
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

DATA = Path(tempfile.mkdtemp(prefix="embaid-e2e-"))
PORT = int(os.environ.get("E2E_API_PORT", "8100"))
os.environ.update(
    ENVIRONMENT="development",
    DATABASE_URL=f"sqlite+aiosqlite:///{DATA}/e2e.sqlite",
    FAISS_INDEX_DIR=str(DATA / "indices"),
    SEARCH_BACKEND="sqlite_faiss",
    QUEUE_ENABLED="false",
    JWT_SECRET="e2e-only-" + "0" * 40,
    API_PUBLIC_URL=f"http://localhost:{PORT}",
    DASHBOARD_URL=os.environ["E2E_DASHBOARD_URL"],
    CORS_ORIGINS=os.environ["E2E_DASHBOARD_URL"],
    DEFAULT_CHAT_PROVIDER="ollama",
    DEFAULT_CHAT_MODEL="scripted",
    DEFAULT_EMBEDDING_PROVIDER="ollama",
    DEFAULT_EMBEDDING_MODEL="scripted",
    # The setup most installations start with: no reranker, so the chat model judges evidence.
    RERANK_ENABLED="false",
    EVIDENCE_CHECK_ENABLED="true",
)
os.chdir(DATA)  # no .env of a developer, and uploads land in the throwaway folder

import uvicorn  # noqa: E402
from langchain_core.embeddings import Embeddings  # noqa: E402
from langchain_core.messages import AIMessageChunk  # noqa: E402

STOPWORDS = set("a an and are do for how i in is it long of on the to what when with you".split())


def words(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", text.lower())) - STOPWORDS


class HashedWords(Embeddings):
    """Texts that share words are near each other; nothing is learned or downloaded."""

    def embed_query(self, text: str) -> list[float]:
        vector = [1e-6] * 256
        for word in words(text):
            vector[int(hashlib.sha256(word.encode()).hexdigest(), 16) % 256] += 1.0
        norm = sum(value * value for value in vector) ** 0.5
        return [value / norm for value in vector]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self.embed_query(text) for text in texts]


class ScriptedModel:
    """Judges and answers by shared words, following the same prompts a real model gets."""

    def _reply(self, messages: Any) -> str:
        text = messages if isinstance(messages, str) else str(messages[-1].content)
        follow_up = re.search(r"<latest_question>\n(.*?)\n</latest_question>", text, re.DOTALL)
        if follow_up:  # the questions of the journey already stand alone
            return follow_up[1]
        question = re.search(r"<(?:user_)?question>\n(.*?)\n</", text, re.DOTALL)
        if question is None:
            return ""
        asked = words(question[1])
        if "Reply YES or NO" in text:
            passages = " ".join(re.findall(r"<passage>\n(.*?)\n</passage>", text, re.DOTALL))
            return "YES" if len(asked & words(passages)) * 2 > len(asked) else "NO"
        sources = re.findall(r'<source id="(S\d+)"[^>]*>\n(.*?)\n</source>', text, re.DOTALL)
        if not sources:
            return ""
        name, passage = max(sources, key=lambda source: len(asked & words(source[1])))
        sentence = max(re.split(r"(?<=\.)\s+", passage), key=lambda s: len(asked & words(s)))
        return f"{sentence.strip().rstrip('.')} [{name}]."

    async def ainvoke(self, messages: Any, **kwargs: Any) -> AIMessageChunk:
        return AIMessageChunk(content=self._reply(messages))

    async def astream(self, messages: Any, **kwargs: Any) -> AsyncIterator[AIMessageChunk]:
        slow = "slowly" in str(messages[-1].content).lower()
        for index, token in enumerate(re.findall(r"\s*\S+", self._reply(messages))):
            if slow and index == 4:
                await asyncio.sleep(60)  # long enough for the visitor to stop it
            yield AIMessageChunk(content=token)


def main() -> None:
    from src.api.routers import chat, knowledge_gaps
    from src.ingestion import runtime
    from src.main import create_app

    model, embeddings = ScriptedModel(), HashedWords()
    runtime.set_overrides(chat_model=model, embeddings=embeddings)
    for module in (chat, knowledge_gaps):
        module.build_chat_model = lambda *args, **kwargs: model
        module.build_embeddings = lambda *args, **kwargs: embeddings
    uvicorn.run(create_app(), host="127.0.0.1", port=PORT, log_level="warning")


if __name__ == "__main__":
    main()
