import json
from pathlib import Path

import pytest

from communication.audit import SecurityAuditLog, SecurityEvent
from communication.interface import PlantCommunication
from communication.security import (
    CommandSecurityError,
    CommandSecurityPolicy,
    decode_signing_key,
    sign_command,
)
from communication.simulated import SimulatedCommunication
from plant.interface import ControlCommand, PlantInterface, PlantState
from server.live_server import LiveSession, _safe_filename, build_security_context
from server.twin_pipeline import TwinPipeline


class AdvancingPlant(PlantInterface):
    def __init__(self, start_s: float = 0.0) -> None:
        self.current_time_s = start_s
        self.commands: list[ControlCommand] = []

    def start(self):
        return self.read_state()

    def stop(self):
        pass

    def reset(self):
        pass

    def read_state(self):
        return PlantState(
            self.current_time_s, 1462.5, 90.0, 32.85, 400.0, 20000.0, 120.8,
            frame_temperature_C=78.0, shaft_power_W=18500.0,
            motor_torque_Nm=123.0, motor_status="running",
        )

    def send_command(self, command):
        self.commands.append(command)

    def step(self, step_s):
        self.current_time_s += step_s
        return self.read_state()


MEASUREMENT = {
    "timestamp_s": 0.0,
    "T_sensor_C": 90.0,
    "T_frame_C": 78.0,
    "T_ambient_C": 20.0,
    "P_electrical_W": 20000.0,
    "P_shaft_W": 18500.0,
    "P_loss_total_W": 1500.0,
    "I_rms_A": 32.85,
    "speed_rpm": 1462.5,
    "omega_rad_s": 1462.5 * 2.0 * 3.141592653589793 / 60.0,
    "torque_load_Nm": 120.8,
    "torque_motor_Nm": 123.0,
    "line_voltage_rms_V": 400.0,
    "supply_frequency_Hz": 50.0,
    "power_factor": 0.898,
    "voltage_unbalance_percent": 0.0,
    "current_pu": 1.0,
    "load_torque_pu": 1.0,
    "vibration_mm_s_out": 0.0,
    "mechanical_unbalance_supported": 0.0,
}


def _signed_command(key: bytes, **overrides) -> ControlCommand:
    base = ControlCommand(timestamp_s=1.0, command_id="cmd-1", **overrides)
    return ControlCommand(
        **{**base.__dict__, "signature": sign_command(base, key)}
    )


def test_audit_log_records_decisions_and_writes_jsonl(tmp_path: Path):
    sink = tmp_path / "nested" / "events.jsonl"
    audit = SecurityAuditLog(sink_path=sink)
    audit.record(
        SecurityEvent(category="command", decision="allow", rule="policy", detail="ok")
    )
    audit.record_policy_failure(
        category="command",
        error=CommandSecurityError("replayed command rejected"),
    )

    lines = sink.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    assert json.loads(lines[1])["rule"] == "replay"
    assert audit.summary()["denied"] == 1
    assert audit.recent(limit=1)[0]["decision"] == "deny"


def test_audit_log_is_bounded():
    audit = SecurityAuditLog(max_events=3)
    for index in range(10):
        audit.record(
            SecurityEvent(
                category="command", decision="deny", rule="policy", detail=str(index)
            )
        )

    assert len(audit.recent(limit=100)) == 3
    assert audit.summary()["total"] == 10
    assert audit.recent(limit=1)[0]["detail"] == "9"


def test_transport_records_rejected_command_with_reason():
    audit = SecurityAuditLog()
    transport = PlantCommunication(AdvancingPlant(), audit_log=audit)

    with pytest.raises(CommandSecurityError):
        transport.send_command(ControlCommand(source="attacker", command_id="bad"))

    summary = audit.summary()
    assert summary["denied"] == 1
    assert summary["last_event"]["rule"] == "untrusted_source"
    assert summary["last_event"]["category"] == "command"
    assert summary["last_event"]["fingerprint"]


def test_transport_records_telemetry_rejection():
    class StalePlant(AdvancingPlant):
        def read_state(self):
            return PlantState(1.0, 1460.0, 500.0, 10.0, 400.0, 6000.0, 35.0)

    audit = SecurityAuditLog()
    transport = PlantCommunication(StalePlant(), audit_log=audit)

    with pytest.raises(CommandSecurityError, match="temperature"):
        transport.read_state()

    assert audit.summary()["last_event"]["category"] == "telemetry"
    assert audit.summary()["last_event"]["rule"] == "plausibility"


def test_signed_pipeline_commands_pass_verified_transport():
    key = b"0123456789abcdef0123456789abcdef"
    pipeline = TwinPipeline(controller_name="constrained", signing_key=key)
    pipeline.reset(dict(MEASUREMENT))
    policy = CommandSecurityPolicy(signing_key=key, require_signature=True)
    audit = SecurityAuditLog()
    transport = SimulatedCommunication(
        AdvancingPlant(),
        security_policy=policy,
        audit_log=audit,
    )

    command = pipeline.tick(dict(MEASUREMENT), ControlCommand(), 0.5).command
    transport.send_command(command)

    assert command.signature
    assert audit.summary()["denied"] == 0
    assert audit.summary()["last_event"]["decision"] == "allow"


