from __future__ import annotations

import threading
import unittest
from datetime import datetime, timezone
from time import monotonic, sleep
from unittest.mock import MagicMock, patch

from fastapi import HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials
from fastapi.testclient import TestClient

from services.reporting.app.auth import authenticate_internal_user, require_reporting_operator
from services.reporting.app.asgi import app as reporting_host_app
from services.reporting.app.main import create_reporting_app

UTC = timezone.utc


def _authenticated_user(request: Request) -> dict[str, str]:
    user_id = request.headers.get("X-Backoffice-User")
    if not user_id:
        raise HTTPException(status_code=401, detail="Backoffice user is required")
    return {"id": user_id}


def _reporting_operator(request: Request) -> dict[str, str]:
    user_id = request.headers.get("X-Backoffice-User")
    if not user_id:
        raise HTTPException(status_code=401, detail="Backoffice user is required")
    if user_id != "reporting-operator":
        raise HTTPException(status_code=403, detail="Reporting operator role required")
    return {"id": user_id, "role": "reporting_operator"}


class ReportingApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.client = TestClient(
            create_reporting_app(
                authenticate_user=_authenticated_user,
                authorize_reporting_run=_reporting_operator,
            )
        )

    @patch("services.reporting.app.main.submit_reporting_run.apply_async")
    def test_run_endpoint_enqueues_and_returns_task_id(self, enqueue: MagicMock) -> None:
        enqueue.return_value.id = "task-123"
        response = self.client.post(
            "/reporting/runs",
            headers={"X-Backoffice-User": "reporting-operator"},
            json={},
        )
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.json(), {"task_id": "task-123"})
        enqueue.assert_called_once()

    @patch("services.reporting.app.main.submit_reporting_run.apply_async")
    def test_enqueue_response_is_under_200ms_with_slow_worker(self, enqueue: MagicMock) -> None:
        enqueue.return_value.id = "slow-task"
        worker_started = threading.Event()
        worker_finished = threading.Event()

        def delayed_worker():
            worker_started.set()
            sleep(0.25)
            worker_finished.set()
            return {"run_id": "too-slow"}

        def enqueue_background(*args, **kwargs):
            threading.Thread(target=delayed_worker, daemon=True).start()
            return MagicMock(id="slow-task")

        enqueue.side_effect = enqueue_background
        with patch("services.reporting.app.main.submit_reporting_run.apply_async", enqueue):
            started = monotonic()
            response = self.client.post(
                "/reporting/runs",
                headers={"X-Backoffice-User": "reporting-operator"},
                json={},
            )
            elapsed = monotonic() - started

        self.assertEqual(response.status_code, 202)
        self.assertTrue(worker_started.wait(timeout=0.1))
        self.assertLess(elapsed, 0.2)
        enqueue.assert_called_once()
        self.assertFalse(worker_finished.is_set())

    @patch("services.reporting.app.main.get_reporting_periods")
    @patch("services.reporting.app.main.submit_reporting_run.apply_async")
    def test_run_validates_period_then_enqueues_without_inline_execution(
        self, enqueue: MagicMock, validate_period: MagicMock
    ) -> None:
        enqueue.return_value.id = "task-slow"
        validate_period.return_value = []
        response = self.client.post(
            "/reporting/runs",
            headers={"X-Backoffice-User": "reporting-operator"},
            json={
                "period_start": "2026-10-25T23:00:00Z",
                "period_end": "2026-11-01T23:00:00Z",
            },
        )
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.json(), {"task_id": "task-slow"})
        validate_period.assert_called_once()
        enqueue.assert_called_once_with(args=(
            "2026-10-25T23:00:00+00:00", "2026-11-01T23:00:00+00:00"
        ))

    def test_run_rejects_invalid_period_before_enqueue(self) -> None:
        with patch("services.reporting.app.main.submit_reporting_run.apply_async") as enqueue:
            response = self.client.post(
                "/reporting/runs",
                headers={"X-Backoffice-User": "reporting-operator"},
                json={"period_start": "not-a-date"},
            )
        self.assertEqual(response.status_code, 422)
        enqueue.assert_not_called()

    @patch("services.reporting.app.main.submit_reporting_run.apply_async")
    def test_run_rejects_unauthorized_user_without_enqueue(self, enqueue: MagicMock) -> None:
        response = self.client.post(
            "/reporting/runs", headers={"X-Backoffice-User": "support-user"}, json={}
        )
        self.assertEqual(response.status_code, 403)
        enqueue.assert_not_called()

    @patch("services.reporting.app.main.celery_app.AsyncResult")
    def test_unknown_task_id_is_pending_and_requires_auth(self, async_result: MagicMock) -> None:
        async_result.return_value.state = "PENDING"
        unauthorized = self.client.get("/tasks/unknown-task")
        response = self.client.get(
            "/tasks/unknown-task", headers={"X-Backoffice-User": "viewer"}
        )
        self.assertEqual(unauthorized.status_code, 401)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"task_id": "unknown-task", "status": "pending"})

    @patch("services.reporting.app.main.celery_app.AsyncResult")
    def test_task_status_normalizes_started_retry_failure_and_hides_details(self, async_result: MagicMock) -> None:
        for celery_state, expected in (("STARTED", "started"), ("RETRY", "pending"), ("FAILURE", "failure")):
            async_result.return_value.state = celery_state
            async_result.return_value.result = RuntimeError("private stack detail")
            response = self.client.get("/tasks/task-x", headers={"X-Backoffice-User": "viewer"})
            self.assertEqual(response.json()["status"], expected)
            if celery_state == "FAILURE":
                self.assertEqual(response.json()["result"], {"message": "Task failed"})
                self.assertNotIn("private stack detail", response.text)

    @patch("services.reporting.app.main.celery_app.AsyncResult")
    def test_task_status_returns_success_result(self, async_result: MagicMock) -> None:
        async_result.return_value.state = "SUCCESS"
        async_result.return_value.result = {"status": "success", "run_id": "run-1"}
        response = self.client.get(
            "/tasks/task-123", headers={"X-Backoffice-User": "viewer"}
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {
            "task_id": "task-123",
            "status": "success",
            "result": {"status": "success", "run_id": "run-1"},
        })

    @patch("services.reporting.app.main.get_latest_run_status")
    def test_status_requires_auth_and_returns_run_metadata(self, get_status) -> None:
        get_status.return_value = {
            "status": "Completed",
            "run_id": "run-1",
            "started_at": "2026-11-02T05:00:00+00:00",
            "ended_at": "2026-11-02T05:01:00+00:00",
            "records_processed": 12,
            "errors": None,
        }

        unauthorized = self.client.get("/reporting/status")
        response = self.client.get(
            "/reporting/status",
            headers={"X-Backoffice-User": "support-user"},
        )

        self.assertEqual(unauthorized.status_code, 401)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["records_processed"], 12)
        get_status.assert_called_once_with()

    @patch("services.reporting.app.main.query_support_performance_kpis")
    def test_kpi_route_forwards_period_and_queue_filter(self, query_kpis) -> None:
        query_kpis.return_value = {
            "period_start": "2026-10-25T23:00:00+00:00",
            "period_end": "2026-11-01T23:00:00+00:00",
            "period_timezone": "Europe/Madrid",
            "generated_at": "2026-11-02T05:00:00+00:00",
            "run_id": "run-1",
            "sla_attainment": {"numerator": 8, "denominator": 10, "rate_percent": 80, "status": "ok"},
            "average_resolution_time": {"sum_seconds": 3600, "sample_count": 1, "average_seconds": 3600, "average_hours": 1, "status": "ok"},
            "eligible_query_automation_resolution": {"numerator": 2, "denominator": 4, "rate_percent": 50, "status": "ok"},
            "queues": [{"queue_id": "billing", "open_ticket_count": 3}],
        }
        response = self.client.get(
            "/reporting/kpis",
            params={
                "period_start": "2026-10-25T23:00:00Z",
                "period_end": "2026-11-01T23:00:00Z",
                "queue_id": "billing",
            },
            headers={"X-Backoffice-User": "support-user"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["queues"][0]["queue_id"], "billing")
        self.assertNotIn("event_id", response.text)
        query_kpis.assert_called_once_with(
            datetime(2026, 10, 25, 23, tzinfo=UTC),
            datetime(2026, 11, 1, 23, tzinfo=UTC),
            "billing",
        )

    @patch("services.reporting.app.main.query_support_performance_kpis")
    def test_kpi_no_data_response_is_preserved_and_requires_auth(self, query_kpis) -> None:
        query_kpis.return_value = {
            "period_start": "2026-10-25T23:00:00+00:00",
            "period_end": "2026-11-01T23:00:00+00:00",
            "period_timezone": "Europe/Madrid",
            "generated_at": "2026-11-02T05:00:00+00:00",
            "run_id": "run-1",
            "sla_attainment": {
                "numerator": 0,
                "denominator": 0,
                "rate_percent": None,
                "status": "no_data",
            },
            "average_resolution_time": {
                "sum_seconds": 0,
                "sample_count": 0,
                "average_seconds": None,
                "average_hours": None,
                "status": "no_data",
            },
            "eligible_query_automation_resolution": {
                "numerator": 0,
                "denominator": 0,
                "rate_percent": None,
                "status": "no_data",
            },
            "queues": [],
        }

        unauthorized = self.client.get("/reporting/kpis")
        response = self.client.get(
            "/reporting/kpis",
            headers={"X-Backoffice-User": "support-user"},
        )

        self.assertEqual(unauthorized.status_code, 401)
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.json()["sla_attainment"]["rate_percent"])
        self.assertEqual(response.json()["sla_attainment"]["status"], "no_data")
        self.assertIsNone(
            response.json()["eligible_query_automation_resolution"]["rate_percent"]
        )
        self.assertEqual(response.json()["queues"], [])
        query_kpis.assert_called_once_with(None, None, None)

    @patch("services.reporting.app.main.submit_reporting_run.apply_async")
    def test_manual_trigger_requires_operator_and_returns_task_id(self, enqueue) -> None:
        enqueue.return_value.id = "task-1"
        body = {
            "period_start": "2026-10-25T23:00:00Z",
            "period_end": "2026-11-01T23:00:00Z",
        }

        forbidden = self.client.post(
            "/reporting/runs",
            json=body,
            headers={"X-Backoffice-User": "support-user"},
        )
        accepted = self.client.post(
            "/reporting/runs",
            json=body,
            headers={"X-Backoffice-User": "reporting-operator"},
        )

        self.assertEqual(forbidden.status_code, 403)
        self.assertEqual(accepted.status_code, 202)
        self.assertEqual(accepted.json(), {"task_id": "task-1"})
        enqueue.assert_called_once_with(args=(
            "2026-10-25T23:00:00+00:00", "2026-11-01T23:00:00+00:00"
        ))

    @patch("services.reporting.app.main.submit_reporting_run.apply_async")
    def test_enqueue_failure_maps_to_sanitized_503(self, enqueue) -> None:
        from celery.exceptions import CeleryError

        enqueue.side_effect = CeleryError("private broker details")
        response = self.client.post(
            "/reporting/runs",
            headers={"X-Backoffice-User": "reporting-operator"},
        )

        self.assertEqual(response.status_code, 503)
        self.assertNotIn("private deployment details", response.text)

    @patch("services.reporting.app.main.query_support_performance_kpis")
    def test_unpublished_period_maps_to_404(self, query_kpis) -> None:
        from data.pipelines.support_performance import ReportingPeriodNotPublished

        query_kpis.side_effect = ReportingPeriodNotPublished("private period details")
        response = self.client.get(
            "/reporting/kpis",
            headers={"X-Backoffice-User": "support-user"},
        )

        self.assertEqual(response.status_code, 404)
        self.assertNotIn("private period details", response.text)


