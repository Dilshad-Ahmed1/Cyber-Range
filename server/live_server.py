from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import logging
import math
import os
import random
import threading
import time
import uuid
from collections import deque
from pathlib import Path
from typing import Any

import yaml
from fastapi import (
    Depends,
    FastAPI,
    HTTPException,
    Request,
    WebSocket,
    WebSocketDisconnect,
)
from pydantic import BaseModel, field_validator

from control.baseline_controller import ControlCommand
from communication.audit import SecurityAuditLog
from communication.security import (
    CommandSecurityError,
    CommandSecurityPolicy,
    decode_signing_key,
    safe_stop_command,
)
from communication.simulated import SimulatedCommunication
from cybersecurity.cyber_attacks import (
    CyberAttackKind,
    CyberAttackProfile,
    attack_command,
    attack_measurement,
)
from cybersecurity.metrics import DetectionSample, summarize_detection
from plant.simulated.fmu_plant import FMUPlant
from server.auth import (
    configured_api_token,
    require_api_token,
    websocket_token_allowed,
)
from server.state_schema import build_state
from server.twin_pipeline import TwinPipeline, pipeline_config_from_yaml
from faults.physical import SCENARIO_DEFAULTS, injector_from_scenario


logger = logging.getLogger(__name__)

MIN_STEP_S = 0.05
MAX_STEP_S = 5.0
MIN_STOP_S = 1.0
MAX_STOP_S = 7200.0
MAX_TRIAL_TICKS = 100_000
MAX_CYBER_MAGNITUDE = 10_000.0


def resolve_fmu_path(raw: str | Path) -> Path:
    """Resolve an FMU path and require it to live under ``models/``."""
    model_root = (Path.cwd() / "models").resolve()
    candidate = Path(raw)
    resolved = (
        candidate if candidate.is_absolute() else Path.cwd() / candidate
    ).resolve()
    try:
        resolved.relative_to(model_root)
    except ValueError as error:
        raise ValueError(
            "fmu path must resolve inside the models/ directory"
        ) from error
    if resolved.suffix.lower() != ".fmu":
        raise ValueError("fmu path must point to a .fmu file")
    return resolved


def normalize_trial_id(value: str | None) -> str:
    """Accept only UUID trial identifiers; generate one when omitted."""
    if value is None:
        return str(uuid.uuid4())
    try:
        return str(uuid.UUID(str(value)))
    except (AttributeError, ValueError) as error:
        raise ValueError("trial_id must be a UUID") from error


def _safe_filename(stem: str) -> str:
    """Keep client-supplied identifiers from escaping the results directory."""
    cleaned = "".join(
        character if character.isalnum() or character in "._-" else "_"
        for character in stem
    ).strip("._")
    return (cleaned or "trial")[:64]


def build_security_context(
    config: dict[str, Any],
    trial_id: str,
) -> tuple[SecurityAuditLog, CommandSecurityPolicy, bytes | None]:
    """Build the per-trial audit sink, command policy, and signing key."""
    security_config = config.get("security", {}) or {}
    raw_key = os.environ.get("CYBER_RANGE_COMMAND_SIGNING_KEY")
    signing_key = decode_signing_key(raw_key) if raw_key else None
    require_signature = bool(security_config.get("require_signature", False))
    if require_signature and signing_key is None:
        raise ValueError(
            "security.require_signature is enabled but "
            "CYBER_RANGE_COMMAND_SIGNING_KEY is not set"
        )
    security_dir = Path(str(security_config.get("audit_dir", "results/security")))
    audit = SecurityAuditLog(
        sink_path=security_dir / f"{_safe_filename(trial_id)}_events.jsonl",
        max_events=int(security_config.get("max_retained_events", 1000)),
    )
    policy = CommandSecurityPolicy(
        signing_key=signing_key,
        require_signature=require_signature,
        seen_ids_path=security_dir / "command_ids.json",
    )
    return audit, policy, signing_key


