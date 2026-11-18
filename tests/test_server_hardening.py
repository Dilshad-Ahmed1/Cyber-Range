import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from integration.basyx_bridge import BaSyxBridge
from communication.audit import SecurityAuditLog, SecurityEvent
from server.live_server import (
    MAX_STOP_S,
    StartTrialRequest,
    app,
    resolve_fmu_path,
    session,
)

CONFIG_PATH = Path(__file__).parents[1] / "config" / "motor_aas_definition.json"


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.delenv("CYBER_RANGE_API_TOKEN", raising=False)
    return TestClient(app)


def test_mutating_endpoints_require_bearer_token_when_configured(client, monkeypatch):
    monkeypatch.setenv("CYBER_RANGE_API_TOKEN", "s3cret-token")

    assert client.post("/trials/stop").status_code == 401
    assert (
        client.post(
            "/trials/stop",
            headers={"Authorization": "Bearer wrong"},
        ).status_code
        == 401
    )
    accepted = client.post(
        "/trials/stop",
        headers={"Authorization": "Bearer s3cret-token"},
    )
    assert accepted.status_code == 200


def test_auth_is_optional_on_loopback_when_token_unset(client):
    response = client.post("/trials/stop")

    assert response.status_code == 200
    assert client.get("/health").json()["auth_required"] is False


def test_health_reports_auth_requirement(client, monkeypatch):
    monkeypatch.setenv("CYBER_RANGE_API_TOKEN", "token")

    payload = client.get("/health").json()

    assert payload["auth_required"] is True
    assert "token" not in json.dumps(payload)


def test_websocket_rejects_missing_token_and_accepts_valid_token(client, monkeypatch):
    from starlette.websockets import WebSocketDisconnect

    monkeypatch.setenv("CYBER_RANGE_API_TOKEN", "ws-token")
    session.latest_state = None

    with pytest.raises(WebSocketDisconnect) as error:
        with client.websocket_connect("/ws"):
            pass
    assert error.value.code == 1008

    with client.websocket_connect("/ws?token=ws-token"):
        pass


def test_health_does_not_leak_audit_details(client):
    session.audit.record(
        SecurityEvent(
            category="command",
            decision="deny",
            rule="replay",
            detail="fingerprint=abc",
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
    session.detection_summary = {
        "samples": 10,
        "true_positive": 4,
        "false_positive": 1,
        "recall": 0.8,
    }
    session.security_stop = {"reason": "sensitive boundary detail"}
    try:
        payload = client.get("/health").json()
        assert "detection" not in payload
        assert "fail_safe" not in payload["security"]
        serialized = json.dumps(payload)
        assert "true_positive" not in serialized
        assert "sensitive boundary detail" not in serialized
    finally:
        session.detection_summary = None
        session.security_stop = None


def test_detection_metrics_require_the_control_token(client, monkeypatch):
    monkeypatch.setenv("CYBER_RANGE_API_TOKEN", "research-token")
    session.detection_summary = {
        "samples": 10,
        "true_positive": 4,
        "false_positive": 1,
        "recall": 0.8,
    }
    try:
        assert client.get("/trials/detection").status_code == 401
        response = client.get(
            "/trials/detection",
            headers={"Authorization": "Bearer research-token"},
        )
        assert response.status_code == 200
        payload = response.json()
        assert payload["detection"]["samples"] == 10
        assert payload["detection"]["true_positive"] == 4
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
    valid = StartTrialRequest(participant_id="participant-001")
    assert valid.step_s == 0.5
    assert valid.trial_id is None

    with pytest.raises(ValidationError):
        StartTrialRequest(participant_id="bad id with spaces")
    with pytest.raises(ValidationError):
        StartTrialRequest(participant_id="p" * 65)
    with pytest.raises(ValidationError):
        StartTrialRequest(trial_id="trial-1")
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


def test_basyx_rejects_remote_plain_http_and_accepts_https():
    with pytest.raises(ValueError, match="plain http"):
        BaSyxBridge(
            host="http://192.0.2.10:8081",
            config_path=CONFIG_PATH,
            allowed_hosts={"192.0.2.10"},
        )

    bridge = BaSyxBridge(
        host="https://basyx.example.com",
        config_path=CONFIG_PATH,
        allowed_hosts={"basyx.example.com"},
        token="aas-token",
    )
    try:
        assert bridge.session.headers["Authorization"] == "Bearer aas-token"
        assert bridge.session.verify is True
    finally:
        bridge.close()


def test_basyx_rejects_credentials_in_url():
    with pytest.raises(ValueError, match="credentials"):
        BaSyxBridge(
            host="https://user:pass@basyx.example.com",
            config_path=CONFIG_PATH,
            allowed_hosts={"basyx.example.com"},
        )


def test_basyx_refuses_redirects(monkeypatch):
    bridge = BaSyxBridge(
        host="http://localhost:8081",
        config_path=CONFIG_PATH,
    )

    class RedirectResponse:
        is_redirect = True
        is_permanent_redirect = False

    monkeypatch.setattr(
        bridge.session,
        "request",
        lambda *args, **kwargs: RedirectResponse(),
    )
    try:
        with pytest.raises(RuntimeError, match="redirect"):
            bridge.health_check()
    finally:
        bridge.close()
