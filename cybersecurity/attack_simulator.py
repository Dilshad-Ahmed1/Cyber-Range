from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from plant.interface import ControlCommand, PlantState


class AttackKind(StrEnum):
    COMMAND_INJECTION = "command_injection"
    REPLAY = "replay"
    MITM_COMMAND_TAMPERING = "mitm_command_tampering"
    SENSOR_SPOOFING = "sensor_spoofing"
    STALE_TELEMETRY = "stale_telemetry"


@dataclass(frozen=True)
class AttackDefinition:
    kind: AttackKind
    target: str
    prevention: str
    detection: str
    mitre_ics: tuple[str, ...] = ()


ATTACK_CATALOG = (
    AttackDefinition(AttackKind.COMMAND_INJECTION, "actuator command", "source allowlist and actuator bounds", "rejected command audit", ("T0855", "T0836")),
    AttackDefinition(AttackKind.REPLAY, "command or telemetry frame", "monotonic timestamps and unique IDs", "freshness failure", ("T0830", "T0856")),
    AttackDefinition(AttackKind.MITM_COMMAND_TAMPERING, "command frame", "HMAC-SHA256 command signature", "signature failure", ("T0836", "T0842")),
    AttackDefinition(AttackKind.SENSOR_SPOOFING, "motor telemetry", "state plausibility validation and model residuals", "fault detector residual", ("T0856", "T0832")),
    AttackDefinition(AttackKind.STALE_TELEMETRY, "sensor stream", "monotonic telemetry timestamps", "stale telemetry alarm", ("T0856", "T0814")),
)


class AttackSimulator:
    """Create hostile test inputs without changing the plant implementation."""

    @staticmethod
    def command_injection(command: ControlCommand) -> ControlCommand:
        return ControlCommand(
            **{**command.__dict__, "source": "attacker", "command_id": "injected"}
        )

    @staticmethod
    def replay(command: ControlCommand) -> ControlCommand:
        return command

    @staticmethod
    def mitm_tamper(command: ControlCommand, load_torque_pu: float) -> ControlCommand:
        return ControlCommand(
            **{**command.__dict__, "load_torque_pu": load_torque_pu}
        )

    @staticmethod
    def sensor_spoof(state: PlantState, temperature_C: float) -> PlantState:
        return PlantState(**{**state.__dict__, "temperature_C": temperature_C})

    @staticmethod
    def stale_telemetry(state: PlantState, timestamp_s: float) -> PlantState:
        return PlantState(**{**state.__dict__, "timestamp_s": timestamp_s})