class StartTrialRequest(BaseModel):
    trial_id: str | None = None
    scenario: str = "healthy"
    controller: str = "constrained"
    fmu: str = "models/InductionMotorDigitalTwin18kW.fmu"
    step_s: float = 0.5
    stop_s: float = 1800.0
    cyber_attack: str | None = None
    cyber_start_s: float | None = None
    cyber_duration_s: float | None = None
    cyber_magnitude: float | None = None

    @field_validator("trial_id")
    @classmethod
    def _check_trial_id(cls, value: str | None) -> str | None:
        return None if value is None else normalize_trial_id(value)

    @field_validator("step_s")
    @classmethod
    def _check_step(cls, value: float) -> float:
        if not math.isfinite(value) or not MIN_STEP_S <= value <= MAX_STEP_S:
            raise ValueError(
                f"step_s must be between {MIN_STEP_S} and {MAX_STEP_S}"
            )
        return value

    @field_validator("stop_s")
    @classmethod
    def _check_stop(cls, value: float) -> float:
        if not math.isfinite(value) or not MIN_STOP_S <= value <= MAX_STOP_S:
            raise ValueError(
                f"stop_s must be between {MIN_STOP_S} and {MAX_STOP_S}"
            )
        return value

    @field_validator("cyber_start_s", "cyber_duration_s", "cyber_magnitude")
    @classmethod
    def _check_cyber_numbers(cls, value: float | None) -> float | None:
        if value is None:
            return None
        if not math.isfinite(value) or abs(value) > MAX_CYBER_MAGNITUDE:
            raise ValueError("cyber values must be finite and bounded")
        return value

    @field_validator("fmu")
    @classmethod
    def _check_fmu(cls, value: str) -> str:
        return str(resolve_fmu_path(value))

