from __future__ import annotations

import hashlib
import json
import threading
from collections import deque
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from plant.interface import ControlCommand

SECURITY_EVENT_SCHEMA = "security_event_v1"

# Coarse rule identifiers so events can be counted without parsing prose.
_RULE_PREFIXES = (
    ("replayed", "replay"),
    ("duplicate", "replay"),
    ("stale", "staleness"),
    ("untrusted", "untrusted_source"),
    ("signature", "signature"),
    ("metadata", "metadata"),
    ("implausible", "plausibility"),
    ("outside", "bounds"),
    ("non-finite", "non_finite"),
    ("too long", "metadata"),
    ("too large", "metadata"),
    ("command ID", "metadata"),
)


def classify_policy_failure(message: str) -> str:
    """Map a policy error message to a stable rule identifier."""
    lowered = message.lower()
    for prefix, rule in _RULE_PREFIXES:
        if prefix in lowered:
            return rule
    return "policy"


def command_fingerprint(command: ControlCommand) -> str:
    """Short, non-reversible identifier for correlating events about one command."""
    payload = json.dumps(
        {
            "source": command.source,
            "command_id": command.command_id,
            "timestamp_s": float(command.timestamp_s),
            "load_torque_pu": float(command.load_torque_pu),
            "requested_speed_pu": float(command.requested_speed_pu),
            "cooling_flow_pu": float(command.cooling_flow_pu),
            "signature": command.signature,
        },
        sort_keys=True,
        default=str,
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()[:16]


@dataclass(frozen=True)
class SecurityEvent:
    """One auditable security decision on a command, telemetry, or trial."""

    category: str
    decision: str
    rule: str
    detail: str
    source: str = ""
    command_id: str = ""
    fingerprint: str = ""
    simulation_time_s: float | None = None
    sequence: int = 0
    recorded_at_utc: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )

    def as_dict(self) -> dict[str, Any]:
        return {"schema_version": SECURITY_EVENT_SCHEMA, **asdict(self)}


class SecurityAuditLog:
    """Bounded in-memory trail with an optional append-only JSONL sink."""

    def __init__(
        self,
        sink_path: str | Path | None = None,
        max_events: int = 1000,
    ) -> None:
        self.max_events = max(1, int(max_events))
        self.events: deque[SecurityEvent] = deque(maxlen=self.max_events)
        self.sink_path = Path(sink_path) if sink_path is not None else None
        self._lock = threading.Lock()
        self.total = 0
        self.denied = 0
        self.fail_safe = 0

    def record(self, event: SecurityEvent) -> SecurityEvent:
        with self._lock:
            self.events.append(event)
            self.total += 1
            if event.decision == "deny":
                self.denied += 1
            elif event.decision == "fail_safe":
                self.fail_safe += 1
            if self.sink_path is not None:
                self._append(event)
        return event

    def _append(self, event: SecurityEvent) -> None:
        assert self.sink_path is not None
        self.sink_path.parent.mkdir(parents=True, exist_ok=True)
        with self.sink_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(event.as_dict(), sort_keys=True) + "\n")

    def record_policy_failure(
        self,
        *,
        category: str,
        error: Exception,
        source: str = "",
        command_id: str = "",
        fingerprint: str = "",
        simulation_time_s: float | None = None,
        sequence: int = 0,
    ) -> SecurityEvent:
        return self.record(
            SecurityEvent(
                category=category,
                decision="deny",
                rule=classify_policy_failure(str(error)),
                detail=str(error),
                source=source,
                command_id=command_id,
                fingerprint=fingerprint,
                simulation_time_s=simulation_time_s,
                sequence=sequence,
            )
        )

    def record_fail_safe(
        self,
        *,
        reason: str,
        simulation_time_s: float | None = None,
        trial_id: str = "",
    ) -> SecurityEvent:
        return self.record(
            SecurityEvent(
                category="trial",
                decision="fail_safe",
                rule="fail_safe",
                detail=reason,
                command_id=trial_id,
                simulation_time_s=simulation_time_s,
            )
        )

    def recent(self, limit: int = 25) -> list[dict[str, Any]]:
        if limit <= 0:
            return []
        return [event.as_dict() for event in list(self.events)[-limit:]]

    def summary(self) -> dict[str, Any]:
        with self._lock:
            last = self.events[-1].as_dict() if self.events else None
            return {
                "schema_version": SECURITY_EVENT_SCHEMA,
                "total": self.total,
                "denied": self.denied,
                "fail_safe": self.fail_safe,
                "retained": len(self.events),
                "sink": str(self.sink_path) if self.sink_path is not None else None,
                "last_event": last,
            }
