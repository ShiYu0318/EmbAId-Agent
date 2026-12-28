#!/usr/bin/env bash
# Fail when a locked production dependency has a known vulnerability (#276).
# Run it locally from the repository root the same way CI does.
set -euo pipefail

# Accepted until a fixed release exists. Each entry needs the reason it cannot hurt us, and is
# removed as soon as an upgrade is available:
# - CVE-2026-137940: pillow's ImageMath. Only the optional ocr-local extra installs pillow, and
#   neither RapidOCR nor our code evaluates ImageMath expressions. No fixed release yet.
ignored=(--ignore-vuln CVE-2026-137940)

requirements=$(mktemp)
trap 'rm -f "$requirements"' EXIT
status=0

for project in apps/api tools/setup_cli tools/embaid_mcp packages/sdk-python; do
  echo "== $project"
  uv export --project "$project" --frozen --no-dev --no-emit-project --all-extras \
    --format requirements-txt --quiet --output-file "$requirements" >/dev/null
  uvx pip-audit --requirement "$requirements" --require-hashes --disable-pip \
    "${ignored[@]}" || status=1
done

echo "== pnpm workspace"
pnpm audit --prod || status=1

exit "$status"
