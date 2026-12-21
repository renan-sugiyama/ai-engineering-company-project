"""Nightly independent telemetry export and pipeline trigger.

Exit codes: 0 for success, duplicate skip, or lock cancellation; 1 for failure.
"""

from __future__ import annotations

import argparse
import csv
import logging
import os
import subprocess
import sys
import tempfile
import time as time_module
from datetime import date, datetime, time as datetime_time, timedelta, timezone
from pathlib import Path
from typing import Callable

import psycopg

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
JOB_NAME = "nightly_export"
CSV_FIELDS = ("id", "event_type", "timestamp", "service", "tags", "level", "value", "message")

if str(REPOSITORY_ROOT) not in sys.path:
    sys.path.insert(0, str(REPOSITORY_ROOT))

from services import job_runner


class UTCFormatter(logging.Formatter):
    converter = time_module.gmtime


def _configure_logging() -> logging.Logger:
    handler = logging.StreamHandler()
    handler.setFormatter(UTCFormatter("%(asctime)sZ job_name=%(job_name)s status=%(status)s %(message)s"))
    logger = logging.getLogger("nightly_export")
    logger.setLevel(logging.INFO)
    logger.handlers.clear()
    logger.addHandler(handler)
    logger.propagate = False
    return logger


def resolve_target_date(value: str | None, now: datetime | None = None) -> date:
    if value:
        try:
            parsed = date.fromisoformat(value)
        except ValueError as error:
            raise ValueError("TARGET_DATE must use YYYY-MM-DD") from error
        if parsed.isoformat() != value:
            raise ValueError("TARGET_DATE must use YYYY-MM-DD")
        return parsed
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None or current.utcoffset() is None:
        raise ValueError("Current datetime must be timezone-aware")
    return current.astimezone(timezone.utc).date() - timedelta(days=1)


def export_telemetry(target_date: date, output_path: Path) -> bool:
    """Atomically export a UTC date slice if the destination does not exist."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    if output_path.exists():
        return False
    # The job-run worker URL is authorized locally for the full audit snapshot;
    # deployments may provide a dedicated read-only export URL instead.
    database_url = os.environ.get("JOB_RUNS_DATABASE_URL") or os.environ.get("TELEMETRY_READ_DATABASE_URL")
    if not database_url:
        raise RuntimeError("TELEMETRY_READ_DATABASE_URL or JOB_RUNS_DATABASE_URL is required for export")
    start = datetime.combine(target_date, datetime_time.min, tzinfo=timezone.utc)
    end = start + timedelta(days=1)
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", newline="", encoding="utf-8", dir=output_path.parent,
            prefix=f".{output_path.name}.", suffix=".tmp", delete=False,
        ) as temporary:
            temporary_path = Path(temporary.name)
            writer = csv.DictWriter(temporary, fieldnames=CSV_FIELDS, extrasaction="ignore")
            writer.writeheader()
            with psycopg.connect(database_url, connect_timeout=10) as connection:
                cursor = connection.execute(
                    """SELECT id, event_type, timestamp, service, tags, level, value, message
                       FROM public.telemetry_events
                       WHERE timestamp >= %s AND timestamp < %s
                       ORDER BY timestamp, id""",
                    (start, end),
                )
                for row in cursor:
                    writer.writerow(dict(zip(CSV_FIELDS, row, strict=True)))
            temporary.flush()
            os.fsync(temporary.fileno())
        os.replace(temporary_path, output_path)
        return True
    except Exception:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)
        raise


def trigger_pipeline() -> None:
    command = [sys.executable, "data/pipelines/pipeline.py", "--trigger-source", "schedule"]
    result = subprocess.run(command, cwd=REPOSITORY_ROOT, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        detail = result.stderr.strip() or result.stdout.strip() or f"exit code {result.returncode}"
        raise RuntimeError(f"Pipeline subprocess failed: {detail}")


def run(
    target_date: date,
    *,
    export: Callable[[date, Path], bool] | None = None,
    pipeline: Callable[[], None] | None = None,
) -> int:
    logger = _configure_logging()
    export_step = export or export_telemetry
    pipeline_step = pipeline or trigger_pipeline
    extra = {"job_name": JOB_NAME, "status": "pending"}
    job_run_id: int | None = None
    try:
        if job_runner.has_processing_lock(JOB_NAME):
            logger.info("cancelled: processing lock exists", extra={**extra, "status": "processing"})
            return 0
        if job_runner.has_completed_for_date(JOB_NAME, target_date):
            logger.info("skipped duplicate target_date=%s", target_date, extra={**extra, "status": "completed"})
            return 0

        job_run_id, status = job_runner.create_job_run(JOB_NAME, target_date)
        extra["status"] = status
        logger.info("run created target_date=%s", target_date, extra=extra)
        if status != "pending":
            logger.info("cancelled: run is no longer pending", extra={**extra, "status": status})
            return 0
        if not job_runner.mark_processing(job_run_id):
            logger.info("cancelled: processing transition lost", extra={**extra, "status": "processing"})
            return 0
        extra["status"] = "processing"
        logger.info("run started target_date=%s", target_date, extra=extra)

        csv_path = REPOSITORY_ROOT / "data" / "raw" / f"telemetry_{target_date.isoformat()}.csv"
        created = export_step(target_date, csv_path)
        logger.info("export %s path=%s", "created" if created else "preserved existing", csv_path, extra=extra)
        pipeline_step()
        if not job_runner.mark_completed(job_run_id):
            raise RuntimeError("Could not transition job run to completed")
        logger.info("run finished target_date=%s", target_date, extra={**extra, "status": "completed"})
        return 0
    except Exception as error:  # noqa: BLE001 - failures must never strand processing state
        if job_run_id is not None:
            try:
                job_runner.mark_failed(job_run_id, str(error))
            except Exception as status_error:  # noqa: BLE001 - preserve original failure logging
                logger.error("could not persist failed state: %s", status_error,
                             extra={**extra, "status": "failed"})
        logger.error("run failed: %s", error, extra={**extra, "status": "failed"})
        return 1


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Export yesterday's UTC telemetry snapshot and trigger the existing pipeline. "
            "Exit 0 for success, duplicate skip, or lock cancellation; exit 1 on failure. "
            "Set TARGET_DATE=YYYY-MM-DD to override the UTC-yesterday target."
        )
    )
    parser.parse_args()
    try:
        target_date = resolve_target_date(os.environ.get("TARGET_DATE"))
    except ValueError as error:
        _configure_logging().error("invalid target date: %s", error,
                                   extra={"job_name": JOB_NAME, "status": "failed"})
        return 1
    return run(target_date)


if __name__ == "__main__":
    raise SystemExit(main())