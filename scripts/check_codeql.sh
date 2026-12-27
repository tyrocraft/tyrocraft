#!/usr/bin/env bash
# Scan the checkout, with uncommitted changes, with the queries of GitHub's code scanning.
# Exit code 1: alerts, or a scan that failed; 3: CodeQL isn't available here.
# CodeQL is downloaded on first use (0.7 GB, 1.4 GB unpacked) to ~/.cache/tyrocraft or $CODEQL_CACHE.
set -euo pipefail
cd "$(dirname "$0")/.."
version=2.27.7 # with its checksums, from github.com/github/codeql-action/releases
case "$(uname -s)-$(uname -m)" in
  Linux-x86_64) platform=linux64 sum=3305b7323394d5a0e31b1804bdb6869ecb79417d14b8a7d1ae66e5fdc347ff60 ;;
  Darwin-*) platform=osx64 sum=28d9d65c3f477c859927e6c1cc6b52ae9c8939b310876ab130e862634cdff4ad ;;
  *) echo "There is no CodeQL for this system"; exit 3 ;;
esac
command -v jq >/dev/null || { echo "Needs jq"; exit 3; }
work="$(mktemp -d)"; trap 'rm -rf "$work"' EXIT

cache="${CODEQL_CACHE:-$HOME/.cache/tyrocraft}/codeql-$version"
if [ ! -x "$cache/codeql/codeql" ]; then
  echo "Downloading CodeQL $version to $cache"
  mkdir -p "$(dirname "$cache")"
  new="$(mktemp -d "$cache.XXXXXX")"; trap 'rm -rf "$work" "$new"' EXIT
  curl -fsSL -o "$new/bundle.tar.gz" "https://github.com/github/codeql-action/releases/download/codeql-bundle-v$version/codeql-bundle-$platform.tar.gz" \
    || { echo "The download failed"; exit 3; }
  sha256="$(command -v sha256sum || echo "shasum -a 256")" # macOS has only shasum
  [ "$($sha256 <"$new/bundle.tar.gz" | cut -d' ' -f1)" = "$sum" ] || { echo "The download has the wrong checksum"; exit 1; }
  tar -xzf "$new/bundle.tar.gz" -C "$new"
  rm "$new/bundle.tar.gz"
  mv "$new" "$cache"
fi

# Only the project's own files: no .venv, caches or deleted files
mkdir "$work/src"
git ls-files -z --cached --others --exclude-standard \
  | while IFS= read -r -d '' file; do [ ! -f "$file" ] || printf '%s\0' "$file"; done \
  | tar -cf - --null -T - | tar -xf - -C "$work/src"

scan() { # scan <language>
  "$cache/codeql/codeql" database create "$work/$1" --language="$1" --source-root="$work/src" -j2 -M4000 \
    && "$cache/codeql/codeql" database analyze "$work/$1" "$1-code-scanning.qls" \
      --format=sarif-latest --output="$work/$1.sarif" -j2 -M4000
}
languages=(python javascript actions)
for language in "${languages[@]}"; do scan "$language" >"$work/$language.log" 2>&1 & done
wait
status=0
for language in "${languages[@]}"; do
  if [ ! -s "$work/$language.sarif" ]; then
    echo "The scan of $language failed:"; tail -n 15 "$work/$language.log"; status=1; continue
  fi
  alerts="$(jq -r '.runs[].results[] | .locations[0].physicalLocation as $at
    | "\($at.artifactLocation.uri):\($at.region.startLine): \(.message.text) (\(.ruleId))"' "$work/$language.sarif")"
  if [ -n "$alerts" ]; then echo "$alerts"; status=1; else echo "$language: no alerts"; fi
done
exit $status