class LiveSession:
    def __init__(self) -> None:
        self.clients: set[WebSocket] = set()
        self.task: asyncio.Task[None] | threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stop_event = threading.Event()
        self._trial_status = "idle"
        self.trial_error: str | None = None
        self.plant: FMUPlant | None = None
        self.communication: SimulatedCommunication | None = None
        self.pipeline: TwinPipeline | None = None
        self.injector = None
        self.measurement: dict[str, float] | None = None
        self.previous_command = ControlCommand(1.0, 1.0, 1.0)
        self.latest_state: dict[str, Any] | None = None
        self.states: dict[int, dict[str, Any]] = {}
        self.tick = 0
        self.step_s = 0.5
        self.stop_s = 1800.0
        self.scenario = "healthy"
        self.trial_id = ""
        self.fault_onset_tick = -1
        self.started_at = 0.0
        self.security_stop: dict[str, Any] | None = None
        self.audit = SecurityAuditLog()
        self.security_policy: CommandSecurityPolicy | None = None
        self.max_retained_states = 20000
        self.max_websocket_clients = 32
        self.cyber_profile: CyberAttackProfile | None = None
        self.cyber_start_tick = -1
        self.cyber_magnitude = 0.0
        self.detection_samples: list[DetectionSample] = []
        self.detection_summary: dict[str, Any] | None = None
        self.security_dir = Path("results/security")
        self._replay_buffer: deque[dict[str, float]] = deque(maxlen=24)
        self._replay_reference: dict[str, float] | None = None
        self._attack_applied = False

    def is_running(self) -> bool:
        """Whether a live trial worker is still active."""
        task = self.task
        if task is None:
            return False
        if isinstance(task, threading.Thread):
            return task.is_alive()
        return not task.done()

    def trial_status(self) -> str:
        """Operational trial state for the UI and liveness probe."""
        if self.is_running():
            return "running"
        return self._trial_status

    def _publish(self, state: dict[str, Any]) -> None:
        """Send a state produced on the trial thread to the asyncio loop."""
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        try:
            asyncio.run_coroutine_threadsafe(self._broadcast(state), loop)
        except RuntimeError:
            logger.exception("could not publish live state to the event loop")

    async def start(self, request: StartTrialRequest) -> dict[str, Any]:
        if self.is_running():
            raise RuntimeError("a live trial is already running")
        if request.scenario != "healthy" and request.scenario not in SCENARIO_DEFAULTS:
            raise ValueError(f"unsupported induction scenario: {request.scenario}")
        if request.step_s <= 0.0 or request.stop_s <= 0.0:
            raise ValueError("step_s and stop_s must be positive")
        if not MIN_STEP_S <= request.step_s <= MAX_STEP_S:
            raise ValueError(
                f"step_s must be between {MIN_STEP_S} and {MAX_STEP_S}"
            )
        if not MIN_STOP_S <= request.stop_s <= MAX_STOP_S:
            raise ValueError(
                f"stop_s must be between {MIN_STOP_S} and {MAX_STOP_S}"
            )
        if request.stop_s / request.step_s > MAX_TRIAL_TICKS:
            raise ValueError(
                f"trial would exceed {MAX_TRIAL_TICKS} simulation cycles"
            )
        trial_id = normalize_trial_id(request.trial_id)
        fmu_path = resolve_fmu_path(request.fmu)

        config = yaml.safe_load(Path("config/twin_config.yaml").read_text(encoding="utf-8")) or {}
        trial_config = config.get("physical_faults", {})
        self.step_s = request.step_s
        self.stop_s = request.stop_s
        self.scenario = request.scenario
        self.trial_id = trial_id
        self.tick = 0
        self.states.clear()
        self.latest_state = None
        self.security_stop = None
        self.trial_error = None
        self._trial_status = "running"
        self._stop_event = threading.Event()
        self._loop = asyncio.get_running_loop()
        self.cyber_profile = None
        self.cyber_start_tick = -1
        self.cyber_magnitude = 0.0
        self.detection_samples = []
        self.detection_summary = None
        self._replay_buffer.clear()
        self._replay_reference = None
        self._attack_applied = False
        quiet = trial_config.get("quiet_window_s", [30.0, 60.0])
        trial_hash = int.from_bytes(
            hashlib.sha256(self.trial_id.encode("utf-8")).digest()[:8],
            "big",
        )
        seed = int(trial_config.get("random_seed", 0)) ^ trial_hash
        if request.scenario == "healthy":
            self.fault_onset_tick = -1
        else:
            start_s = random.Random(seed).uniform(float(quiet[0]), float(quiet[1]))
            self.fault_onset_tick = int(round(start_s / self.step_s))
            if self.stop_s <= start_s:
                raise ValueError("trial duration must extend beyond the randomized fault onset")
        self.injector = None if request.scenario == "healthy" else injector_from_scenario(
            request.scenario,
            start_tick=self.fault_onset_tick,
            step_s=self.step_s,
            duration_s=float(trial_config.get("profile_duration_s", 600.0)),
            parameters=trial_config.get("scenarios", {}).get(request.scenario),
        )
        cyber_config = config.get("cyber_attacks", {}) or {}
        if request.cyber_attack is not None:
            try:
                cyber_kind = CyberAttackKind(request.cyber_attack)
            except ValueError as error:
                raise ValueError(
                    f"unsupported cyber attack: {request.cyber_attack}"
                ) from error
            cyber_defaults = (cyber_config.get("scenarios", {}) or {}).get(
                request.cyber_attack, {}
            ) or {}
            cyber_magnitude = (
                request.cyber_magnitude
                if request.cyber_magnitude is not None
                else float(cyber_defaults.get("magnitude", 0.0))
            )
            if not math.isfinite(float(cyber_magnitude)):
                raise ValueError("cyber magnitude must be finite")
            cyber_duration_s = (
                request.cyber_duration_s
                if request.cyber_duration_s is not None
                else float(
                    cyber_defaults.get(
                        "duration_s",
                        cyber_config.get("default_duration_s", 300.0),
                    )
                )
            )
            if cyber_duration_s <= 0.0:
                raise ValueError("cyber duration must be positive")
            if request.cyber_start_s is not None:
                cyber_start_s = float(request.cyber_start_s)
            else:
                cyber_quiet = cyber_config.get("quiet_window_s", quiet)
                cyber_start_s = random.Random(seed ^ 0x0C1BE5).uniform(
                    float(cyber_quiet[0]), float(cyber_quiet[1])
                )
            if cyber_start_s < 0.0 or self.stop_s <= cyber_start_s:
                raise ValueError(
                    "cyber onset must be non-negative and inside the trial"
                )
            self.cyber_magnitude = float(cyber_magnitude)
            self.cyber_start_tick = int(round(cyber_start_s / self.step_s))
            self.cyber_profile = CyberAttackProfile(
                kind=cyber_kind,
                start_time_s=cyber_start_s,
                magnitude=self.cyber_magnitude,
                duration_s=cyber_duration_s,
                command_magnitude=float(
                    request.cyber_magnitude
                    if request.cyber_magnitude is not None
                    else cyber_defaults.get("command_magnitude", cyber_magnitude)
                ),
                measurement_magnitude=float(
                    request.cyber_magnitude
                    if request.cyber_magnitude is not None
                    else cyber_defaults.get(
                        "measurement_magnitude", cyber_magnitude
                    )
                ),
            )
        security_config = config.get("security", {}) or {}
        self.max_retained_states = max(100, int(security_config.get("max_retained_states", 20000)))
        self.max_websocket_clients = max(1, int(security_config.get("max_websocket_clients", 32)))
        self.audit, self.security_policy, signing_key = build_security_context(
            config, self.trial_id
        )
        self.security_dir = Path(str(security_config.get("audit_dir", "results/security")))
        self.pipeline = TwinPipeline(
            request.controller,
            pipeline_config_from_yaml(config),
            signing_key=signing_key,
        )
        def modify_plant_inputs(
            simulation_time_s: float,
            command_inputs: dict[str, Any],
        ) -> dict[str, Any]:
            inputs = {
                **command_inputs,
                "f_sensor_bias_C": 0.0,
                "f_sensor_freeze": False,
                "f_cooling_eff": 1.0,
                "f_rth_degradation": 1.0,
                "f_load_overload_pu": 0.0,
                "f_mechanical_friction_factor": 1.0,
                "f_voltage_unbalance_pu": 0.0,
                "f_supply_voltage_degradation_pu": 0.0,
                "f_supply_frequency_deviation_pu": 0.0,
            }
            if self.injector is not None:
                inputs = self.injector.apply(self.tick, inputs)
            return inputs

        self.plant = FMUPlant(
            fmu_path,
            stop_time_s=self.stop_s,
            input_modifier=modify_plant_inputs,
        )
        self.communication = SimulatedCommunication(
            self.plant,
            security_policy=self.security_policy,
            audit_log=self.audit,
        )
        self.started_at = time.monotonic()
        # FMPy/OpenModelica FMU calls are blocking and keep solver state that
        # must not be interleaved with event-loop waits. Run the trial in a
        # dedicated worker thread and pace it with a stop-aware wait.
        self.task = threading.Thread(
            target=self._run,
            args=(config,),
            name=f"trial-{self.trial_id[:8]}",
            daemon=True,
        )
        self.task.start()
        return {
            "trial_id": self.trial_id,
            "scenario": self.scenario,
            "fault_onset_tick": self.fault_onset_tick,
            "step_s": self.step_s,
            "cyber_attack": (
                self.cyber_profile.kind.value
                if self.cyber_profile is not None
                else None
            ),
            "cyber_start_tick": self.cyber_start_tick,
        }

    async def stop(self) -> dict[str, Any]:
        task = self.task
        if task is None or not self.is_running():
            if self.task is task:
                self.task = None
            return {
                "stopped": False,
                "running": False,
                "trial_id": self.trial_id or None,
            }

        if isinstance(task, asyncio.Task):
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception:
                logger.exception("live trial task stopped with an error")
        else:
            self._stop_event.set()
            try:
                await asyncio.get_running_loop().run_in_executor(None, task.join)
            except Exception:
                logger.exception("could not join the live trial worker")

        if self.task is task:
            self.task = None

        return {
            "stopped": True,
            "running": self.is_running(),
            "trial_id": self.trial_id or None,
            "tick": self.tick,
        }

    def _run(self, config: dict[str, Any]) -> None:
        assert self.plant is not None
        assert self.communication is not None
        assert self.pipeline is not None
        final_status = "completed"
        try:
            self.plant.start()
            try:
                self.measurement = self.communication.read_state().as_measurement()
            except CommandSecurityError as error:
                self._fail_safe(str(error))
                final_status = "stopped"
                return
            self.pipeline.reset(self.measurement)
            while self.plant.current_time_s < self.stop_s - 1e-12:
                if self._stop_event.is_set():
                    final_status = "stopped"
                    break
                cycle_start = time.perf_counter()
                assert self.measurement is not None
                result = self.pipeline.tick(self.measurement, self.previous_command, self.step_s)
                state = build_state(
                    self.tick,
                    self.plant.current_time_s,
                    self.scenario,
                    result.twin_measurement,
                    result,
                    security=self.security_snapshot(),
                )
                state["trial"].update({
                    "trial_id": self.trial_id,
                    "fault_onset_tick": self.fault_onset_tick,
                    "status": self._trial_status,
                    "tick_to_client_build_ms": (time.perf_counter() - cycle_start) * 1000.0,
                })
                self.latest_state = state
                self.states[self.tick] = state
                self._prune_states()
                self._publish(state)
                simulation_time_s = float(self.plant.current_time_s)
                # The detector evaluated the previous cycle's data, whose
                # attack state was recorded when that cycle was applied.
                self._record_detection(result)
                actual_step = min(self.step_s, self.stop_s - simulation_time_s)
                command = result.command
                attack_active = bool(
                    self.cyber_profile is not None
                    and self.cyber_profile.active(simulation_time_s)
                )
                if attack_active:
                    command = attack_command(
                        command, self.cyber_profile, simulation_time_s
                    )
                try:
                    self.communication.send_command(command)
                    next_state = self.communication.step(actual_step)
                except CommandSecurityError as error:
                    # A rejected command must never leave the drive coasting on
                    # the last accepted setpoint: stop the trial on a safe command.
                    self._fail_safe(str(error))
                    final_status = "stopped"
                    return
                self.measurement = self._apply_measurement_attack(
                    next_state.as_measurement(), simulation_time_s
                )
                self._attack_applied = attack_active
                self.previous_command = command
                self.tick += 1
                if self._stop_event.wait(
                    max(0.0, self.step_s - (time.perf_counter() - cycle_start))
                ):
                    final_status = "stopped"
                    break
        except Exception as error:
            # A solver or telemetry failure must be visible to operators instead
            # of silently turning the trial into an apparently idle server.
            self.trial_error = f"{type(error).__name__}: {error}"
            final_status = "failed"
            logger.exception("live trial %s stopped unexpectedly", self.trial_id)
        finally:
            if self.security_stop is not None and final_status != "failed":
                final_status = "stopped"
            self._trial_status = final_status
            try:
                self.plant.stop()
            except Exception:
                logger.exception("could not stop the trial plant cleanly")
            try:
                self._finalize_detection_metrics()
            except Exception:
                logger.exception("could not finalize live detection metrics")
            self._publish_final_state()

    def _publish_final_state(self) -> None:
        """Broadcast the terminal status so connected monitors stop reporting live."""
        state = self.latest_state
        if state is None:
            return
        state.setdefault("trial", {})
        state["trial"].update(
            {
                "trial_id": self.trial_id or None,
                "status": self._trial_status,
                "last_error": self.trial_error,
            }
        )
        self._publish(state)

    def _apply_measurement_attack(
        self,
        measurement: dict[str, float],
        simulation_time_s: float,
    ) -> dict[str, float]:
        """Inject telemetry-path attacks after transport validation."""
        self._replay_buffer.append(dict(measurement))
        if self.cyber_profile is None:
            return measurement
        if not self.cyber_profile.active(simulation_time_s):
            return measurement
        if self.cyber_profile.kind is CyberAttackKind.REPLAY:
            # A real replay resends one captured frame, not a rolling window
            # of different old frames. A fixed reference keeps the fingerprint
            # and timestamp stable so the detector can classify it.
            if self._replay_reference is None:
                self._replay_reference = dict(self._replay_buffer[0])
            reference = self._replay_reference
        else:
            reference = None
        return attack_measurement(
            measurement,
            self.cyber_profile,
            simulation_time_s,
            replay_measurement=reference,
        )

    def _record_detection(self, result: Any) -> None:
        self.detection_samples.append(
            DetectionSample(
                tick=self.tick,
                label=self._attack_applied,
                alert=bool(result.cyber.alert),
                risk=float(result.cyber.risk_score),
            )
        )

    def _finalize_detection_metrics(self) -> None:
        if not self.detection_samples:
            return
        summary = summarize_detection(
            self.detection_samples, step_s=self.step_s
        )
        summary.update(
            {
                "trial_id": self.trial_id or None,
                "scenario": self.scenario,
                "cyber_attack": (
                    self.cyber_profile.kind.value
                    if self.cyber_profile is not None
                    else None
                ),
                "cyber_start_tick": self.cyber_start_tick,
                "cyber_magnitude": self.cyber_magnitude,
                "step_s": self.step_s,
            }
        )
        self.detection_summary = summary
        path = self.security_dir / f"{_safe_filename(self.trial_id)}_detection.json"
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
        except OSError as error:
            logger.error("could not write detection metrics: %s", error)
        logger.info(
            "detection summary for %s: tp=%s fp=%s recall=%s",
            self.trial_id,
            summary["true_positive"],
            summary["false_positive"],
            summary["recall"],
        )

    def _plant_time_s(self) -> float:
        """Best-effort simulation instant; `current_time_s` is not contractual."""
        current_time = getattr(self.plant, "current_time_s", None)
        if current_time is not None:
            return float(current_time)
        if self.measurement is not None:
            return float(self.measurement.get("timestamp_s", 0.0))
        return 0.0

    def _prune_states(self) -> None:
        """Keep the retained-state window bounded on long trials."""
        excess = len(self.states) - self.max_retained_states
        if excess <= 0:
            return
        # Ticks are inserted in order, so dict order is the oldest-first order.
        for tick in list(self.states)[:excess]:
            del self.states[tick]

    def security_snapshot(self) -> dict[str, Any]:
        summary = self.audit.summary()
        if self.security_stop is not None:
            status = "fail_safe"
        elif summary["denied"] > 0:
            status = "blocked"
        else:
            status = "ok"
        return {
            "status": status,
            "total": summary["total"],
            "denied": summary["denied"],
            "last_event": summary["last_event"],
            "fail_safe": self.security_stop,
            "recent_events": self.audit.recent(limit=5),
        }

    def _fail_safe(self, reason: str) -> None:
        """Put the drive in a safe state and record why the trial was stopped."""
        simulation_time_s = self._plant_time_s()
        self.security_stop = {
            "reason": reason,
            "tick": self.tick,
            "simulation_time_s": simulation_time_s,
            "trial_id": self.trial_id or None,
        }
        self.audit.record_fail_safe(
            reason=reason,
            simulation_time_s=simulation_time_s,
            trial_id=self.trial_id,
        )
        logger.warning(
            "live trial fail-safe engaged at tick %s: %s", self.tick, reason
        )
        if self.communication is not None:
            try:
                self.communication.send_command(
                    safe_stop_command(self._plant_time_s())
                )
            except CommandSecurityError as error:
                logger.error("safe-stop command was also rejected: %s", error)

    async def _broadcast(self, state: dict[str, Any]) -> None:
        stale: list[WebSocket] = []
        for client in self.clients:
            try:
                await client.send_json(state)
            except Exception:
                stale.append(client)
        for client in stale:
            self.clients.discard(client)

