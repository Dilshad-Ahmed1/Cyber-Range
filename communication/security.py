from __future__ import annotations

import base64
import binascii
import math
import hashlib
import hmac
import json
import os
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from plant.interface import ControlCommand, PlantState


class CommandSecurityError(ValueError):
    """Raised when a command violates the plant command security policy."""


def decode_signing_key(raw: str) -> bytes:
    """Decode a base64 or hex signing key; short keys are refused.

    Ambiguous values are read as hex; prefix with ``base64:`` to force base64.
    """
    text = raw.strip()
    if not text:
        raise CommandSecurityError("signing key is empty")
    lowered = text.lower()
    explicit: str | None = None
    if lowered.startswith("base64:"):
        text, explicit = text[len("base64:") :].strip(), "base64"
    elif lowered.startswith("hex:"):
        text, explicit = text[len("hex:") :].strip(), "hex"

    hex_text = text[2:] if text.lower().startswith("0x") else text
    is_hex = len(hex_text) % 2 == 0 and all(
        character in "0123456789abcdefABCDEF" for character in hex_text
    )
    key: bytes
    if explicit == "base64":
        try:
            key = base64.b64decode(text, validate=True)
        except (binascii.Error, ValueError) as error:
            raise CommandSecurityError("signing key is not valid base64") from error
    elif is_hex:
        key = bytes.fromhex(hex_text)
    else:
        try:
            key = base64.b64decode(text, validate=True)
        except (binascii.Error, ValueError) as error:
            raise CommandSecurityError("signing key must be base64 or hex") from error
    if len(key) < 16:
        raise CommandSecurityError("signing key must be at least 16 bytes")
    return key


def _env_flag(value: str | None) -> bool:
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}


