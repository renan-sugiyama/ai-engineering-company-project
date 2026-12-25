"""Celery application and asynchronous reporting task definitions."""
from __future__ import annotations

import logging
import os
import time
from datetime import datetime
from typing import Any

from celery import Celery

logger = logging.getLogger(__name__)


def _redis_url() -> str:
    return os.getenv("REDIS_URL", "redis://localhost:6379/0")


app = Celery("nexova", broker=_redis_url(), backend=_redis_url(), include=["services.celery_app"])
app.conf.update(
    task_serializer="json",
    result_serializer="json",
    accept_content=["json"],
    task_track_started=True,
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
    result_expires=86400,
    task_time_limit=900,
    task_soft_time_limit=840,
    broker_transport_options={"visibility_timeout": 1800},
)


@app.task(bind=True, name="reporting.submit_run", max_retries=3, acks_late=True, reject_on_worker_lost=True, soft_time_limit=840, time_limit=900)
def submit_reporting_run(self: Any, period_start: str | None, period_end: str | None) -> dict[str, Any]:
    """Submit an existing reporting deployment using only small scalar args."""
    started = time.monotonic()
    attempt = int(self.request.retries) + 1
    task_id = str(self.request.id)
    try:
        from data.pipelines.support_performance import trigger_support_performance_flow

        result = trigger_support_performance_flow(
            datetime.fromisoformat(period_start) if period_start else None,
            datetime.fromisoformat(period_end) if period_end else None,
            trigger_source="manual",
        )
        logger.info("task_id=%s attempt=%d status=success duration_seconds=%.3f", task_id, attempt, time.monotonic() - started)
        return {**result, "status": "success"}
    except Exception as error:
        duration = time.monotonic() - started
        if self.request.retries < self.max_retries:
            logger.exception("task_id=%s attempt=%d status=retrying duration_seconds=%.3f error=%s", task_id, attempt, duration, error)
            raise self.retry(exc=error, countdown=2 ** attempt)
        logger.exception("task_id=%s attempt=%d status=failure duration_seconds=%.3f error=%s", task_id, attempt, duration, error)
        try:
            from services.reporting.app.dlq import record_failure
            record_failure(task_id=task_id, attempt=attempt, error=str(error))
        except (OSError, RuntimeError, ValueError) as dlq_error:
            logger.error("task_id=%s DLQ persistence failed: %s", task_id, dlq_error, exc_info=True)
        raise
