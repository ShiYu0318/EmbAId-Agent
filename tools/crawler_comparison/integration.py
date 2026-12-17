"""Measure the production extractor on the same sanitized NCU HTML with and without rules."""

import json
import sys
from pathlib import Path
from statistics import median
from time import perf_counter

from src.config import get_settings
from src.ingestion.web import extract_readable

HERE = Path(__file__).resolve().parent
RULES = {
    host: ".mpgdetail" for host in ("www.ncu.edu.tw", "admission.ncu.edu.tw", "www.cc.ncu.edu.tw")
}


def measure(folder):
    manifest = json.loads((folder / "manifest.json").read_text())
    sites = json.loads((HERE.parent / "ncu_eval/sites.json").read_text())
    docs = {
        key: (folder / entry["path"].lstrip("/")).read_text()
        for key, entry in manifest.items()
        if key in sites
    }
    for rules, structured in (
        ({}, False),
        (RULES, False),
        ({**RULES, "www.cc.ncu.edu.tw": ".breadcrumb .active, .mpgdetail"}, False),
        ({}, True),
    ):
        get_settings().crawl_content_selectors = rules
        get_settings().crawl_structured_content = structured
        times = []
        for _ in range(22):
            start = perf_counter()
            pages = {key: extract_readable(text, sites[key]) for key, text in docs.items()}
            times.append((perf_counter() - start) * 1000)
        misses = [
            (key, e)
            for key, page in pages.items()
            for e in manifest[key]["evidence"]
            if "".join(e.split()) not in "".join(page.text.split())
        ]
        print(
            json.dumps(
                {
                    "rules": rules,
                    "structured": structured,
                    "median_ms": median(times[1:]),
                    "misses": misses,
                    "characters": sum(len("".join(p.text.split())) for p in pages.values()),
                    "links": sum(len(p.links) for p in pages.values()),
                },
                ensure_ascii=False,
            )
        )


if __name__ == "__main__":
    measure(Path(sys.argv[1]))
