from __future__ import annotations

import json
import math
import secrets
from dataclasses import replace
from pathlib import Path
from typing import Any

import pandas as pd
import yaml

from analysis.cybersecurity_metrics import compute_cybersecurity_metrics
from communication.audit import SecurityAuditLog, SecurityEvent, command_fingerprint
from communication.security import (
    CommandSecurityError,
    CommandSecurityPolicy,
    StateSecurityPolicy,
    sign_command,
)
from cybersecurity.cyber_attacks import (
    CyberAttackKind,
    CyberAttackProfile,
    attack_command,
    attack_measurement,
)
from faults.physical import SCENARIO_DEFAULTS, injector_from_scenario
from plant.interface import ControlCommand, PlantState
from plant.simulated.fmu_plant import FMUPlant
from server.twin_pipeline import TwinPipeline, pipeline_config_from_yaml


SECURITY_MODES = ("no_security", "detection_only", "detection_and_prevention")
COMMAND_ATTACKS = {
    CyberAttackKind.UNAUTHORIZED_COMMAND,
    CyberAttackKind.COMMAND_TAMPERING,
}
ATTACK_MAGNITUDES = {
    CyberAttackKind.UNAUTHORIZED_COMMAND: 0.30,
    CyberAttackKind.COMMAND_TAMPERING: 0.30,
    CyberAttackKind.SENSOR_SPOOFING: 12.0,
    CyberAttackKind.FALSE_DATA_INJECTION: 250.0,
    CyberAttackKind.GRADUAL_MANIPULATION: 250.0,
    CyberAttackKind.REPLAY: 0.0,
}