app = FastAPI(title="Motor Cybersecurity Simulation Server", version="1.0.0")
session = LiveSession()


@app.middleware("http")
async def security_headers(request: Request, call_next):
    """Baseline response hardening for an API that serves only JSON."""
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault("Cross-Origin-Resource-Policy", "same-origin")
    if not (
        request.url.path.startswith("/docs")
        or request.url.path.startswith("/redoc")
    ):
        # Interactive API docs load CDN assets; keep the lock-down for the
        # JSON API without breaking the local developer docs.
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'none'; frame-ancestors 'none'; base-uri 'none'",
        )
    if request.url.path in {
        "/health",
        "/trials/start",
        "/trials/stop",
        "/trials/detection",
    }:
        response.headers.setdefault("Cache-Control", "no-store")
    return response


@app.get("/health")
async def health() -> dict[str, Any]:
    """Unauthenticated liveness probe: status only, never study ground truth."""
    running = session.is_running()
    # Keep boundary counts for situational awareness, but no event details,
    # fail-safe reasons, or detection/confusion-matrix metrics. Detection
    # metrics are ground truth for the operator study and must not be
    # reachable without the control token.
    security = session.security_snapshot()
    security.pop("recent_events", None)
    security.pop("last_event", None)
    security.pop("fail_safe", None)
    return {
        "running": running,
        "status": session.trial_status(),
        "last_error": session.trial_error,
        "tick": session.tick,
        "trial_id": session.trial_id or None,
        "scenario": session.scenario if session.trial_id else None,
        "schema_version": "twin_state_v1",
        "auth_required": configured_api_token() is not None,
        "security": security,
    }


