#!/usr/bin/env bash
# Fetch a provider catalog page by page into OUT_DIR and combine into all-models.json.
# Usage: POLZA_COOKIE='...' ./fetch-catalog.sh [OUT_DIR]
set -euo pipefail

OUT_DIR="${1:-.tmp/polza-ai}"
COOKIE="${POLZA_COOKIE:?set POLZA_COOKIE from the dashboard browser session}"
FILTERS="${POLZA_FILTERS:-inputModalities=text%2Cimage&outputModalities=text}"
LIMIT="${POLZA_LIMIT:-20}"
UA='Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/157.0.0.0 Safari/537.36'

mkdir -p "$OUT_DIR"
page=1
while :; do
  f=$(printf '%s/page-%02d.raw' "$OUT_DIR" "$page")
  code=$(curl -sS \
    --url "https://polza.ai/api/v2/models/catalog?page=${page}&limit=${LIMIT}&${FILTERS}" \
    -H 'accept: */*' \
    -H 'accept-language: ru,en;q=0.9,uk;q=0.8' \
    -H 'cache-control: no-cache' \
    -b "$COOKIE" \
    -H 'pragma: no-cache' \
    -H 'priority: u=1, i' \
    -H 'referer: https://polza.ai/dashboard/models' \
    -H "user-agent: $UA" \
    -o "$f" -w '%{http_code}')
  echo "page $page -> $code ($(wc -c < "$f") bytes)" >&2
  [ "$code" = "200" ] || break
  total_pages=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["meta"]["totalPages"])' "$f")
  [ "$page" -lt "$total_pages" ] || break
  page=$((page + 1))
done

python3 - "$OUT_DIR" <<'PY'
import glob, json, os, sys
out = sys.argv[1]
models = []
for f in sorted(glob.glob(os.path.join(out, 'page-*.raw'))):
    models += json.load(open(f))['data']
json.dump(models, open(os.path.join(out, 'all-models.json'), 'w'), ensure_ascii=False, indent=1)
print(f'{len(models)} models saved to {out}/all-models.json', file=sys.stderr)
PY
