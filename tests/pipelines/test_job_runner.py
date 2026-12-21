from __future__ import annotations

from datetime import date
from unittest.mock import MagicMock, patch

from services import job_runner


def _connection(row: tuple | None) -> MagicMock:
    connection = MagicMock()
    connection.__enter__.return_value = connection
    connection.execute.return_value.fetchone.return_value = row
    return connection


def test_create_job_run_uses_parameterized_insert() -> None:
    connection = _connection((12, "pending"))
    with patch.object(job_runner, "_connect", return_value=connection):
        assert job_runner.create_job_run("nightly_export", date(2026, 1, 2)) == (12, "pending")
    query, params = connection.execute.call_args.args
    assert "ON CONFLICT (job_name, target_date) DO NOTHING" in query
    assert params == ("nightly_export", date(2026, 1, 2))


def test_create_job_run_fetches_existing_unique_row() -> None:
    connection = MagicMock()
    connection.__enter__.return_value = connection
    first_result = MagicMock()
    first_result.fetchone.return_value = None
    second_result = MagicMock()
    second_result.fetchone.return_value = (13, "failed")
    connection.execute.side_effect = [first_result, second_result]
    with patch.object(job_runner, "_connect", return_value=connection):
        assert job_runner.create_job_run("nightly_export", date(2026, 1, 2)) == (13, "failed")
    assert connection.execute.call_count == 2
    assert connection.execute.call_args.args[1] == ("nightly_export", date(2026, 1, 2))


def test_mark_processing_only_transitions_pending_rows() -> None:
    connection = _connection((12,))
    with patch.object(job_runner, "_connect", return_value=connection):
        assert job_runner.mark_processing(12) is True
    query, params = connection.execute.call_args.args
    assert "candidate.status = 'pending'" in query
    assert "active.status = 'processing'" in query
    assert params == (12,)


def test_mark_completed_requires_processing_row() -> None:
    connection = _connection(None)
    with patch.object(job_runner, "_connect", return_value=connection):
        assert job_runner.mark_completed(12) is False
    query, params = connection.execute.call_args.args
    assert "status = 'completed'" in query
    assert "status = 'processing'" in query
    assert params == (12,)


def test_mark_failed_bounds_message_and_is_parameterized() -> None:
    connection = _connection((12,))
    message = "e" * (job_runner.MAX_ERROR_MESSAGE_LENGTH + 10)
    with patch.object(job_runner, "_connect", return_value=connection):
        assert job_runner.mark_failed(12, message) is True
    query, params = connection.execute.call_args.args
    assert "error_message = %s" in query
    assert params == (message[: job_runner.MAX_ERROR_MESSAGE_LENGTH], 12)


def test_lock_and_completion_queries_are_parameterized() -> None:
    connection = MagicMock()
    connection.__enter__.return_value = connection
    first_result = MagicMock()
    first_result.fetchone.return_value = (True,)
    second_result = MagicMock()
    second_result.fetchone.return_value = (True,)
    connection.execute.side_effect = [first_result, second_result]
    with patch.object(job_runner, "_connect", return_value=connection):
        assert job_runner.has_processing_lock("nightly_export") is True
        assert job_runner.has_completed_for_date("nightly_export", date(2026, 1, 2)) is True
    assert connection.execute.call_args_list[0].args[1] == ("nightly_export",)
    assert connection.execute.call_args_list[1].args[1] == ("nightly_export", date(2026, 1, 2))
