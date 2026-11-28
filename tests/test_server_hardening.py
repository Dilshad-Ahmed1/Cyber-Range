import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from communication.audit import SecurityAuditLog, SecurityEvent
from server.live_server import (
    MAX_STOP_S,
    StartTrialRequest,
    app,
    resolve_fmu_path,
    session,
)


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.delenv("CYBER_RANGE_API_TOKEN", raising=False)
    return TestClient(app)


def test_mutating_endpoints_require_bearer_token_when_configured(client, monkeypatch):
    monkeypatch.setenv("CYBER_RANGE_API_TOKEN", "unit-test-token")

    assert client.post("/trials/stop").status_code == 401
    accepted = client.post(
        "/trials/stop",
        headers={"Authorization": "Bearer unit-test-token"},
    )
    assert accepted.status_code == 200


def test_auth_is_optional_on_loopback_when_token_unset(client):
    response = client.post("/trials/stop")

    assert response.status_code == 200
    assert client.get("/health").json()["auth_required"] is False


def test_health_reports_auth_requirement_without_leaking_token(client, monkeypatch):
    monkeypatch.setenv("CYBER_RANGE_API_TOKEN", "unit-test-token")

    payload = client.get("/health").json()

    assert payload["auth_required"] is True
    assert "unit-test-token" not in json.dumps(payload)


def test_websocket_rejects_missing_token_and_accepts_valid_token(client, monkeypatch):
    from starlette.websockets import WebSocketDisconnect

    monkeypatch.setenv("CYBER_RANGE_API_TOKEN", "websocket-test-token")
    session.latest_state = None

    with pytest.raises(WebSocketDisconnect) as error:
        with client.websocket_connect("/ws"):
            pass
    assert error.value.code == 1008

    with client.websocket_connect("/ws?token=websocket-test-token"):
        pass


def test_health_does_not_leak_audit_details(client):
    session.audit.record(
        SecurityEvent(
            category="command",
            decision="deny",
            rule="replay",
            detail="unit-test-detail",
        )
    )
    try:
        security = client.get("/health").json()["security"]
        assert security["denied"] >= 1
        assert "recent_events" not in security
        assert "last_event" not in security
    finally:
        session.audit = SecurityAuditLog()


def test_health_does_not_expose_detection_metrics_or_fail_safe(client):
    session.detection_summary = {"samples": 10, "true_positive": 4, "recall": 0.8}
    session.security_stop = {"reason": "unit-test-boundary-detail"}
    try:
        payload = client.get("/health").json()
        assert "detection" not in payload
        assert "fail_safe" not in payload["security"]
        serialized = json.dumps(payload)
        assert "true_positive" not in serialized
        assert "unit-test-boundary-detail" not in serialized
    finally:
        session.detection_summary = None
        session.security_stop = None


def test_detection_metrics_require_the_control_token(client, monkeypatch):
    monkeypatch.setenv("CYBER_RANGE_API_TOKEN", "metrics-test-token")
    session.detection_summary = {"samples": 10, "true_positive": 4, "recall": 0.8}
    try:
        assert client.get("/trials/detection").status_code == 401
        response = client.get(
            "/trials/detection",
            headers={"Authorization": "Bearer metrics-test-token"},
        )
        assert response.status_code == 200
        assert response.json()["detection"]["samples"] == 10
        assert response.headers["Cache-Control"] == "no-store"
    finally:
        session.detection_summary = None


def test_security_headers_are_added(client):
    response = client.get("/health")

    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["X-Frame-Options"] == "DENY"
    assert response.headers["Referrer-Policy"] == "no-referrer"
    assert "frame-ancestors 'none'" in response.headers["Content-Security-Policy"]
    assert response.headers["Cache-Control"] == "no-store"


def test_fmu_path_must_stay_inside_models_directory():
    resolved = resolve_fmu_path("models/InductionMotorDigitalTwin18kW.fmu")
    assert resolved.is_absolute()
    assert resolved.parent == (Path.cwd() / "models").resolve()

    for hostile in (
        "/etc/passwd",
        "../outside.fmu",
        "models/../outside.fmu",
        "models/not_an_fmu.txt",
    ):
        with pytest.raises(ValueError):
            resolve_fmu_path(hostile)


def test_start_request_enforces_bounds_and_identifiers():
    valid = StartTrialRequest()
    assert valid.step_s == 0.5
    assert valid.trial_id is None

    with pytest.raises(ValidationError):
        StartTrialRequest(trial_id="trial-not-uuid")
    with pytest.raises(ValidationError):
        StartTrialRequest(step_s=0.0)
    with pytest.raises(ValidationError):
        StartTrialRequest(step_s=10.0)
    with pytest.raises(ValidationError):
        StartTrialRequest(stop_s=MAX_STOP_S + 1.0)
    with pytest.raises(ValidationError):
        StartTrialRequest(cyber_magnitude=float("nan"))


def test_start_request_normalizes_uuid_trial_id():
    request = StartTrialRequest(
        trial_id="6f1a2f7e-3f1f-4a5d-9b0f-1d2c3b4a5e6f"
    )

    assert request.trial_id == "6f1a2f7e-3f1f-4a5d-9b0f-1d2c3b4a5e6f"


def test_human_study_response_endpoint_is_not_part_of_the_cyber_api(client):
    assert client.post("/respond").status_code == 404
