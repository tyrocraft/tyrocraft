#!/usr/bin/env bash
# Known vulnerabilities in the locked dependencies (uv.lock), from PyPI's advisories.
set -euo pipefail
cd "$(dirname "$0")/.."
work="$(mktemp -d)"; trap 'rm -rf "$work"' EXIT
uv export --quiet --locked --extra dev --no-emit-project --format requirements-txt > "$work/requirements.txt"
uvx pip-audit --require-hashes --disable-pip -r "$work/requirements.txt"
