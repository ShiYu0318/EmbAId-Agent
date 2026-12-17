"""Loopback HTTP replay of the EmbAId extractor. No outbound service configuration."""

import json
import sys
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from src.ingestion.web import extract_readable

if __name__ == "__main__":
    mode, source, dest = sys.argv[1:]
    result = {}
    with httpx.Client(trust_env=False) as client:
        for key, url in json.loads(Path(source).read_text()).items():
            if urlsplit(url).hostname != "127.0.0.1":
                raise ValueError("Local replay only")
            page = extract_readable(client.get(url).raise_for_status().text, url)
            result[key] = {"text": page.text, "links": page.links}
    Path(dest).write_text(json.dumps(result))
