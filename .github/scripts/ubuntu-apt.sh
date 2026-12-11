#!/usr/bin/env bash
set -euo pipefail

# Poppler and Tesseract dependencies come from Ubuntu's signed Noble archive.
# The runner also configures unrelated vendor repositories.
sources=/etc/apt/sources.list.d/ubuntu.sources
test -s "$sources"
exec timeout --kill-after=15s 4m sudo apt-get \
  -o "Dir::Etc::sourcelist=$sources" -o Dir::Etc::sourceparts=- \
  -o Acquire::http::Timeout=20 -o Acquire::https::Timeout=20 -o Acquire::Retries=2 "$@"