@app.get("/trials/detection", dependencies=[Depends(require_api_token)])
async def detection_metrics() -> dict[str, Any]:
    """Token-protected detection summary for researchers and study analysis."""
    summary = session.detection_summary
    if summary is None and session.detection_samples:
        summary = summarize_detection(
            session.detection_samples, step_s=session.step_s
        )
    summary = summary or {}
    security = session.security_snapshot()
    security.pop("recent_events", None)
    security.pop("last_event", None)
    security.pop("fail_safe", None)
    return {
        "trial_id": session.trial_id or None,
        "scenario": session.scenario if session.trial_id else None,
        "running": session.is_running(),
        "status": session.trial_status(),
        "last_error": session.trial_error,
        "detection": {
            "samples": summary.get("samples", len(session.detection_samples)),
            "attacked_samples": summary.get("attacked_samples"),
            "alert_samples": summary.get("alert_samples"),
            "true_positive": summary.get("true_positive"),
            "false_positive": summary.get("false_positive"),
            "false_negative": summary.get("false_negative"),
            "precision": summary.get("precision"),
            "recall": summary.get("recall"),
            "f1": summary.get("f1"),
            "false_positive_rate": summary.get("false_positive_rate"),
            "detection_latency_ticks": summary.get("detection_latency_ticks"),
            "detection_latency_s": summary.get("detection_latency_s"),
            "roc_auc": summary.get("roc_auc"),
            "pr_auc": summary.get("pr_auc"),
            "attack_episodes": summary.get("attack_episodes"),
            "detected_episodes": summary.get("detected_episodes"),
            "missed_episodes": summary.get("missed_episodes"),
            "false_alarms_per_hour": summary.get("false_alarms_per_hour"),
            "post_attack_false_alarms": summary.get("post_attack_false_alarms"),
        },
        "security": security,
    }


@app.post("/trials/start", dependencies=[Depends(require_api_token)])
async def start_trial(request: StartTrialRequest) -> dict[str, Any]:
    try:
        return await session.start(request)
    except RuntimeError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


@app.post("/trials/stop", dependencies=[Depends(require_api_token)])
async def stop_trial() -> dict[str, Any]:
    return await session.stop()


@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket) -> None:
    if not websocket_token_allowed(websocket):
        await websocket.close(code=1008)
        return
    if len(session.clients) >= session.max_websocket_clients:
        await websocket.close(code=1013)
        return
    await websocket.accept()
    session.clients.add(websocket)
    if session.latest_state is not None:
        await websocket.send_json(session.latest_state)
    try:
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        session.clients.discard(websocket)
    except Exception:
        session.clients.discard(websocket)


def main() -> None:
    import uvicorn

    parser = argparse.ArgumentParser(
        description="Run the simulation-only motor cybersecurity server."
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--ws-max-size", type=int, default=1_048_576)
    args = parser.parse_args()
    uvicorn.run(
        app,
        host=args.host,
        port=args.port,
        ws_max_size=args.ws_max_size,
    )


if __name__ == "__main__":
    main()