def _load_config(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as handle:
        config = yaml.safe_load(handle) or {}
    if "induction_motor_digital_twin" not in config:
        raise ValueError(f"{path} has no induction motor profile.")
    return config


def _plant_state_with_measurement(
    state: PlantState,
    measurement: dict[str, float],
) -> PlantState:
    """Rebuild only observable fields after a simulated telemetry attack."""
    return replace(
        state,
        timestamp_s=float(measurement["timestamp_s"]),
        speed_rpm=float(measurement["speed_rpm"]),
        temperature_C=float(measurement["T_sensor_C"]),
        frame_temperature_C=float(measurement["T_frame_C"]),
        current_A=float(measurement["I_rms_A"]),
        voltage_V=float(
            measurement.get("line_voltage_rms_V", state.voltage_V)
        ),
        electrical_power_W=float(measurement["P_electrical_W"]),
        load_torque_Nm=float(measurement["torque_load_Nm"]),
        shaft_power_W=float(measurement["P_shaft_W"]),
        motor_torque_Nm=float(measurement["torque_motor_Nm"]),
    )


def _signed(command: ControlCommand, key: bytes) -> ControlCommand:
    unsigned = replace(command, signature="")
    return replace(unsigned, signature=sign_command(unsigned, key))


def _safe_command(timestamp_s: float, tick: int, key: bytes) -> ControlCommand:
    command = ControlCommand(
        load_torque_pu=0.0,
        requested_speed_pu=0.5,
        cooling_flow_pu=1.0,
        timestamp_s=max(0.0, timestamp_s),
        command_id=f"research-safe-state-{tick}",
        source="safety_controller",
        metadata={"decision": "safe_state"},
    )
    return _signed(command, key)


def _audit_command(
    audit: SecurityAuditLog,
    command: ControlCommand,
    *,
    decision: str,
    detail: str,
    time_s: float,
    tick: int,
) -> None:
    audit.record(
        SecurityEvent(
            category="command",
            decision=decision,
            rule="policy" if decision == "allow" else decision,
            detail=detail,
            source=command.source,
            command_id=command.command_id,
            fingerprint=command_fingerprint(command),
            simulation_time_s=time_s,
            sequence=tick,
        )
    )


def run_experiment(
    *,
    fmu_path: Path,
    output_path: Path | None = None,
    attack_kind: str | None = None,
    physical_fault: str | None = None,
    security_mode: str = "detection_and_prevention",
    controller: str = "constrained",
    stop_s: float = 120.0,
    step_s: float = 0.5,
    onset_s: float = 30.0,
    attack_duration_s: float = 60.0,
    fault_duration_s: float = 600.0,
    config_path: Path = Path("config/twin_config.yaml"),
) -> tuple[pd.DataFrame, dict[str, Any], list[dict[str, Any]]]:
    """Run one matched cyber/physical simulation case for one security mode."""
    if security_mode not in SECURITY_MODES:
        raise ValueError(f"Unknown security mode: {security_mode}")
    if controller not in {"baseline", "adaptive", "constrained"}:
        raise ValueError(f"Unknown controller: {controller}")
    if not math.isfinite(stop_s) or stop_s <= 0.0:
        raise ValueError("stop_s must be finite and greater than zero.")
    if not math.isfinite(step_s) or step_s <= 0.0 or step_s > 5.0:
        raise ValueError("step_s must be finite and in (0, 5].")
    if not math.isfinite(onset_s) or onset_s < 0.0 or onset_s >= stop_s:
        raise ValueError("onset_s must be non-negative and less than stop_s.")
    if attack_kind is not None:
        attack_kind = CyberAttackKind(attack_kind).value
    if physical_fault is not None and physical_fault not in SCENARIO_DEFAULTS:
        raise ValueError(f"Unknown physical fault: {physical_fault}")
    if not Path(fmu_path).is_file():
        raise FileNotFoundError(f"Induction motor FMU not found: {fmu_path}")

    config = _load_config(config_path)
    motor = config["induction_motor_digital_twin"]
    safety = motor.get("safety", {})
    reference_load = float(safety.get("reference_load_pu", 1.0))
    detection_config = config.get("detection", {}) or {}
    safe_state_hold_cycles = max(
        0, int(detection_config.get("safe_state_hold_cycles", 8))
    )
    step_count = math.ceil(stop_s / step_s)
    audit = SecurityAuditLog(max_events=max(1000, step_count * 3))
    signing_key = secrets.token_bytes(32)
    proposed = security_mode == "detection_and_prevention"
    detector_enabled = security_mode != "no_security"

    command_policy = CommandSecurityPolicy(
        signing_key=signing_key if proposed else None,
        require_signature=proposed,
    )
    state_policy = StateSecurityPolicy()
    pipeline = TwinPipeline(
        controller,
        pipeline_config_from_yaml(config),
        signing_key=signing_key if proposed else None,
    )

    attack_profile = None
    if attack_kind is not None:
        kind = CyberAttackKind(attack_kind)
        attack_config = (config.get("cyber_attacks") or {}).get("scenarios", {}).get(
            attack_kind, {}
        )
        attack_profile = CyberAttackProfile(
            kind=kind,
            start_time_s=onset_s,
            magnitude=float(
                attack_config.get("magnitude", ATTACK_MAGNITUDES[kind])
            ),
            duration_s=attack_duration_s,
            command_magnitude=float(
                attack_config.get("command_magnitude", ATTACK_MAGNITUDES[kind])
            ),
            measurement_magnitude=float(
                attack_config.get("measurement_magnitude", ATTACK_MAGNITUDES[kind])
            ),
        )

    fault_start_tick = int(round(onset_s / step_s))
    fault_injector = (
        injector_from_scenario(
            physical_fault,
            start_tick=fault_start_tick,
            step_s=step_s,
            duration_s=fault_duration_s,
            parameters=(config.get("physical_faults") or {}).get(
                "scenarios", {}
            ).get(physical_fault),
        )
        if physical_fault is not None
        else None
    )

    def modify_plant_inputs(
        simulation_time_s: float,
        command_inputs: dict[str, Any],
    ) -> dict[str, Any]:
        tick = int(round(simulation_time_s / step_s))
        values = {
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
        return (
            fault_injector.apply(tick, values)
            if fault_injector is not None
            else values
        )

    scenario = (
        "combined"
        if attack_kind and physical_fault
        else "cyberattack"
        if attack_kind
        else "physical_fault"
        if physical_fault
        else "normal"
    )
    rows: list[dict[str, Any]] = []
    replay_reference: dict[str, float] | None = None
    last_accepted_measurement: dict[str, float] | None = None
    previous_command = ControlCommand(
        load_torque_pu=reference_load,
        requested_speed_pu=1.0,
        cooling_flow_pu=1.0,
    )
    cyber_events = 0
    command_events = 0
    total_ticks = 0
    safe_state_until_tick = -1

    with FMUPlant(
        Path(fmu_path),
        stop_time_s=stop_s,
        input_modifier=modify_plant_inputs,
    ) as plant:
        initial_state = plant.read_state()
        initial_measurement = initial_state.as_measurement()
        replay_reference = dict(initial_measurement)
        last_accepted_measurement = dict(initial_measurement)
        pipeline.reset(initial_measurement)
        if proposed:
            state_policy.validate(initial_state)

        while plant.current_time_s < stop_s - 1e-12:
            time_s = float(plant.current_time_s)
            tick = total_ticks
            actual_step = min(step_s, stop_s - time_s)
            observed_state = plant.read_state()
            observed = observed_state.as_measurement()
            attack_active = bool(
                attack_profile is not None and attack_profile.active(time_s)
            )
            command_attack = bool(
                attack_active
                and attack_profile is not None
                and attack_profile.kind in COMMAND_ATTACKS
            )
            attacked = (
                attack_measurement(
                    observed,
                    attack_profile,
                    time_s,
                    replay_measurement=replay_reference,
                )
                if attack_profile is not None
                else dict(observed)
            )

            telemetry_blocked = False
            if proposed:
                try:
                    state_policy.validate(
                        _plant_state_with_measurement(observed_state, attacked)
                    )
                except CommandSecurityError as error:
                    telemetry_blocked = True
                    audit.record_policy_failure(
                        category="telemetry",
                        error=error,
                        simulation_time_s=time_s,
                        sequence=tick,
                    )
                    measurement = dict(last_accepted_measurement)
                    _audit_command(
                        audit,
                        previous_command,
                        decision="block",
                        detail=f"telemetry rejected: {error}",
                        time_s=time_s,
                        tick=tick,
                    )
                    command_events += 1
                else:
                    measurement = attacked
                    last_accepted_measurement = dict(attacked)
            else:
                measurement = attacked

            result = pipeline.tick(
                measurement,
                previous_command,
                actual_step,
            )
            cyber_alert = bool(
                detector_enabled
                and result.cyber.alert
                and result.cyber.diagnosis == "cyber"
            )
            cyber_diagnosis = (
                result.cyber.diagnosis if detector_enabled else "none"
            )
            detection_reason = result.cyber.reason if detector_enabled else ""
            if telemetry_blocked:
                cyber_alert = True
                cyber_diagnosis = "cyber"
                detection_reason = "telemetry security policy rejected frame"

            # A minimum dwell prevents safe-state chattering when the detector
            # sees the intervention itself and briefly clears. The dwell is a
            # response timer, not a new detection and not ground truth.
            hold_safe_state = proposed and tick < safe_state_until_tick

            attempted_command = (
                attack_command(result.command, attack_profile, time_s)
                if command_attack and attack_profile is not None
                else result.command
            )
            command_changed = attempted_command != result.command
            unsafe_command_attempt = bool(command_attack and command_changed)
            command_blocked = False
            safe_state_applied = False
            decision = "allow"
            decision_reason = "command accepted"
            applied_command = attempted_command

            if proposed:
                try:
                    command_policy.validate(attempted_command)
                except CommandSecurityError as error:
                    command_blocked = unsafe_command_attempt
                    decision = "block"
                    decision_reason = str(error)
                    audit.record_policy_failure(
                        category="command",
                        error=error,
                        source=attempted_command.source,
                        command_id=attempted_command.command_id,
                        fingerprint=command_fingerprint(attempted_command),
                        simulation_time_s=time_s,
                        sequence=tick,
                    )
                    command_events += 1
                    applied_command = _safe_command(time_s, tick, signing_key)
                    command_policy.validate(applied_command)
                    safe_state_applied = True
                    safe_state_until_tick = max(
                        safe_state_until_tick, tick + safe_state_hold_cycles
                    )
                    audit.record_fail_safe(
                        reason=decision_reason,
                        simulation_time_s=time_s,
                        trial_id=applied_command.command_id,
                    )
                else:
                    if cyber_alert or hold_safe_state:
                        decision = "modify"
                        decision_reason = (
                            "cyber detection; command moved to safe state"
                            if cyber_alert
                            else "safe-state dwell after cyber detection"
                        )
                        applied_command = _safe_command(time_s, tick, signing_key)
                        command_policy.validate(applied_command)
                        safe_state_applied = True
                        safe_state_until_tick = max(
                            safe_state_until_tick,
                            tick + safe_state_hold_cycles,
                        )
                        command_blocked = unsafe_command_attempt
                        audit.record_fail_safe(
                            reason=decision_reason,
                            simulation_time_s=time_s,
                            trial_id=applied_command.command_id,
                        )
                    else:
                        _audit_command(
                            audit,
                            attempted_command,
                            decision="allow",
                            detail=decision_reason,
                            time_s=time_s,
                            tick=tick,
                        )
                        command_events += 1
            elif detector_enabled:
                if cyber_alert:
                    decision = "alert_only"
                    decision_reason = "detected; detection-only mode does not intervene"

            # A rejected command is itself a detection event at the command
            # boundary. Without this, a fully prevented attack would be scored
            # as a detector miss even though no malicious actuation reached
            # the plant and the twin had nothing anomalous to observe.
            if command_blocked and unsafe_command_attempt:
                cyber_alert = True
                cyber_diagnosis = "cyber"
                detection_reason = "command security policy rejected tampered command"

            if cyber_alert:
                cyber_events += 1
                audit.record(
                    SecurityEvent(
                        category="detection",
                        decision="alert",
                        rule=result.cyber.attack_kind or "cyber_physical_detector",
                        detail=detection_reason or "cyber-physical detector alert",
                        simulation_time_s=time_s,
                        sequence=tick,
                    )
                )

            plant.send_command(applied_command)
            truth = plant.read_simulation_evaluation().outputs
            predicted_attack_effect = bool(
                attack_active
                and not telemetry_blocked
                and not command_blocked
            )
            if unsafe_command_attempt and proposed and (
                command_blocked or safe_state_applied
            ):
                unsafe_command_prevented = True
            else:
                unsafe_command_prevented = False

            rows.append(
                {
                    "tick": tick,
                    "time_s": time_s,
                    "scenario": scenario,
                    "security_mode": security_mode,
                    "attack_kind": attack_kind or "",
                    "physical_fault": physical_fault or "",
                    "attack_active": attack_active,
                    "attack_effective": predicted_attack_effect,
                    "detector_alert": cyber_alert,
                    "diagnosis": cyber_diagnosis,
                    "detected_attack_kind": (
                        result.cyber.attack_kind if detector_enabled else ""
                    ),
                    "detection_reason": detection_reason,
                    "decision": decision,
                    "decision_reason": decision_reason,
                    "command_attack_attempt": unsafe_command_attempt,
                    "command_attack_blocked": command_blocked,
                    "unsafe_command_prevented": unsafe_command_prevented,
                    "telemetry_attack_blocked": telemetry_blocked,
                    "safe_state_applied": safe_state_applied,
                    "applied_speed_pu": applied_command.requested_speed_pu,
                    "applied_load_pu": applied_command.load_torque_pu,
                    "applied_cooling_pu": applied_command.cooling_flow_pu,
                    "risk_score": result.cyber.risk_score if detector_enabled else 0.0,
                    "network_score": result.cyber.network_score if detector_enabled else 0.0,
                    "twin_score": result.cyber.twin_score if detector_enabled else 0.0,
                    "physics_score": result.cyber.physics_score if detector_enabled else 0.0,
                    "cusum_score": result.cyber.cusum_score if detector_enabled else 0.0,
                    "sensor_jump_score": (
                        result.cyber.sensor_jump_score if detector_enabled else 0.0
                    ),
                    "ramp_score": (
                        result.cyber.ramp_score if detector_enabled else 0.0
                    ),
                    "ramp_increase_pu": result.cyber.ramp_increase_pu,
                    "ramp_current_change_pu": result.cyber.ramp_current_change_pu,
                    "replay_detected": (
                        result.cyber.replay_detected if detector_enabled else False
                    ),
                    "frozen_telemetry": (
                        result.cyber.frozen_telemetry if detector_enabled else False
                    ),
                    "speed_residual_pu": result.cyber.speed_residual_pu,
                    "speed_rpm_measured": float(
                        result.measurement["speed_rpm"]
                    ),
                    "current_A": float(result.measurement["I_rms_A"]),
                    "electrical_power_W": float(
                        result.measurement["P_electrical_W"]
                    ),
                    "observed_power_loss_W": float(
                        result.measurement["observed_power_loss_W"]
                    ),
                    "expected_loss_estimate_W": float(
                        result.measurement["expected_loss_estimate_W"]
                    ),
                    "temperature_residual_C": result.cyber.temperature_residual_C,
                    "power_balance_residual_pu": result.cyber.physics_residual_pu,
                    "physical_fault_detected": bool(result.detection.any_fault),
                    "physical_diagnosis": str(result.detection.primary_fault),
                    "predicted_winding_30s_C": result.forecast.predicted_30s_C,
                    "predicted_winding_60s_C": result.forecast.predicted_60s_C,
                    "estimated_winding_C": result.estimate.estimated_winding_C,
                    "winding_temperature_truth_C": float(truth["T_winding_C"]),
                    "critical_temperature_C": float(
                        safety.get("winding_critical_C", 120.0)
                    ),
                    "audit_events_total": audit.total,
                }
            )

            previous_command = applied_command
            plant.step(actual_step)
            total_ticks += 1

    frame = pd.DataFrame.from_records(rows)
    metrics = {
        "scenario": scenario,
        "attack_kind": attack_kind,
        "physical_fault": physical_fault,
        "security_mode": security_mode,
        "controller": controller,
        "step_s": step_s,
        "onset_s": onset_s,
        "duration_s": stop_s,
        "detector_alert_events": cyber_events,
        "command_boundary_events": command_events,
        **compute_cybersecurity_metrics(frame, step_s=step_s),
    }
    audit_events = audit.recent(audit.total)
    if output_path is not None:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        frame.to_csv(output_path, index=False)
        output_path.with_name(f"{output_path.stem}_metrics.json").write_text(
            json.dumps(metrics, indent=2, allow_nan=False),
            encoding="utf-8",
        )
        output_path.with_name(f"{output_path.stem}_audit.json").write_text(
            json.dumps(audit_events, indent=2, allow_nan=False),
            encoding="utf-8",
        )
    return frame, metrics, audit_events
