#!/bin/sh
set -eu

database_url() {
  DB_ROLE="$1" DB_PASSWORD="$2" python -c 'import os; from urllib.parse import quote; print("postgresql://{}:{}@telemetry-postgres:5432/telemetry".format(quote(os.environ["DB_ROLE"], safe=""), quote(os.environ["DB_PASSWORD"], safe="")))'
}

: "${TELEMETRY_INGEST_PASSWORD:?Set TELEMETRY_INGEST_PASSWORD}"
export TELEMETRY_DATABASE_URL="$(database_url telemetry_ingest "$TELEMETRY_INGEST_PASSWORD")"
export TELEMETRY_READ_DATABASE_URL="$TELEMETRY_DATABASE_URL"
if [ -n "${TELEMETRY_OWNER_PASSWORD:-}" ]; then
  export REPORTING_DATABASE_URL="$(database_url telemetry_owner "$TELEMETRY_OWNER_PASSWORD")"
fi
exec "$@"