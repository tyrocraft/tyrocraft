#!/usr/bin/env bash
# Run the checks from .github/workflows/ci.yml locally and print a Markdown summary.
# Usage: scripts/ci_local.sh [summary-file]   (default: .ci_local.md)
# Exit code is non-zero if any check fails.
set -uo pipefail
cd "$(dirname "$0")/.."
out="${1:-.ci_local.md}"
log="$(mktemp)"; trap 'rm -f "$log"' EXIT
status=0
rows=""

# Isolated venv on the CI lint Python (3.11) so site-packages can't leak into mypy
if [ ! -x .venv/bin/python ]; then
  py="$(command -v python3.11 || command -v python3)"
  { command -v uv >/dev/null && uv venv -q -p "$py" .venv && uv pip install -q -p .venv -e ".[dev]"; } \
    || { "$py" -m venv .venv && .venv/bin/pip install -q -e ".[dev]"; } || exit 1
fi
export PATH="$PWD/.venv/bin:$PATH"

run() {  # run <name> <cmd...>
  local name="$1"; shift
  if "$@" >"$log" 2>&1; then
    rows+="| $name | ✅ |"$'\n'
  else
    status=1
    rows+="| $name | ❌ |"$'\n'
    fails+=$'\n'"<details><summary>$name</summary>"$'\n\n```\n'"$(tail -n 40 "$log")"$'\n```\n</details>\n'
  fi
}

fails=""
# Prepare: regenerate the generated documentation sections (CI only checks them)
run "docs"        python -m agent_framework.scripts.generate_docs
run "ruff check"  ruff check agent_framework examples
run "ruff format" ruff format --check agent_framework examples
run "mypy"        mypy agent_framework
run "pytest"      pytest -q -p no:cacheprovider --no-cov
tests="$(grep -E '(passed|failed|error)' "$log" | tail -n 1 | tr -d '=' | xargs)"

{
  echo "### Local CI — $(python --version 2>&1), commit \`$(git rev-parse --short HEAD)\`"
  echo
  echo "| Check | Result |"
  echo "|---|---|"
  printf '%s' "$rows"
  echo
  [ -n "$tests" ] && echo "pytest: \`$tests\`"
  printf '%s' "$fails"
} >"$out"
cat "$out"
exit $status
