CREATE TABLE IF NOT EXISTS reporting.celery_task_dlq (
    task_id TEXT PRIMARY KEY,
    attempt INTEGER NOT NULL CHECK (attempt > 0),
    error_message TEXT NOT NULL,
    failed_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS celery_task_dlq_failed_at_idx
    ON reporting.celery_task_dlq (failed_at DESC);
GRANT INSERT, UPDATE ON reporting.celery_task_dlq TO reporting_pipeline_writer;
GRANT SELECT ON reporting.celery_task_dlq TO reporting_api_reader;