class ReportingAuthTests(unittest.TestCase):
    @patch("services.reporting.app.auth.httpx.Client")
    def test_authentication_validates_bearer_session_with_auth_service(self, client_factory) -> None:
        client = MagicMock()
        client.__enter__.return_value = client
        client.post.return_value.status_code = 200
        client.post.return_value.json.return_value = {"userId": "support-user"}
        client_factory.return_value = client

        principal = authenticate_internal_user(
            HTTPAuthorizationCredentials(scheme="Bearer", credentials="session-token")
        )

        self.assertEqual(principal, {"userId": "support-user"})
        client_factory.assert_called_once_with(timeout=5.0, follow_redirects=False)
        client.post.assert_called_once_with(
            "http://127.0.0.1:8003/login",
            headers={"Authorization": "Bearer session-token"},
        )

    def test_missing_bearer_session_is_rejected(self) -> None:
        with self.assertRaises(HTTPException) as error:
            authenticate_internal_user(None)

        self.assertEqual(error.exception.status_code, 401)

    @patch.dict("os.environ", {"REPORTING_OPERATOR_USER_IDS": "operator-1,operator-2"})
    def test_operator_allowlist_requires_an_explicit_auth_service_user_id(self) -> None:
        self.assertEqual(
            require_reporting_operator({"userId": "operator-1"}),
            {"userId": "operator-1"},
        )
        with self.assertRaises(HTTPException) as error:
            require_reporting_operator({"userId": "support-user"})

        self.assertEqual(error.exception.status_code, 403)

    @patch.dict("os.environ", {"REPORTING_OPERATOR_USER_IDS": ""})
    def test_unconfigured_operator_allowlist_fails_closed(self) -> None:
        with self.assertRaises(HTTPException) as error:
            require_reporting_operator({"userId": "support-user"})

        self.assertEqual(error.exception.status_code, 503)

    @patch("services.reporting.app.main.query_support_performance_kpis")
    def test_asgi_kpi_route_uses_validated_auth_service_identity(self, query_kpis) -> None:
        reporting_host_app.dependency_overrides[authenticate_internal_user] = (
            lambda: {"userId": "support-user"}
        )
        query_kpis.return_value = {
            "period_timezone": "Europe/Madrid",
            "sla_attainment": {"numerator": 1, "denominator": 1, "rate_percent": 100.0},
        }
        try:
            response = TestClient(reporting_host_app).get(
                "/reporting/kpis",
                headers={"Authorization": "Bearer validated-session"},
            )
        finally:
            reporting_host_app.dependency_overrides.clear()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["sla_attainment"]["rate_percent"], 100.0)
        query_kpis.assert_called_once_with(None, None, None)