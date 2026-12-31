#!/bin/bash

set -euo pipefail

echo "🚀 Setting up Congressional Tech development environment..."

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

expected_node="$(tr -d '\r\n' < .node-version)"
if [[ "$(node -p 'process.versions.node')" != "$expected_node" ]]; then
    echo "Node $expected_node required; update the container feature and rebuild." >&2
    exit 1
fi
npm_spec="$(node -p "require('./apps/site/package.json').packageManager")"
if [[ ! "$npm_spec" =~ ^npm@[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
    echo 'The site packageManager must pin an exact npm version.' >&2
    exit 1
fi
if [[ "$(npm --version)" != "${npm_spec#npm@}" ]]; then
    echo "$npm_spec required; update the container feature and rebuild." >&2
    exit 1
fi

if ! command -v uv >/dev/null 2>&1; then
    python3 -m pip install --user 'uv==0.11.21'
    export PATH="$HOME/.local/bin:$PATH"
fi
uv sync --frozen

poppler_version="$(.venv/bin/python -c 'import tomllib; print(tomllib.load(open("test-suites.toml", "rb"))["environment"]["poppler"]["version"])')"
poppler_prefix="$HOME/.local/poppler"
poppler_ready=true
for tool in pdfinfo pdftotext pdftoppm; do
    if ! tool_version="$("$poppler_prefix/bin/$tool" -v 2>&1)" ||
        [[ "${tool_version%%$'\n'*}" != "$tool version $poppler_version" ]]; then
        poppler_ready=false
        break
    fi
done
if [[ "$poppler_ready" != true ]]; then
    CMAKE_BUILD_PARALLEL_LEVEL=2 bash .github/scripts/install-poppler.sh "$poppler_prefix"
fi
export PATH="$poppler_prefix/bin:$PATH"

.venv/bin/python scripts/dev.py prepare-baseline
.venv/bin/python scripts/dev.py inventory
.venv/bin/python scripts/dev.py doctor

npm --prefix apps/site ci --workspaces=false --engine-strict --no-audit --no-fund

echo "Base development environment ready. Activate Python with: source .venv/bin/activate"
echo "Run the website with: npm --prefix apps/site run dev"
echo "Native lake/model tests still require a pinned local DOCSPEC_JOB_CONFIG; see .devcontainer/README.md."
