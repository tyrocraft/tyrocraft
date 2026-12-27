#!/usr/bin/env bash
# Check the Studio's scripts with ESLint (eslint.config.mjs), installed into .eslint/ on first use.
set -euo pipefail
cd "$(dirname "$0")/.."
# axe-core: for the accessibility test (test_studio_access.py)
packages=(eslint@9.39.1 @eslint/js@9.39.1 globals@15.15.0 axe-core@4.14.1)
if [ "$(cat .eslint/installed 2>/dev/null)" != "${packages[*]}" ]; then
  mkdir -p .eslint
  npm install --silent --no-audit --no-fund --prefix .eslint "${packages[@]}"
  echo "${packages[*]}" > .eslint/installed
fi
.eslint/node_modules/.bin/eslint --max-warnings 0 agent_framework/studio/static
