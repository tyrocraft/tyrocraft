#!/usr/bin/env bash
# Send generated requests to the Studio's API (Schemathesis, from /openapi.json) and fail on any
# answer 500. Works on a project of its own in a temporary folder: it saves and deletes.
# Usage: scripts/fuzz_api.sh [seed]   (default: 1; "random" for another one each time)
set -euo pipefail
cd "$(dirname "$0")/.."
seed="${1:-1}"; [ "$seed" = random ] && seed="$RANDOM"
python="${PYTHON:-.venv/bin/python}"
work="$(mktemp -d)"
"$python" scripts/fuzz_api_server.py "$work" >"$work/server.log" 2>&1 &
server=$!
trap 'kill $server 2>/dev/null || true; rm -rf "$work"' EXIT
for _ in $(seq 100); do [ -s "$work/url" ] && break; sleep 0.2; done
url="$(cat "$work/url")"
echo "Seed $seed, server $url"
# The event streams don't end by themselves; browse would list this machine's folders
uvx --from "schemathesis>=4,<5" schemathesis run "$url/openapi.json" --url "$url" \
  --checks not_a_server_error --phases examples,coverage,fuzzing --max-examples 25 --max-time 90 --seed "$seed" \
  --exclude-path-regex '/events$' --request-timeout 20 --workers 2 --no-color
