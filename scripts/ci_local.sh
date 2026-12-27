#!/usr/bin/env bash
# Run the checks from .github/workflows/ci.yml locally, and those for security that GitHub runs
# later (code scanning, known vulnerabilities), and print a Markdown summary.
# Usage: scripts/ci_local.sh [summary-file]   (default: .ci_local.md)
# Exit code is non-zero if any check fails. A green summary without a remark means: this
# commit, without local changes, with the dependencies of uv.lock, on CI's Python.
set -uo pipefail
cd "$(dirname "$0")/.."
out="${1:-.ci_local.md}"
logs="$(mktemp -d)"; trap 'rm -rf "$logs"' EXIT
status=0 rows="" fails="" remarks=""
remark() { remarks+="- ⚠️ $1"$'\n'; }

commit="$(git rev-parse --short HEAD)"
[ -z "$(git status --porcelain)" ] || remark "Uncommitted changes: this is not \`$commit\` alone"

# Isolated venv on CI's lint Python (3.11), brought up to date on every run
if command -v uv >/dev/null; then
  # --locked: fails if uv.lock doesn't fit pyproject.toml ("uv lock" updates it)
  uv sync -q --locked --extra dev -p 3.11 || exit 1
else
  [ -x .venv/bin/python ] || "$(command -v python3.11 || command -v python3)" -m venv .venv || exit 1
  .venv/bin/pip install -q --upgrade -e ".[dev]" || exit 1
  remark "Without uv: the newest allowed dependencies, not those of uv.lock"
fi
export PATH="$PWD/.venv/bin:$PATH"
python="$(python -c 'import platform; print(platform.python_version())')"
[[ "$python" == 3.11.* ]] || remark "Python $python instead of 3.11"

run() {  # run <name> <cmd...>
  local name="$1" log="$logs/${1// /_}"; shift
  if "$@" >"$log" 2>&1; then
    rows+="| $name | ✅ |"$'\n'
  else
    status=1
    rows+="| $name | ❌ |"$'\n'
    fails+=$'\n'"<details><summary>$name</summary>"$'\n\n```\n'"$(tail -n 40 "$log")"$'\n```\n</details>\n'
  fi
}

run "docs"        python -m tyrocraft.scripts.generate_docs --check
if [ $status -ne 0 ] && python -m tyrocraft.scripts.generate_docs >/dev/null 2>&1; then
  remark "Documentation was out of date and has been regenerated: commit it and run this again"
fi
run "ruff check"  ruff check tyrocraft examples
run "ruff format" ruff format --check tyrocraft examples
run "mypy"        mypy tyrocraft
if command -v npm >/dev/null; then
  run "eslint"      scripts/check_js.sh
else
  remark "Without Node.js: the Studio's scripts weren't checked (eslint)"
fi
if command -v uv >/dev/null; then
  run "known vulnerabilities" scripts/check_vulnerabilities.sh
else
  remark "Without uv: the dependencies weren't checked for known vulnerabilities"
fi
codeql=0; scripts/check_codeql.sh >"$logs/codeql_result" 2>&1 || codeql=$?
if [ $codeql -eq 3 ]; then
  remark "No code scanning (CodeQL): $(tail -n 1 "$logs/codeql_result")"
else
  run "CodeQL"      bash -c 'cat "$1"; exit "$2"' - "$logs/codeql_result" $codeql
fi
run "pytest"      pytest -q -p no:cacheprovider --no-cov -n auto --dist loadgroup -rsfE --show-capture=no
tests="$(tail -n 1 "$logs/pytest" | tr -d '=' | xargs)"
seed="$(grep -om1 -- '--randomly-seed=[0-9]*' "$logs/pytest")"
skipped="$(grep '^SKIPPED' "$logs/pytest" | cut -c1-200)"
[ -z "$skipped" ] || remark "Skipped tests: $(echo "$skipped" | sed 's/^SKIPPED //' | paste -sd';')"

{
  echo "### Local CI — Python $python, commit \`$commit\`"
  echo
  echo "| Check | Result |"
  echo "|---|---|"
  printf '%s' "$rows"
  echo
  echo "pytest: \`$tests\` (\`$seed\`)"
  [ -z "$remarks" ] || printf '\n%s' "$remarks"
  grep -E '^(FAILED|ERROR) ' "$logs/pytest" | cut -c1-250 | sed 's/^/- /'
  printf '%s' "$fails"
} >"$out"
cat "$out"
exit $status