def test_tampered_signed_pipeline_command_is_rejected():
    key = b"0123456789abcdef0123456789abcdef"
    pipeline = TwinPipeline(controller_name="constrained", signing_key=key)
    pipeline.reset(dict(MEASUREMENT))
    policy = CommandSecurityPolicy(signing_key=key, require_signature=True)

    command = pipeline.tick(dict(MEASUREMENT), ControlCommand(), 0.5).command
    tampered = ControlCommand(**{**command.__dict__, "load_torque_pu": 0.1})

    with pytest.raises(CommandSecurityError, match="signature"):
        policy.validate(tampered)


def test_decode_signing_key_accepts_base64_and_hex():
    raw = b"0123456789abcdef"
    import base64

    assert decode_signing_key(base64.b64encode(raw).decode()) == raw
    assert decode_signing_key(raw.hex()) == raw
    assert decode_signing_key("hex:" + raw.hex()) == raw
    assert decode_signing_key("base64:" + base64.b64encode(raw).decode()) == raw
    with pytest.raises(CommandSecurityError, match="16 bytes"):
        decode_signing_key("6162")
    with pytest.raises(CommandSecurityError, match="base64 or hex"):
        decode_signing_key("not a key!")


def test_policy_from_env_requires_key_when_signing_enabled(monkeypatch):
    monkeypatch.setenv("CYBER_RANGE_REQUIRE_SIGNATURE", "true")
    monkeypatch.delenv("CYBER_RANGE_COMMAND_SIGNING_KEY", raising=False)
    with pytest.raises(CommandSecurityError, match="no command signing key"):
        CommandSecurityPolicy.from_env()

    monkeypatch.setenv("CYBER_RANGE_COMMAND_SIGNING_KEY", b"0123456789abcdef".hex())
    policy = CommandSecurityPolicy.from_env()
    assert policy.require_signature is True
    assert policy.signing_key == b"0123456789abcdef"


def test_seen_command_ids_survive_policy_restart(tmp_path: Path):
    state_path = tmp_path / "command_ids.json"
    command = ControlCommand(timestamp_s=1.0, command_id="cmd-1")
    CommandSecurityPolicy(seen_ids_path=state_path).validate(command)

    restarted = CommandSecurityPolicy(seen_ids_path=state_path)
    with pytest.raises(CommandSecurityError, match="replayed"):
        restarted.validate(command)


def test_wall_clock_staleness_is_optional():
    policy = CommandSecurityPolicy(max_command_age_s=5.0, clock=lambda: 100.0)
    policy.validate(ControlCommand(timestamp_s=99.0, command_id="fresh"))

    with pytest.raises(CommandSecurityError, match="stale"):
        policy.validate(ControlCommand(timestamp_s=10.0, command_id="old"))
    with pytest.raises(CommandSecurityError, match="future"):
        policy.validate(ControlCommand(timestamp_s=200.0, command_id="future"))


def test_security_snapshot_reports_blocked_and_fail_safe():
    session = LiveSession()
    assert session.security_snapshot()["status"] == "ok"

    session.audit.record(
        SecurityEvent(category="command", decision="deny", rule="replay", detail="x")
    )
    assert session.security_snapshot()["status"] == "blocked"

    session.plant = AdvancingPlant()
    session.communication = SimulatedCommunication(session.plant)
    session.trial_id = "trial-1"
    session._fail_safe("policy failure")

    snapshot = session.security_snapshot()
    assert snapshot["status"] == "fail_safe"
    assert snapshot["fail_safe"]["reason"] == "policy failure"
    assert snapshot["denied"] == 1


def test_retained_states_are_pruned():
    session = LiveSession()
    session.max_retained_states = 5
    session.states = {tick: {"tick": tick} for tick in range(10)}

    session._prune_states()

    assert sorted(session.states) == [5, 6, 7, 8, 9]


def test_client_supplied_trial_id_cannot_escape_results_dir():
    assert _safe_filename("../../etc/passwd") == "etc_passwd"
    assert _safe_filename("..") == "trial"
    assert len(_safe_filename("a" * 200)) == 64


def test_security_context_refuses_unsigned_mode_without_key(tmp_path, monkeypatch):
    monkeypatch.delenv("CYBER_RANGE_COMMAND_SIGNING_KEY", raising=False)
    config = {
        "security": {
            "require_signature": True,
            "audit_dir": str(tmp_path / "security"),
        }
    }

    with pytest.raises(ValueError, match="CYBER_RANGE_COMMAND_SIGNING_KEY"):
        build_security_context(config, "trial-1")


def test_security_context_builds_signed_policy_and_audit_sink(tmp_path, monkeypatch):
    key = b"0123456789abcdef0123456789abcdef"
    monkeypatch.setenv("CYBER_RANGE_COMMAND_SIGNING_KEY", key.hex())
    config = {
        "security": {
            "require_signature": True,
            "audit_dir": str(tmp_path / "security"),
            "max_retained_events": 42,
        }
    }

    audit, policy, signing_key = build_security_context(
        config, "../../trial/1"
    )

    assert signing_key == key
    assert policy.require_signature is True
    assert policy.signing_key == key
    assert audit.max_events == 42
    assert audit.sink_path is not None
    assert audit.sink_path.parent == tmp_path / "security"
    assert "/" not in audit.sink_path.name
    assert policy.seen_ids_path == tmp_path / "security" / "command_ids.json"
