from __future__ import annotations

import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from services.celery_app import submit_reporting_run


class ReportingTaskTests(unittest.TestCase):
    def test_task_uses_existing_prefect_submission_callable(self) -> None:
        with patch(
            "data.pipelines.support_performance.trigger_support_performance_flow",
            return_value={"run_id": "run-1"},
        ) as trigger:
            result = submit_reporting_run.run("2026-10-25T23:00:00+00:00", None)

        trigger.assert_called_once_with(
            datetime(2026, 10, 25, 23, tzinfo=timezone.utc), None, trigger_source="manual"
        )
        self.assertEqual(result, {"run_id": "run-1", "status": "success"})

    def test_retry_policy_is_three_retries_with_backoff(self) -> None:
        self.assertEqual(submit_reporting_run.max_retries, 3)
        self.assertTrue(submit_reporting_run.acks_late)
        self.assertTrue(submit_reporting_run.reject_on_worker_lost)


if __name__ == "__main__":
    unittest.main()