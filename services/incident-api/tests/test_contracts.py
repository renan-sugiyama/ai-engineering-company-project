from fastapi.testclient import TestClient

from app.main import TRANSITIONS, SEVERITIES, SLA_HOURS, app


def test_approved_workflow_and_sla_contract() -> None:
    assert TRANSITIONS["open"] == ("in_progress", "escalated")
    assert "open" in TRANSITIONS["in_progress"]
    assert TRANSITIONS["closed"] == ("reopened",)
    assert SEVERITIES == ("critical", "high", "medium", "low")
    assert SLA_HOURS == 24


def test_incident_manager_cors_preflight() -> None:
    client = TestClient(app)
    for origin in ("http://localhost:5174", "http://127.0.0.1:5174"):
        response = client.options(
            "/incidents",
            headers={"Origin": origin, "Access-Control-Request-Method": "GET"},
        )
        assert response.status_code == 200
        assert response.headers["access-control-allow-origin"] == origin


def test_canonical_status_lifecycle_route_is_available() -> None:
    client = TestClient(app)
    response = client.patch(
        "/api/incidents/00000000-0000-0000-0000-000000000000/status",
        headers={"X-Backoffice-User": "local-user"},
        json={"status": "in_progress", "reason": "Starting work"},
    )
    assert response.status_code == 404
    assert response.json()["detail"] == "Incident not found"