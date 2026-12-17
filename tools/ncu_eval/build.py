"""Generate a BEIR-format NCU retrieval fixture from public, fixed URLs."""

import argparse
import asyncio
import hashlib
import json
from collections import defaultdict
from contextlib import aclosing
from pathlib import Path
from urllib.parse import urlsplit

from src.ingestion import web


async def collect(urls, cache):
    cache.mkdir(parents=True, exist_ok=True)
    pages = {}
    policies = {}
    async with aclosing(web.HttpPageFetcher(follow_redirects=False)) as client:
        for url in urls:
            origin = web.origin_of(url)
            host = urlsplit(url).hostname
            if not host or not host.endswith(".ncu.edu.tw") or not url.startswith("https://"):
                raise ValueError(url)
            key = hashlib.sha256(url.encode()).hexdigest()
            path = cache / key
            if not path.exists():
                if origin not in policies:
                    policies[origin] = await web.load_robots(origin, client)
                policy = policies[origin]
                if not policy.parser or not policy.allows(url):
                    raise RuntimeError(f"Unavailable or disallowed robots policy: {url}")
                await asyncio.sleep(max(1, policy.crawl_delay or 0))
                body = await client.fetch(url)
                if not body:
                    raise ValueError(url)
                path.write_text(body, encoding="utf-8")
            pages[url] = web.extract_readable(path.read_text(encoding="utf-8"), url)
    return pages


def write_jsonl(path, records):
    path.write_text(
        "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in records), encoding="utf-8"
    )


def export(output, sites, pages, gold, *, audit=False):
    docs, queries = [], []
    judgments = ["query-id\tcorpus-id\tscore\n"]
    for did, url in sites.items():
        page = pages[url]
        if not page.text.strip():
            raise ValueError(f"Empty page: {url}")
        docs.append(
            {
                "_id": did,
                "title": page.title,
                "text": page.text,
                "metadata": {"url": url, "sha256": hashlib.sha256(page.text.encode()).hexdigest()},
            }
        )
    contents = {doc["_id"]: "".join(doc["text"].split()) for doc in docs}
    evidence_drift = {}
    for did, row in gold.items():
        terms = ["".join(term.split()) for term in row["evidence"]]
        matches = {key for key, text in contents.items() if all(term in text for term in terms)}
        if not terms or not all(terms) or matches != {did}:
            if not audit:
                raise ValueError(f"Evidence changed: {did}. Review labels before evaluation.")
            evidence_drift[did] = sorted(matches)
        for lang in ("zh", "en"):
            qid = f"{did}-{lang}"
            queries.append({"_id": qid, "text": row[lang], "metadata": {"language": lang}})
            judgments.append(f"{qid}\t{did}\t1\n")
    (output / "qrels").mkdir(parents=True, exist_ok=True)
    write_jsonl(output / "corpus.jsonl", docs)
    write_jsonl(output / "queries.jsonl", queries)
    (output / "qrels/test.tsv").write_text("".join(judgments), encoding="utf-8")
    if audit:
        (output / "evidence-drift.json").write_text(json.dumps(evidence_drift, indent=2))
    print(f"{len(docs)} documents, {len(queries)} queries at {output}")


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--cache", type=Path)
    parser.add_argument("--audit", action="store_true", help="Keep all source labels and record missing or ambiguous evidence")
    parser.add_argument("--remove-repeated-menus", action="store_true")
    args = parser.parse_args()
    root = Path(__file__).resolve().parent
    sites = json.loads((root / "sites.json").read_text(encoding="utf-8"))
    gold = json.loads((root / "questions.json").read_text(encoding="utf-8"))
    pages = await collect(sites.values(), args.cache or args.output / ".html-cache")
    if args.remove_repeated_menus:
        groups = defaultdict(list)
        for page in pages.values():
            groups[web.origin_of(page.url)].append(page)
        pages = {
            page.url: page
            for group in groups.values()
            for page in web.drop_repeated_menus(group)
        }
    export(args.output, sites, pages, gold, audit=args.audit)


if __name__ == "__main__":
    asyncio.run(main())
