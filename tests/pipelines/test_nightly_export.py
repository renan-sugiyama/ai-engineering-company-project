from __future__ import annotations

import csv
from datetime import date, datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from scripts import nightly_export


def test_target_date_defaults_to_previous_utc_day() -> None:
    now = datetime(2026, 12, 21, 0, 30, tzinfo=timezone.utc)
    assert nightly_export.resolve_target_date(None, now) == date(2026, 12, 20)


def test_target_date_override_is_validated() -> None:
    assert nightly_export.resolve_target_date("2026-01-09") == date(2026, 1, 9)
    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        nightly_export.resolve_target_date("2026-1-9")


def test_lock_cancellation_creates_no_run_or_side_effects() -> None:
    with (
        patch.object(nightly_export.job_runner, "has_processing_lock", return_value=True),
        patch.object(nightly_export.job_runner, "has_completed_for_date") as completed,
        patch.object(nightly_export.job_runner, "create_job_run") as create,
        patch.object(nightly_export, "export_telemetry") as export,
        patch.object(nightly_export, "trigger_pipeline") as pipeline,
    ):
        assert nightly_export.run(date(2026, 1, 1)) == 0
    completed.assert_not_called()
    create.assert_not_called()
    export.assert_not_called()
    pipeline.assert_not_called()


def test_completed_date_skips_all_work() -> None:
    with (
        patch.object(nightly_export.job_runner, "has_processing_lock", return_value=False),
        patch.object(nightly_export.job_runner, "has_completed_for_date", return_value=True),
        patch.object(nightly_export.job_runner, "create_job_run") as create,
        patch.object(nightly_export, "export_telemetry") as export,
        patch.object(nightly_export, "trigger_pipeline") as pipeline,
    ):
        assert nightly_export.run(date(2026, 1, 1)) == 0
    create.assert_not_called()
    export.assert_not_called()
    pipeline.assert_not_called()


def test_state_order_processing_export_pipeline_completed() -> None:
    events: list[str] = []
    with (
        patch.object(nightly_export.job_runner, "has_processing_lock", return_value=False),
        patch.object(nightly_export.job_runner, "has_completed_for_date", return_value=False),
        patch.object(nightly_export.job_runner, "create_job_run", side_effect=lambda *_: (7, "pending")),
        patch.object(nightly_export.job_runner, "mark_processing", side_effect=lambda _: events.append("processing") or True),
        patch.object(nightly_export, "export_telemetry", side_effect=lambda *_: events.append("export") or True),
        patch.object(nightly_export, "trigger_pipeline", side_effect=lambda: events.append("pipeline")),
        patch.object(nightly_export.job_runner, "mark_completed", side_effect=lambda _: events.append("completed") or True),
    ):
        assert nightly_export.run(date(2026, 1, 1)) == 0
    assert events == ["processing", "export", "pipeline", "completed"]


def test_pipeline_failure_marks_run_failed() -> None:
    with (
        patch.object(nightly_export.job_runner, "has_processing_lock", return_value=False),
        patch.object(nightly_export.job_runner, "has_completed_for_date", return_value=False),
        patch.object(nightly_export.job_runner, "create_job_run", return_value=(7, "pending")),
        patch.object(nightly_export.job_runner, "mark_processing", return_value=True),
        patch.object(nightly_export, "export_telemetry", return_value=True),
        patch.object(nightly_export, "trigger_pipeline", side_effect=RuntimeError("pipeline failed")),
        patch.object(nightly_export.job_runner, "mark_failed") as mark_failed,
        patch.object(nightly_export.job_runner, "mark_completed") as mark_completed,
    ):
        assert nightly_export.run(date(2026, 1, 1)) == 1
    mark_failed.assert_called_once_with(7, "pipeline failed")
    mark_completed.assert_not_called()


def test_export_writes_utc_slice_and_csv_content(tmp_path: Path) -> None:
    cursor = MagicMock()
    cursor.__iter__.return_value = iter([(1, "test", "2026-01-01T00:00:00+00:00", "svc", "{}", "info", 1.5, "ok")])
    connection = MagicMock()
    connection.execute.return_value = cursor
    target = tmp_path / "telemetry_2026-01-01.csv"
    with patch.object(nightly_export.psycopg, "connect") as connect:
        connect.return_value.__enter__.return_value = connection
        with patch.dict("os.environ", {"JOB_RUNS_DATABASE_URL": "postgresql://local"}):
            assert nightly_export.export_telemetry(date(2026, 1, 1), target) is True
    params = connection.execute.call_args.args[1]
    assert params[0] == datetime(2026, 1, 1, tzinfo=timezone.utc)
    assert params[1] == datetime(2026, 1, 2, tzinfo=timezone.utc)
    assert "value, message" in connection.execute.call_args.args[0]
    assert connect.call_args.args[0] == "postgresql://local"
    with target.open(newline="", encoding="utf-8") as stream:
        rows = list(csv.DictReader(stream))
    assert rows[0]["id"] == "1"
    assert rows[0]["message"] == "ok"


def test_existing_csv_is_not_rewritten(tmp_path: Path) -> None:
    target = tmp_path / "existing.csv"
    target.write_text("preserve", encoding="utf-8")
    assert nightly_export.export_telemetry(date(2026, 1, 1), target) is False
    assert target.read_text(encoding="utf-8") == "preserve"


def test_pipeline_uses_expected_subprocess_contract() -> None:
    result = MagicMock(returncode=0, stdout="ok", stderr="")
    with patch.object(nightly_export.subprocess, "run", return_value=result) as run:
        nightly_export.trigger_pipeline()
    args = run.call_args.args[0]
    assert args[1:] == ["data/pipelines/pipeline.py", "--trigger-source", "schedule"]
    assert run.call_args.kwargs["cwd"] == nightly_export.REPOSITORY_ROOT
    assert run.call_args.kwargs["capture_output"] is True


def test_nonzero_pipeline_exit_is_failure() -> None:
    with patch.object(nightly_export.subprocess, "run", return_value=MagicMock(returncode=1, stderr="failed", stdout="")):
        with pytest.raises(RuntimeError, match="failed"):
            nightly_export.trigger_pipeline()
