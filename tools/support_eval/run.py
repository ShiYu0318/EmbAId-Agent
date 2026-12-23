"""Do cited statements hold up against the campus page they cite?

Every statement in statements.json is checked against the page it is about. A few carry a
wrong figure on purpose. Pass embedding models to repeat the comparison that was rejected.
"""

import argparse
import asyncio
import json
from pathlib import Path

from src.ingestion.chunking import chunk_text
from src.providers.registry import build_embeddings
from src.rag.figures import unsupported_figures
from src.rag.text import with_title

NCU = Path(__file__).parents[1] / "ncu_eval"


def separation(high: list[float], low: list[float]) -> float:
    return sum((a > b) + 0.5 * (a == b) for a in high for b in low) / (len(high) * len(low))


def flatten(text: str) -> str:
    return "".join(text.split())


async def main(args: argparse.Namespace) -> None:
    evidence = {
        k: v["evidence"] for k, v in json.loads((NCU / "questions.json").read_text()).items()
    }
    statements = json.loads(Path(__file__).with_name("statements.json").read_text())
    chunks: list[tuple[str, str]] = []
    for line in (args.data / "corpus.jsonl").read_text().splitlines():
        row = json.loads(line)
        chunks += [(row["_id"], with_title(row["title"], c)) for c in chunk_text(row["text"])]

    cases: list[tuple[str, str, str, int]] = []  # topic, kind, statement, cited chunk
    for topic, texts in statements.items():
        cited = max(
            (i for i, (doc, _) in enumerate(chunks) if doc == topic),
            key=lambda i: sum(flatten(e) in flatten(chunks[i][1]) for e in evidence[topic]),
        )
        for key, text in texts.items():
            cases.append((topic, "wrong" if key.startswith("wrong") else "right", text, cited))

    flagged = {"right": 0, "wrong": 0}
    for topic, kind, text, cited in cases:
        found = unsupported_figures(f"{text}[1]", {1: chunks[cited][1]})
        flagged[kind] += bool(found)
        if bool(found) != (kind == "wrong"):
            print(json.dumps([topic, kind, text, found], ensure_ascii=False))
    totals = {kind: sum(case[1] == kind for case in cases) for kind in flagged}
    print(json.dumps({"figures": {k: f"{flagged[k]}/{totals[k]} flagged" for k in flagged}}))

    for model in args.embedding_models:
        embeddings = build_embeddings(args.embedding_provider, model)
        pages = await embeddings.aembed_documents([text for _, text in chunks])
        vectors = await embeddings.aembed_documents([case[2] for case in cases])
        scores: dict[str, list[float]] = {"right": [], "wrong": [], "other page": []}
        for (topic, kind, _, cited), vector in zip(cases, vectors, strict=True):
            similar = [sum(a * b for a, b in zip(vector, page, strict=True)) for page in pages]
            scores[kind].append(similar[cited])
            if kind == "right":
                others = [s for s, (doc, _) in zip(similar, chunks, strict=True) if doc != topic]
                scores["other page"].append(max(others))
        result = {
            k: round(separation(scores["right"], scores[k]), 3) for k in ("wrong", "other page")
        }
        print(json.dumps({model: {"separates the right statement from": result}}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("data", type=Path, help="directory written by tools/ncu_eval/build.py")
    parser.add_argument("embedding_models", nargs="*")
    parser.add_argument("--embedding-provider", default="ollama")
    asyncio.run(main(parser.parse_args()))
