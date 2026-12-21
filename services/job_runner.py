"""Persistence helpers for independent background jobs."""

from __future__ import annotations

import os
from datetime import date
from typing import Any

import psycopg

MAX_ERROR_MESSAGE_LENGTH = 4000


def _connect() -> psycopg.Connection[Any]:
    database_url = os.environ.get("JOB_RUNS_DATABASE_URL")
    if not database_url:
        raise RuntimeError("JOB_RUNS_DATABASE_URL is required")
    return psycopg.connect(database_url, connect_timeout=10)


def create_job_run(job_name: str, target_date: date) -> tuple[int, str]:
    """Create one row per job/date or return its existing ID and status."""
    with _connect() as connection:
        row = connection.execute(
            """
            INSERT INTO public.job_runs (job_name, target_date, status)
            VALUES (%s, %s, 'pending')
            ON CONFLICT (job_name, target_date) DO NOTHING
            RETURNING id, status
            """,
            (job_name, target_date),
        ).fetchone()
        if row is None:
            row = connection.execute(
                """SELECT id, status FROM public.job_runs
                   WHERE job_name = %s AND target_date = %s""",
                (job_name, target_date),
            ).fetchone()
        if row is None:
            raise RuntimeError("Could not create or retrieve job run")
        return int(row[0]), str(row[1])


def mark_processing(job_run_id: int) -> bool:
    try:
        with _connect() as connection:
            row = connection.execute(
                                """UPDATE public.job_runs AS candidate
                   SET status = 'processing', started_at = now(), finished_at = NULL,
                       error_message = NULL
                                     WHERE candidate.id = %s AND candidate.status = 'pending'
                     AND NOT EXISTS (
                         SELECT 1 FROM public.job_runs AS active
                                                 WHERE active.job_name = candidate.job_name
                           AND active.status = 'processing'
                     )
                   RETURNING id""",
                (job_run_id,),
            ).fetchone()
            return row is not None
    except psycopg.errors.UniqueViolation:
        # The partial unique index is the atomic guard for competing date keys.
        return False


def mark_completed(job_run_id: int) -> bool:
    with _connect() as connection:
        row = connection.execute(
            """UPDATE public.job_runs
               SET status = 'completed', finished_at = now(), error_message = NULL
               WHERE id = %s AND status = 'processing'
               RETURNING id""",
            (job_run_id,),
        ).fetchone()
        return row is not None


def mark_failed(job_run_id: int, error_message: str) -> bool:
    bounded_message = error_message[:MAX_ERROR_MESSAGE_LENGTH]
    with _connect() as connection:
        row = connection.execute(
            """UPDATE public.job_runs
               SET status = 'failed', finished_at = now(), error_message = %s
               WHERE id = %s AND status IN ('pending', 'processing')
               RETURNING id""",
            (bounded_message, job_run_id),
        ).fetchone()
        return row is not None


def has_processing_lock(job_name: str) -> bool:
    with _connect() as connection:
        row = connection.execute(
            """SELECT EXISTS (
                   SELECT 1 FROM public.job_runs
                   WHERE job_name = %s AND status = 'processing'
               )""",
            (job_name,),
        ).fetchone()
        return bool(row and row[0])


def has_completed_for_date(job_name: str, target_date: date) -> bool:
    with _connect() as connection:
        row = connection.execute(
            """SELECT EXISTS (
                   SELECT 1 FROM public.job_runs
                   WHERE job_name = %s AND target_date = %s AND status = 'completed'
               )""",
            (job_name, target_date),
        ).fetchone()
        return bool(row and row[0])