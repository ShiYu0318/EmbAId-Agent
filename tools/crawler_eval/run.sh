#!/bin/sh
set -eu
cd "$(dirname "$0")/../../apps/api"
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
git show 2019ffa5ff69fb7015be48a41cf97b5cd29e5842:apps/api/src/ingestion/web.py > "$tmp/previous.py"
PYTHONPATH=. uv run --no-sync --with parsel==1.12.1 --with selectolax==1.0.2 \
  python ../../tools/crawler_eval/bench.py "$tmp/previous.py" "$@"
