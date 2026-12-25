#!/bin/sh
set -eu

export TELEMETRY_DATABASE_URL="$(DB_ROLE=telemetry_ingest DB_PASSWORD="$TELEMETRY_INGEST_PASSWORD" python -c 'import os; from urllib.parse import quote; print("postgresql://{}:{}@telemetry-postgres:5432/telemetry".format(quote(os.environ["DB_ROLE"], safe=""), quote(os.environ["DB_PASSWORD"], safe="")))')"
export TELEMETRY_READ_DATABASE_URL="$TELEMETRY_DATABASE_URL"
export REPORTING_DATABASE_URL="$(DB_ROLE=telemetry_owner DB_PASSWORD="$TELEMETRY_OWNER_PASSWORD" python -c 'import os; from urllib.parse import quote; print("postgresql://{}:{}@telemetry-postgres:5432/telemetry".format(quote(os.environ["DB_ROLE"], safe=""), quote(os.environ["DB_PASSWORD"], safe="")))')"

prefect work-pool create local-process-pool --type process --no-prompt 2>/dev/null || true
prefect deploy data/pipelines/support_performance.py:support_performance_flow \
  --name local \
  --pool local-process-pool \
  --no-prompt