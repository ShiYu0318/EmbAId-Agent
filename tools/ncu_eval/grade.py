"""Score a complete pipeline.py JSONL run using fixed, source-derived fact patterns.

This is a coverage proxy, not a truth judge. A complete match can still contain
invented details, an incorrect relationship or an unrecognized negation. Conflict
rules catch selected incompatible statements and can also flag valid corrections.
Missing patterns can mean a paraphrase. Refusals are detected by the gate and
common textual cues. Source presence checks the returned URL only, not entailment.
Review individual answers before making factual claims. Abstentions count against coverage on
the 24 answerable prompts. Optional negative controls have no designated answer
in this corpus. A non-refusal on those prompts needs review, not an automatic
falsehood label. This small developer fixture cannot establish generalization.
"""

import argparse
import json
import re
import unicodedata
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).parent
QUESTIONS = json.loads((ROOT / "questions.json").read_text(encoding="utf8"))
RULES = json.loads((ROOT / "rubric.json").read_text(encoding="utf8"))
SITES = json.loads((ROOT / "sites.json").read_text(encoding="utf8"))
REFUSAL = re.compile(
    r"無法(?:提供|回答|確定|確認|查|找到)|不知道|未(?:提及|提供|列出|說明)|"
    r"(?:沒有|並無|找不到|查無).{0,12}(?:資料|資訊|提及|說明|相關|答案)|"
    r"(?:cannot|can't|unable to|could not|don't|do not) (?:find|answer|provide|know|have|confirm)|"
    r"(?:does not|doesn't|not) (?:mention|specif|contain|state|provided|listed)|"
    r"(?:insufficient|no|not enough) (?:relevant )?(?:information|evidence|details)"
)
NEGATION = re.compile(r"並非|不是|不在|不屬於|不包含|\b(?:isn't|aren't|not|neither)\b")


def grade(row, negatives=None):
    topic, lang = row["id"].rsplit("-", 1)
    negative = topic in (negatives or {})
    question = negatives[topic][lang] if negative else QUESTIONS[topic][lang]
    if row["question"] != question or row["expected"] != (None if negative else topic):
        raise ValueError(f"Question or label mismatch for {row['id']}")
    rule = {"facts": {}} if negative else RULES[topic]
    facts = rule["facts"] | rule.get(lang, {})
    text = unicodedata.normalize("NFKC", row["answer"]).casefold()
    text = " ".join(text.replace("*", "").split())
    if not text:
        raise ValueError(
            f"Missing answer for {row['id']}. Do not grade --search-only runs."
        )
    missing = [name for name, pattern in facts.items() if not re.search(pattern, text)]
    conflicts = [
        m.group()
        for pattern in rule.get("conflicts", [])
        if (m := re.search(pattern, text))
    ]
    if row["accepted"] is False:
        status = "gate_refusal"
    elif REFUSAL.search(text):
        status = "model_refusal"
    elif negative:
        status = "review_unsupported_answer"
    elif conflicts:
        status = "possible_false_claim"
    elif NEGATION.search(text):
        status = "review_negation"
    elif not missing:
        status = "complete"
    elif len(missing) == len(facts):
        status = "no_match"
    else:
        status = "partial"
    return {
        "id": row["id"],
        "status": status,
        "missing": missing,
        "conflicts": conflicts,
        "target_url_returned": None if negative else SITES[topic] in row["urls"],
    }


def summarize(rows):
    counts = Counter(r["status"] for r in rows)
    return {
        "questions": len(rows),
        "counts": dict(counts),
        "complete_rate": counts["complete"] / len(rows),
        "complete_with_target_url": sum(
            r["status"] == "complete" and r["target_url_returned"] for r in rows
        ),
    }


def report(path, language, include_negatives=False):
    languages = [language] if language else ["zh", "en"]
    expected = {f"{topic}-{lang}" for topic in QUESTIONS for lang in languages}
    negatives = {}
    if include_negatives:
        pairs = json.loads((ROOT / "negatives.json").read_text(encoding="utf8"))
        negatives = {
            "negative-" + label: dict(zip(("zh", "en"), pair, strict=True))
            for label, pair in pairs.items()
        }
        expected.update(f"{topic}-{lang}" for topic in negatives for lang in languages)
    details = [
        grade(json.loads(line), negatives)
        for line in path.read_text(encoding="utf8").splitlines()
    ]
    rows = [r for r in details if not r["id"].startswith("negative-")]
    controls = [r for r in details if r["id"].startswith("negative-")]
    if len(details) != len(expected) or {r["id"] for r in details} != expected:
        raise ValueError(
            "Expected exactly one answer per question for the requested languages"
        )
    return {
        "limits": __doc__,
        "overall": summarize(rows),
        "languages": {
            lang: summarize([r for r in rows if r["id"].endswith("-" + lang)])
            for lang in languages
        },
        "negative_controls": dict(Counter(r["status"] for r in controls)),
        "details": details,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("answers", type=Path, help="JSONL output from pipeline.py")
    parser.add_argument(
        "--language", choices=("zh", "en"), help="For single-language runs"
    )
    parser.add_argument(
        "--negatives", action="store_true", help="Require negative controls too"
    )
    args = parser.parse_args()
    print(
        json.dumps(
            report(args.answers, args.language, args.negatives),
            ensure_ascii=False,
            indent=2,
        )
    )