@dataclass
class CommandSecurityPolicy:
    """Validate commands before they cross the controller/device boundary."""

    allowed_sources: frozenset[str] = frozenset(
        {"controller", "operator", "safety_controller"}
    )
    max_speed_pu: float = 1.0
    max_load_pu: float = 1.0
    max_cooling_pu: float = 1.0
    timestamp_tolerance_s: float = 1e-9
    signing_key: bytes | None = field(default=None, repr=False)
    require_signature: bool = False
    max_metadata_fields: int = 16
    max_metadata_key_length: int = 64
    max_metadata_value_length: int = 256
    max_metadata_bytes: int = 4096
    max_tracked_command_ids: int = 4096
    seen_ids_path: Path | None = None
    max_command_age_s: float | None = None
    clock: Callable[[], float] | None = field(default=None, repr=False)
    _last_timestamp_s: float | None = field(default=None, init=False)
    _seen_command_ids: OrderedDict[str, None] = field(
        default_factory=OrderedDict, init=False
    )

    def __post_init__(self) -> None:
        self.timestamp_tolerance_s = float(self.timestamp_tolerance_s)
        self.max_tracked_command_ids = max(1, int(self.max_tracked_command_ids))
        if self.seen_ids_path is not None:
            self.seen_ids_path = Path(self.seen_ids_path)
            self._load_seen_ids()

    @classmethod
    def from_env(cls, prefix: str = "CYBER_RANGE_") -> "CommandSecurityPolicy":
        """Build a policy from environment configuration for secure deployments."""
        require_signature = _env_flag(os.environ.get(f"{prefix}REQUIRE_SIGNATURE"))
        raw_key = os.environ.get(f"{prefix}COMMAND_SIGNING_KEY")
        signing_key = decode_signing_key(raw_key) if raw_key else None
        if require_signature and signing_key is None:
            raise CommandSecurityError(
                "require_signature is enabled but no command signing key is configured"
            )
        tolerance_raw = os.environ.get(f"{prefix}TIMESTAMP_TOLERANCE_S")
        tolerance = float(tolerance_raw) if tolerance_raw else 1e-9
        return cls(
            signing_key=signing_key,
            require_signature=require_signature,
            timestamp_tolerance_s=tolerance,
        )

    def _load_seen_ids(self) -> None:
        assert self.seen_ids_path is not None
        if not self.seen_ids_path.exists():
            return
        try:
            stored = json.loads(self.seen_ids_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            raise CommandSecurityError(
                f"unreadable replay-guard state: {self.seen_ids_path}"
            )
        if not isinstance(stored, list):
            raise CommandSecurityError("replay-guard state must be a list of command IDs")
        for command_id in stored[-self.max_tracked_command_ids :]:
            if isinstance(command_id, str):
                self._seen_command_ids[command_id] = None

    def _save_seen_ids(self) -> None:
        if self.seen_ids_path is None:
            return
        self.seen_ids_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.seen_ids_path.with_suffix(self.seen_ids_path.suffix + ".tmp")
        temporary.write_text(
            json.dumps(list(self._seen_command_ids)), encoding="utf-8"
        )
        temporary.replace(self.seen_ids_path)

    def validate(self, command: ControlCommand) -> None:
        if not isinstance(command, ControlCommand):
            raise CommandSecurityError("command must be a ControlCommand")

        numeric_values = {
            "timestamp_s": command.timestamp_s,
            "requested_speed_pu": command.requested_speed_pu,
            "load_torque_pu": command.load_torque_pu,
            "cooling_flow_pu": command.cooling_flow_pu,
        }
        if any(
            not isinstance(value, (int, float)) or not math.isfinite(float(value))
            for value in numeric_values.values()
        ):
            raise CommandSecurityError("command contains a non-finite value")

        if command.timestamp_s < 0.0:
            raise CommandSecurityError("command timestamp cannot be negative")
        if (
            self._last_timestamp_s is not None
            and command.timestamp_s + self.timestamp_tolerance_s
            < self._last_timestamp_s
        ):
            raise CommandSecurityError("stale command timestamp rejected")
        if (
            self.max_command_age_s is not None
            and self.clock is not None
        ):
            age_s = self.clock() - command.timestamp_s
            if age_s > self.max_command_age_s:
                raise CommandSecurityError("stale command timestamp rejected")
            if age_s < -self.max_command_age_s:
                raise CommandSecurityError("command timestamp is in the future")

        if command.source not in self.allowed_sources:
            raise CommandSecurityError(f"untrusted command source: {command.source!r}")

        if self.require_signature and self.signing_key is None:
            raise CommandSecurityError("signature verification is not configured")
        if self.signing_key is not None and not verify_command_signature(
            command, self.signing_key
        ):
            raise CommandSecurityError("invalid command signature")

        ranges = {
            "requested_speed_pu": (0.0, self.max_speed_pu),
            "load_torque_pu": (0.0, self.max_load_pu),
            "cooling_flow_pu": (0.0, self.max_cooling_pu),
        }
        for name, (lower, upper) in ranges.items():
            value = float(getattr(command, name))
            if not lower <= value <= upper:
                raise CommandSecurityError(
                    f"{name}={value} outside [{lower}, {upper}]"
                )

        if len(command.metadata) > self.max_metadata_fields:
            raise CommandSecurityError("command metadata contains too many fields")
        for key, value in command.metadata.items():
            if (
                not isinstance(key, str)
                or not key
                or len(key) > self.max_metadata_key_length
                or not isinstance(value, (str, int, float, bool, type(None)))
                or isinstance(value, float) and not math.isfinite(value)
            ):
                raise CommandSecurityError("command metadata contains an unsafe value")
            if isinstance(value, str) and len(value) > self.max_metadata_value_length:
                raise CommandSecurityError("command metadata value is too long")
        encoded_metadata = json.dumps(
            command.metadata, sort_keys=True, default=str
        ).encode("utf-8")
        if len(encoded_metadata) > self.max_metadata_bytes:
            raise CommandSecurityError("command metadata payload is too large")

        command_id = command.command_id.strip()
        if len(command_id) > 128:
            raise CommandSecurityError("command ID is too long")
        if command_id:
            if command_id in self._seen_command_ids:
                raise CommandSecurityError("replayed command rejected")
        elif (
            self._last_timestamp_s is not None
            and abs(command.timestamp_s - self._last_timestamp_s)
            <= self.timestamp_tolerance_s
        ):
            # Commands without an ID can only be distinguished by time, so a
            # repeated instant is treated as a replay rather than a new command.
            raise CommandSecurityError("duplicate command timestamp rejected")

        self._last_timestamp_s = max(
            command.timestamp_s,
            self._last_timestamp_s if self._last_timestamp_s is not None else command.timestamp_s,
        )
        if command_id:
            self._seen_command_ids[command_id] = None
            while len(self._seen_command_ids) > self.max_tracked_command_ids:
                self._seen_command_ids.popitem(last=False)
            self._save_seen_ids()


def safe_stop_command(timestamp_s: float) -> ControlCommand:
    """Return a bounded command for fail-safe handling by callers."""
    return ControlCommand(
        timestamp_s=max(0.0, float(timestamp_s)),
        requested_speed_pu=0.0,
        load_torque_pu=0.0,
        cooling_flow_pu=1.0,
        command_id="safety-stop",
        source="safety_controller",
    )


def _command_payload(command: ControlCommand) -> bytes:
    return json.dumps(
        {
            "timestamp_s": float(command.timestamp_s),
            "requested_speed_pu": float(command.requested_speed_pu),
            "load_torque_pu": float(command.load_torque_pu),
            "cooling_flow_pu": float(command.cooling_flow_pu),
            "command_id": command.command_id,
            "source": command.source,
            "metadata": command.metadata,
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def sign_command(command: ControlCommand, signing_key: bytes) -> str:
    """Create an HMAC-SHA256 signature for a command's immutable fields."""
    return hmac.new(signing_key, _command_payload(command), hashlib.sha256).hexdigest()


def verify_command_signature(command: ControlCommand, signing_key: bytes) -> bool:
    expected = sign_command(command, signing_key)
    return hmac.compare_digest(expected, command.signature)


@dataclass
class StateSecurityPolicy:
    """Reject implausible, non-finite, or replayed motor telemetry."""

    maximum_temperature_C: float = 250.0
    maximum_speed_rpm: float = 5000.0
    maximum_current_A: float = 1000.0
    maximum_voltage_V: float = 1000.0
    max_repeated_frames: int = 2
    _last_timestamp_s: float | None = field(default=None, init=False)
    _last_frame: tuple[object, ...] | None = field(default=None, init=False)
    _repeated_frames: int = field(default=0, init=False)

    @staticmethod
    def _frame_signature(state: PlantState) -> tuple[object, ...]:
        """Identify a telemetry frame so byte-identical repeats are detectable."""
        return (
            state.timestamp_s,
            state.speed_rpm,
            state.temperature_C,
            state.current_A,
            state.voltage_V,
            state.electrical_power_W,
            state.load_torque_Nm,
            state.vibration_mm_s,
            state.frame_temperature_C,
            state.shaft_power_W,
            state.motor_torque_Nm,
            state.motor_status,
        )

    def validate(self, state: PlantState) -> None:
        values = {
            "timestamp_s": state.timestamp_s,
            "speed_rpm": state.speed_rpm,
            "temperature_C": state.temperature_C,
            "current_A": state.current_A,
            "voltage_V": state.voltage_V,
            "electrical_power_W": state.electrical_power_W,
            "load_torque_Nm": state.load_torque_Nm,
        }
        optional_values = {
            "vibration_mm_s": state.vibration_mm_s,
            "frame_temperature_C": state.frame_temperature_C,
            "shaft_power_W": state.shaft_power_W,
            "motor_torque_Nm": state.motor_torque_Nm,
            "thermal_margin_C": state.thermal_margin_C,
        }
        for name, value in {**values, **optional_values}.items():
            if value is not None and not math.isfinite(float(value)):
                raise CommandSecurityError(f"non-finite telemetry: {name}")
        if state.timestamp_s < 0.0 or (
            self._last_timestamp_s is not None
            and state.timestamp_s < self._last_timestamp_s
        ):
            raise CommandSecurityError("stale telemetry rejected")
        if not 0.0 <= state.speed_rpm <= self.maximum_speed_rpm:
            raise CommandSecurityError("implausible speed telemetry")
        if not -40.0 <= state.temperature_C <= self.maximum_temperature_C:
            raise CommandSecurityError("implausible temperature telemetry")
        if not 0.0 <= state.current_A <= self.maximum_current_A:
            raise CommandSecurityError("implausible current telemetry")
        if not 0.0 <= state.voltage_V <= self.maximum_voltage_V:
            raise CommandSecurityError("implausible voltage telemetry")

        frame = self._frame_signature(state)
        if self._last_frame is not None and frame == self._last_frame:
            self._repeated_frames += 1
            if self._repeated_frames > self.max_repeated_frames:
                raise CommandSecurityError("replayed telemetry frame rejected")
        else:
            self._repeated_frames = 0
        self._last_frame = frame
        self._last_timestamp_s = state.timestamp_s
