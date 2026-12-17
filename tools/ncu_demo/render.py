"""Record a deterministic 1080p replay of four verified NCU pipeline responses."""

import argparse
import hashlib
import json
import subprocess
from pathlib import Path

import imageio_ffmpeg
from playwright.sync_api import sync_playwright

# Excerpts are checked against the corpus before rendering. Only whitespace is normalized.
CASES = {
    "admission-phd": ("研究生招生", "博士班 博士班甄試 博士班考試 國際研究生學程 (TIGP)"),
    "emba-classroom": (
        "教學空間",
        "EMBA主要使用空間為管理二館二樓，除辦公室外另有三間EMBA教室和三間EMBA研究討論室",
    ),
    "cc-history": (
        "校史查詢",
        "本校電子計算機中心設立於民國六十四年，隸屬於教務處下"
        "……從創設初期，租用IBM 370/125小型計算機",
    ),
    "cc-hours": (
        "服務時間",
        "Service Desk服務櫃台 週一至週五08:00-17:00……中央大學志希館1F",
    ),
}
FPS = 24


def read(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def prepare(args):
    docs = {d["_id"]: d for d in read(args.data / "corpus.jsonl")}
    queries = {d["_id"]: d["text"] for d in read(args.data / "queries.jsonl")}
    rows = {r["id"]: r for r in read(args.answers)}
    if len(docs) != 16 or len(rows) != 24 or rows.keys() != queries.keys():
        raise ValueError("Expected the entire 24-query run on 16 documents")
    scenes = []
    for did, (topic, excerpt) in CASES.items():
        doc = docs[did]
        row = rows[did + "-zh"]
        url = doc["metadata"]["url"]
        approved = did != "cc-hours"
        if (
            row["question"] != queries[row["id"]]
            or row["accepted"] != approved
            or row["urls"] != ([url] if approved else [])
            or row["sources"] != [did]
            or not all(
                "".join(part.split()) in "".join(doc["text"].split())
                for part in excerpt.split("……")
            )
        ):
            raise ValueError(f"Source or outcome changed for {did}. Review before recording.")
        scenes.append(dict(row, title=doc["title"], url=url, topic=topic, excerpt=excerpt))

    review = hashlib.sha256(
        json.dumps([(r["question"], r["answer"]) for r in scenes]).encode()
    ).hexdigest()
    if review != "4dc0558111f49720f068685673f4dfa12e2b3dc55c43a1ef478bb21964a320df":
        raise ValueError(f"Responses changed. Manually verify before updating digest to {review}")
    return scenes, sum(r["accepted"] for r in rows.values())


def record(page, scenes, summary, pipe):
    # Hold static frames to give the reader enough time. reveal is an editorial effect.
    sections = [(None, 5), *zip(scenes, [8, 9, 13, 15], strict=True), (None, 6)]
    total = sum(seconds for _, seconds in sections)
    elapsed = 0
    for index, (scene, seconds) in enumerate(sections):
        page.evaluate(
            "show", {"scene": scene, "index": index, "total": len(scenes), "summary": summary}
        )
        answer = scene["answer"] if scene else ""
        steps = 18 if scene and scene["accepted"] else 1
        for i in range(steps):
            part = answer[: round(len(answer) * (i + 1) / steps)] if scene else None
            page.evaluate("update", {"part": part, "progress": (elapsed + seconds) / total})
            png = page.screenshot(type="png")
            frames = 3 if i < steps - 1 else seconds * FPS - 3 * (steps - 1)
            for _ in range(frames):
                pipe.write(png)
        print(f"Recorded {index} at {elapsed}s", flush=True)
        elapsed += seconds


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("answers", type=Path)
    parser.add_argument("data", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    scenes, summary = prepare(args)
    ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
    command = [
        ffmpeg,
        "-loglevel",
        "error",
        "-n",
        "-f",
        "image2pipe",
        "-vcodec",
        "png",
        "-framerate",
        str(FPS),
        "-i",
        "-",
        "-c:v",
        "libx264",
        "-crf",
        "16",
        "-pix_fmt",
        "yuv420p",
        "-movflags",
        "+faststart",
        str(args.output),
    ]
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome")
        page = browser.new_page(viewport={"width": 1920, "height": 1080}, offline=True)
        page.goto(Path(__file__).with_name("replay.html").resolve().as_uri())
        with subprocess.Popen(command, stdin=subprocess.PIPE) as encoder:
            try:
                record(page, scenes, summary, encoder.stdin)
            finally:
                encoder.stdin.close()
        browser.close()
        if encoder.returncode:
            raise RuntimeError("ffmpeg could not encode the video")


if __name__ == "__main__":
    main()
