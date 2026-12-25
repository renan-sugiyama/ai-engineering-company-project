"""Persistence for exhausted Celery task failures."""
from __future__ import annotations

import os

import psycopg


def record_failure(*, task_id: str, attempt: int, error: str) -> None:
    database_url = os.getenv("REPORTING_DATABASE_URL")
    if not database_url:
        raise RuntimeError("REPORTING_DATABASE_URL must be configured to persist task failures")
    with psycopg.connect(database_url) as connection:
        connection.execute(
            """INSERT INTO reporting.celery_task_dlq (task_id, attempt, error_message)
               VALUES (%s, %s, %s)
               ON CONFLICT (task_id) DO UPDATE SET
                 attempt = EXCLUDED.attempt,
                 error_message = EXCLUDED.error_message""",
            (task_id, attempt, error),
        )
