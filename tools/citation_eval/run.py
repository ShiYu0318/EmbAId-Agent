"""Ask questions with a known source and keep what the chat model wrote, source ids included.

    PYTHONPATH=. .venv/bin/python ../../tools/citation_eval/run.py OUTPUT PROVIDER/MODEL [RANK]

All six passages are given and the right one is at RANK, 1 by default, as after reranking.
"""

import asyncio
import json
import sys
from pathlib import Path

from src.db.models import Project
from src.providers.registry import build_chat_model
from src.rag.prompt import build_messages, resolve_reply_locale
from src.rag.text import message_text
from src.rag.types import RetrievedChunk

FIXTURE = json.loads(Path(__file__).with_name("fixture.json").read_text())


def passages(source: str, rank: int) -> list[RetrievedChunk]:
    keys = [key for key in FIXTURE["passages"] if key != source]
    keys.insert(rank - 1, source)
    return [
        RetrievedChunk(
            chunk_id=key,
            document_id=key.rstrip("0123456789"),
            document_title=FIXTURE["passages"][key]["title"],
            document_url=None,
            content=FIXTURE["passages"][key]["content"],
            score=1.0,
        )
        for key in keys
    ]


async def main(output: Path, model: str, rank: int) -> None:
    provider, name = model.split("/", 1)
    chat = build_chat_model(provider, name)
    project = Project(name="Club", default_locale="zh-TW", widget_config={})
    with output.open("w") as file:
        for item in FIXTURE["questions"]:
            question = item["question"]
            locale = resolve_reply_locale(project, question, None, None)
            prompt = build_messages(project, passages(item["source"], rank), question, (), locale)
            reply = message_text((await chat.ainvoke(prompt)).content)
            result = {**item, "rank": rank, "reply": reply}
            file.write(json.dumps(result, ensure_ascii=False) + "\n")
            file.flush()


if __name__ == "__main__":
    asyncio.run(main(Path(sys.argv[1]), sys.argv[2], int(sys.argv[3]) if sys.argv[3:] else 1))
