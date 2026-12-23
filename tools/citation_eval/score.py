"""Count wrong sources in replies saved by run.py, as written and after the source check.

    PYTHONPATH=. .venv/bin/python ../../tools/citation_eval/score.py REPLIES...
"""

import json
import sys
from collections import Counter
from pathlib import Path

from run import passages

from src.rag.markers import CitationMarkers
from src.rag.support import SourceCheck


def cited(reply: str, chunks: list, check: SourceCheck | None) -> list[str]:
    markers = CitationMarkers(len(chunks), check=check)
    for start in range(0, len(reply), 5):  # as it streams, in small pieces
        markers.feed(reply[start : start + 5])
    markers.finish()
    return [chunks[position].chunk_id for position in markers.cited]


for name in sys.argv[1:]:
    counts: Counter[str] = Counter()
    for line in Path(name).read_text().splitlines():
        item = json.loads(line)
        if not any(answer in item["reply"] for answer in item["answer"].split("|")):
            counts["wrong answer"] += 1
            continue
        chunks = passages(item["source"], item["rank"])
        check = SourceCheck([c.content for c in chunks])
        before, after = (cited(item["reply"], chunks, use) for use in (None, check))
        counts["right answer"] += 1
        for label, sources in (("as written", before), ("checked", after)):
            state = "no source" if not sources else "wrong source"
            counts[f"{label}: {'right' if sources == [item['source']] else state}"] += 1
        if before != after or after != [item["source"]]:
            print(f"  {item['question']} {item['source']}: {before} -> {after}")
    print(name, dict(counts))
