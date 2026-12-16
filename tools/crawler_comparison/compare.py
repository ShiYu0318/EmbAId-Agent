"""Run only with trusted local fixtures produced by fixtures.py."""

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import psutil

HERE = Path(__file__).resolve().parent


def score(manifest, data):
    hits = total = links = expected = pages = chars = 0
    errors = []
    for key, item in manifest.items():
        row = data[key]
        if row.get("error"):
            errors.append(key)
        text = "".join(row["text"].split())
        found = sum("".join(term.split()) in text for term in item["evidence"])
        if key not in ("hydration", "discovery"):
            total += len(item["evidence"])
            hits += found
            pages += int(found == len(item["evidence"]))
            chars += len(text)
        paths = {
            urlsplit(url).path for url in row["links"] if urlsplit(url).hostname == "127.0.0.1"
        }
        links += len(paths.intersection(item["links"]))
        expected += len(item["links"])
    return {
        "ncu_pages": pages,
        "evidence": [hits, total],
        "chars": chars,
        "links": [links, expected],
        "discovery": all(x in data["discovery"]["text"] for x in manifest["discovery"]["evidence"]),
        "hydration": all(x in data["hydration"]["text"] for x in manifest["hydration"]["evidence"])
        if "hydration" in data
        else None,
        "errors": errors,
    }


def trial(engine, mode, manifest, origin):
    with tempfile.TemporaryDirectory() as folder:
        source = Path(folder) / "input.json"
        dest = Path(folder) / "output.json"
        source.write_text(json.dumps({key: origin + v["path"] for key, v in manifest.items()}))
        args = [mode, str(source), str(dest)]
        if engine == "crawlee":
            cmd = ["node", str(HERE / "crawlee.cjs"), *args]
        elif engine == "embaid":
            cmd = [
                str(HERE.parents[1] / "apps/api/.venv/bin/python"),
                str(HERE / "baseline.py"),
                *args,
            ]
        else:
            cmd = [sys.executable, str(HERE / "engines.py"), *args, engine]
        start = time.perf_counter()
        peak = 0
        with subprocess.Popen(
            cmd,
            cwd=folder,
            stdout=sys.stderr,
            env={**os.environ, "PYTHONPATH": str(HERE.parents[1] / "apps/api")},
        ) as proc:
            root = psutil.Process(proc.pid)
            while proc.poll() is None:
                try:
                    rss = sum(p.memory_info().rss for p in [root, *root.children(recursive=True)])
                    peak = max(peak, rss)
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    pass
                if time.perf_counter() - start > 120:
                    proc.kill()
                    raise TimeoutError(engine)
                time.sleep(0.025)
            if proc.returncode:
                raise RuntimeError((engine, mode, proc.returncode))
        elapsed = time.perf_counter() - start
        return {
            "engine": engine,
            "mode": mode,
            "seconds": round(elapsed, 3),
            "rss_mib": round(peak / 2**20),
            **score(manifest, json.loads(dest.read_text())),
        }


def main(folder, repeats):
    full = json.loads((folder / "manifest.json").read_text())
    server = ThreadingHTTPServer(
        ("127.0.0.1", 0), partial(SimpleHTTPRequestHandler, directory=str(folder))
    )
    origin = f"http://127.0.0.1:{server.server_port}"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        for i in range(repeats):
            for mode in ["static", "browser"]:
                manifest = {k: v for k, v in full.items() if mode == "browser" or k != "hydration"}
                engines = ["scrapling", "crawlee", "crawl4ai"]
                if mode == "static":
                    engines.append("embaid")
                for engine in engines[i % len(engines) :] + engines[: i % len(engines)]:
                    print(json.dumps(trial(engine, mode, manifest, origin)), flush=True)
    finally:
        server.shutdown()
        server.server_close()


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve(), int(sys.argv[2]))
