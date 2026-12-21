#!/bin/sh
set -eu

: "${POSTGRES_PASSWORD:?Set TELEMETRY_POSTGRES_PASSWORD}"
: "${TELEMETRY_OWNER_PASSWORD:?Set TELEMETRY_OWNER_PASSWORD}"
: "${TELEMETRY_INGEST_PASSWORD:?Set TELEMETRY_INGEST_PASSWORD}"
export PGPASSWORD="$POSTGRES_PASSWORD"

psql_db() {
  psql -h telemetry-postgres -U postgres -d telemetry -v ON_ERROR_STOP=1 "$@"
}

if [ "$(psql_db -tAc "SELECT to_regclass('public.telemetry_events') IS NOT NULL")" = "f" ]; then
  for migration in \
    001_create_telemetry_events.sql \
    002_allow_null_telemetry_service.sql \
    003_add_telemetry_value_message.sql \
    004_grant_telemetry_ingest_report_select.sql; do
    psql_db -f "/workspace/services/telemetry-api/migrations/$migration"
  done
else
  psql_db <<'SQL'
\getenv telemetry_owner_password TELEMETRY_OWNER_PASSWORD
\getenv telemetry_ingest_password TELEMETRY_INGEST_PASSWORD
\o /dev/null
SELECT format(
  'CREATE ROLE telemetry_owner LOGIN PASSWORD %L NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS',
  :'telemetry_owner_password'
)
WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'telemetry_owner')
\gexec
SELECT format(
  'CREATE ROLE telemetry_ingest LOGIN PASSWORD %L NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS',
  :'telemetry_ingest_password'
)
WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'telemetry_ingest')
\gexec
\o
SQL
  psql_db -c "ALTER SCHEMA public OWNER TO telemetry_owner" \
    -c "ALTER TABLE public.telemetry_events OWNER TO telemetry_owner"
  psql_db -f /workspace/services/telemetry-api/migrations/004_grant_telemetry_ingest_report_select.sql
fi

psql_db -f /workspace/data/pipelines/reporting_schema.sql
psql_db -c "GRANT reporting_pipeline_writer, reporting_api_reader TO telemetry_owner"
psql_db -f /workspace/data/pipelines/job_runs_schema.sql