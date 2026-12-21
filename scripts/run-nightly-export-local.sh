#!/usr/bin/env bash
set -euo pipefail

repository_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$repository_root"

if [ ! -x .venv/bin/python ]; then
  echo "Missing .venv/bin/python; install the project and data/pipelines/requirements.txt first." >&2
  exit 1
fi

if ! source data/pipelines/local_database_urls.sh; then
  echo "Could not configure local database URLs." >&2
  exit 1
fi

mkdir -p var/log
exec .venv/bin/python scripts/nightly_export.py "$@"
