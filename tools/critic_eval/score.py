"""Summarize paired model verdicts against a frozen answer audit."""

import hashlib
import json
import sys
from collections import Counter
from pathlib import Path

import numpy as np


def fingerprint(path):
    rows = {
        row["id"]: [row["question"], row["answer"], row["sources"]]
        for row in map(json.loads, path.read_text(encoding="utf8").splitlines())
        if row["accepted"]
    }
    return hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest()


def summarize(raw, labels):
    if raw["corpus_sha256"] != labels["corpus_sha256"]:
        raise ValueError("The source corpus changed. Reaudit support.")
    summary = {}
    for name in ("llama", "qwen"):
        rows = raw[name]
        if rows.keys() != labels[name].keys():
            raise ValueError("Missing or additional verdicts")
        counts = {
            label: Counter() for label in ("good", "unsupported", "partial", "refusal")
        }
        for key, row in rows.items():
            label, _ = labels[name][key]
            counts[label][row["verdict"]] += 1
        summary[name] = {
            "by_label": counts,
            "good_lost": counts["good"].total() - counts["good"]["supported"],
            "unsupported_blocked": counts["unsupported"].total()
            - counts["unsupported"]["supported"],
            "p50_p95_ms": np.percentile(
                [v["ms"] for v in rows.values()], [50, 95]
            ).tolist(),
            "input_tokens": sum(v["input_tokens"] for v in rows.values()),
            "output_tokens": sum(v["output_tokens"] for v in rows.values()),
        }
    return summary


if __name__ == "__main__":
    root = Path(__file__).parent
    labels = json.loads((root / "labels.json").read_text(encoding="utf8"))
    raw = json.loads(Path(sys.argv[1]).read_text(encoding="utf8"))
    for name, path in zip(("llama", "qwen"), sys.argv[2:], strict=True):
        if fingerprint(Path(path)) != labels[name + "_sha256"]:
            raise ValueError(
                f"{name} answers changed. Review and update the labels before scoring."
            )
    print(json.dumps(summarize(raw, labels), indent=2))
