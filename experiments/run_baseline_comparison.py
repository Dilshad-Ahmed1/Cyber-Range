from __future__ import annotations

import argparse
import csv
import json
import math
import secrets
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd
import yaml

from analysis.cybersecurity_metrics import compute_cybersecurity_metrics
from communication.security import (
    CommandSecurityError,
    CommandSecurityPolicy,
    StateSecurityPolicy,
)
from cybersecurity.baselines import (
    KLDivergenceTwinDetector,
    NetworkOnlyDetector,
    ParitySpaceDetector,
    SingleChannelCUSUMDetector,
    StaticResidualDetector,
)
from cybersecurity.cyber_attacks import (
    CyberAttackKind,
    CyberAttackProfile,
    attack_command,
    attack_measurement,
)
from cybersecurity.digital_twin_detector import network_command_score
from cybersecurity.metrics import DetectionSample, summarize_detection
from faults.physical import injector_from_scenario
from plant.interface import ControlCommand, PlantState
from plant.surrogate import PythonMotorPlant
from server.twin_pipeline import TwinPipeline, pipeline_config_from_yaml
from communication.security import sign_command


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


def _plant_state_with_measurement(
    state: PlantState,
    measurement: dict[str, float],
) -> PlantState:
    return replace(
        state,
        timestamp_s=float(measurement["timestamp_s"]),
        speed_rpm=float(measurement["speed_rpm"]),
        temperature_C=float(measurement["T_sensor_C"]),
        frame_temperature_C=float(measurement["T_frame_C"]),
        current_A=float(measurement["I_rms_A"]),
        voltage_V=float(measurement.get("line_voltage_rms_V", state.voltage_V)),
        electrical_power_W=float(measurement["P_electrical_W"]),
        load_torque_Nm=float(measurement["torque_load_Nm"]),
        shaft_power_W=float(measurement["P_shaft_W"]),
        motor_torque_Nm=float(measurement["torque_motor_Nm"]),
    )


def _safe_command(timestamp_s: float, tick: int, key: bytes) -> ControlCommand:
    unsigned = ControlCommand(
        load_torque_pu=0.0,
        requested_speed_pu=0.5,
        cooling_flow_pu=1.0,
        timestamp_s=max(0.0, timestamp_s),
        command_id=f"research-safe-state-{tick}",
        source="safety_controller",
        metadata={"decision": "safe_state"},
    )
    return replace(unsigned, signature=sign_command(unsigned, key))


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG = ROOT / "config" / "twin_config.yaml"
DEFAULT_FMU = ROOT / "models" / "InductionMotorDigitalTwin18kW.fmu"


def _build_plant(
    *,
    fmu_path: Path | None,
    stop_s: float,
    input_modifier: Any,
    noise_std_pu: float = 0.0,
    seed: int = 0,
) -> tuple[Any, str]:
    if fmu_path is not None and fmu_path.is_file():
        try:
            from plant.simulated.fmu_plant import FMUPlant

            return (
                FMUPlant(fmu_path, stop_time_s=stop_s, input_modifier=input_modifier),
                "fmu",
            )
        except ImportError:
            pass
    return (
        PythonMotorPlant(
            stop_time_s=stop_s,
            input_modifier=input_modifier,
            noise_std_pu=noise_std_pu,
            seed=seed,
        ),
        "python_surrogate",
    )


def _scenario_suite() -> list[dict[str, str | None]]:
    cases: list[dict[str, str | None]] = [{"name": "normal", "attack_kind": None, "physical_fault": None}]
    for kind in CyberAttackKind:
        cases.append(
            {
                "name": f"cyber_{kind.value}",
                "attack_kind": kind.value,
                "physical_fault": None,
            }
        )
    for fault in (
        "cooling_failure",
        "sensor_bias",
        "sensor_freeze",
        "sudden_overload",
        "overload",
        "mechanical_friction",
        "supply_degradation",
        "rth_degradation",
    ):
        cases.append(
            {
                "name": f"physical_{fault}",
                "attack_kind": None,
                "physical_fault": fault,
            }
        )
    for kind in ("false_data_injection", "gradual_manipulation", "sensor_spoofing"):
        cases.append(
            {
                "name": f"combined_{kind}_cooling_failure",
                "attack_kind": kind,
                "physical_fault": "cooling_failure",
            }
        )
    return cases


def _make_fault_modifier(
    physical_fault: str | None,
    *,
    onset_s: float,
    step_s: float,
    fault_duration_s: float,
    config: dict[str, Any],
):
    fault_start_tick = int(round(onset_s / step_s))
    injector = (
        injector_from_scenario(
            physical_fault,
            start_tick=fault_start_tick,
            step_s=step_s,
            duration_s=fault_duration_s,
            parameters=(config.get("physical_faults") or {})
            .get("scenarios", {})
            .get(physical_fault),
        )
        if physical_fault is not None
        else None
    )

    def modify(simulation_time_s: float, command_inputs: dict[str, Any]) -> dict[str, Any]:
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
        return injector.apply(tick, values) if injector is not None else values

    return modify


def _attack_profile_from_config(
    attack_kind: str | None,
    *,
    onset_s: float,
    attack_duration_s: float,
    config: dict[str, Any],
) -> CyberAttackProfile | None:
    if attack_kind is None:
        return None
    kind = CyberAttackKind(attack_kind)
    attack_cfg = (config.get("cyber_attacks") or {}).get("scenarios", {}).get(
        attack_kind, {}
    )
    return CyberAttackProfile(
        kind=kind,
        start_time_s=onset_s,
        magnitude=float(attack_cfg.get("magnitude", ATTACK_MAGNITUDES[kind])),
        duration_s=attack_duration_s,
        command_magnitude=float(
            attack_cfg.get("command_magnitude", ATTACK_MAGNITUDES[kind])
        ),
        measurement_magnitude=float(
            attack_cfg.get("measurement_magnitude", ATTACK_MAGNITUDES[kind])
        ),
    )


def run_detection_comparison_case(
    *,
    case: dict[str, str | None],
    config: dict[str, Any],
    fmu_path: Path | None,
    stop_s: float = 120.0,
    step_s: float = 0.5,
    onset_s: float = 30.0,
    attack_duration_s: float = 60.0,
    fault_duration_s: float = 600.0,
    noise_std_pu: float = 0.0,
    seed: int = 0,
) -> tuple[list[dict[str, Any]], str]:
    """Run all comparator detectors side-by-side on the identical trajectory."""
    attack_kind = case["attack_kind"]
    physical_fault = case["physical_fault"]
    motor = config["induction_motor_digital_twin"]
    reference_load = float(motor.get("safety", {}).get("reference_load_pu", 1.0))

    attack_profile = _attack_profile_from_config(
        attack_kind,
        onset_s=onset_s,
        attack_duration_s=attack_duration_s,
        config=config,
    )
    modifier = _make_fault_modifier(
        physical_fault,
        onset_s=onset_s,
        step_s=step_s,
        fault_duration_s=fault_duration_s,
        config=config,
    )
    pipeline_cfg = pipeline_config_from_yaml(config)
    pipeline = TwinPipeline("constrained", pipeline_cfg)

    comparators = {
        "network_only": NetworkOnlyDetector(alert_threshold=pipeline_cfg.alert_threshold),
        "static_residual": StaticResidualDetector(
            alert_threshold=pipeline_cfg.alert_threshold,
            persistence_cycles=pipeline_cfg.persistence_cycles,
            warmup_cycles=pipeline_cfg.warmup_cycles,
        ),
        "single_channel_cusum": SingleChannelCUSUMDetector(
            cusum_drift=pipeline_cfg.cusum_drift,
            cusum_threshold=pipeline_cfg.cusum_threshold,
            warmup_cycles=pipeline_cfg.warmup_cycles,
            persistence_cycles=pipeline_cfg.persistence_cycles,
        ),
        "parity_space": ParitySpaceDetector(
            warmup_cycles=pipeline_cfg.warmup_cycles,
            max_identical_frames=pipeline_cfg.max_identical_frames,
        ),
        "kl_divergence_twin": KLDivergenceTwinDetector(
            persistence_cycles=pipeline_cfg.persistence_cycles,
        ),
    }

    samples_by_method: dict[str, list[DetectionSample]] = {
        name: [] for name in (*comparators.keys(), "pg_ear")
    }
    diagnosis_by_method: dict[str, list[str]] = {
        name: [] for name in samples_by_method
    }

    plant, backend = _build_plant(
        fmu_path=fmu_path,
        stop_s=stop_s,
        input_modifier=modifier,
        noise_std_pu=noise_std_pu,
        seed=seed,
    )
    with plant:
        initial_state = plant.read_state()
        initial_measurement = initial_state.as_measurement()
        replay_reference = dict(initial_measurement)
        pipeline.reset(initial_measurement)
        for comp in comparators.values():
            comp.reset()

        previous_command = ControlCommand(
            load_torque_pu=reference_load,
            requested_speed_pu=1.0,
            cooling_flow_pu=1.0,
        )
        tick = 0
        while plant.current_time_s < stop_s - 1e-12:
            time_s = float(plant.current_time_s)
            actual_step = min(step_s, stop_s - time_s)
            observed = plant.read_state().as_measurement()
            attack_active = bool(
                attack_profile is not None and attack_profile.active(time_s)
            )
            command_attack = bool(
                attack_active
                and attack_profile is not None
                and attack_profile.kind in COMMAND_ATTACKS
            )
            measurement = (
                attack_measurement(
                    observed,
                    attack_profile,
                    time_s,
                    replay_measurement=replay_reference,
                )
                if attack_profile is not None
                else dict(observed)
            )

            result = pipeline.tick(measurement, previous_command, actual_step)
            net_score = network_command_score(previous_command)

            # Score PG-EAR (ours): alert only when persistent cyber diagnosis is raised.
            pg_alert = bool(result.cyber.alert and result.cyber.diagnosis == "cyber")
            samples_by_method["pg_ear"].append(
                DetectionSample(
                    tick=tick,
                    label=attack_active,
                    alert=pg_alert,
                    risk=float(result.cyber.risk_score),
                )
            )
            diagnosis_by_method["pg_ear"].append(result.cyber.diagnosis)

            for name, comp in comparators.items():
                ev = comp.evaluate(
                    measurement=result.twin_measurement,
                    estimate=result.estimate,
                    command=previous_command,
                    rated_speed_rpm=pipeline_cfg.rated_speed_rpm,
                    network_anomaly_score=net_score,
                    dt_s=actual_step,
                )
                samples_by_method[name].append(
                    DetectionSample(
                        tick=tick,
                        label=attack_active,
                        alert=bool(ev.alert),
                        risk=float(ev.risk_score),
                    )
                )
                diagnosis_by_method[name].append(ev.diagnosis)

            applied_command = (
                attack_command(result.command, attack_profile, time_s)
                if command_attack and attack_profile is not None
                else result.command
            )
            plant.send_command(applied_command)
            previous_command = applied_command
            plant.step(actual_step)
            tick += 1

    rows: list[dict[str, Any]] = []
    for method, samples in samples_by_method.items():
        summary = summarize_detection(samples, step_s=step_s)
        phys_controls = [
            idx
            for idx, sample in enumerate(samples)
            if physical_fault is not None and not sample.label
        ]
        phys_mis = (
            sum(1 for idx in phys_controls if diagnosis_by_method[method][idx] == "cyber")
            / len(phys_controls)
            if phys_controls
            else 0.0
        )
        rows.append(
            {
                "case": case["name"],
                "attack_kind": attack_kind or "",
                "physical_fault": physical_fault or "",
                "method": method,
                "plant_backend": backend,
                "precision": summary["precision"],
                "recall": summary["recall"],
                "f1": summary["f1"],
                "false_positive_rate": summary["false_positive_rate"],
                "roc_auc": summary["roc_auc"],
                "pr_auc": summary["pr_auc"],
                "detection_latency_s": summary["detection_latency_s"],
                "post_attack_false_alarms": summary["post_attack_false_alarms"],
                "false_alarms_per_hour": summary["false_alarms_per_hour"],
                "physical_fault_misclassification_rate": round(phys_mis, 6),
            }
        )
    return rows, backend


def run_closed_loop_prevention_case(
    *,
    case: dict[str, str | None],
    method: str,
    config: dict[str, Any],
    fmu_path: Path | None,
    stop_s: float = 120.0,
    step_s: float = 0.5,
    onset_s: float = 30.0,
    attack_duration_s: float = 60.0,
    fault_duration_s: float = 600.0,
    detector_overrides: dict[str, Any] | None = None,
    dwell_override: int | None = None,
) -> dict[str, Any]:
    """Run closed-loop prevention comparison using the exact cybersecurity metrics contract."""
    cfg = json.loads(json.dumps(config))
    if detector_overrides:
        cfg.setdefault("detection", {}).update(detector_overrides)

    attack_kind = case["attack_kind"]
    physical_fault = case["physical_fault"]
    motor = cfg["induction_motor_digital_twin"]
    safety = motor.get("safety", {})
    reference_load = float(safety.get("reference_load_pu", 1.0))
    hold_cycles = (
        int(dwell_override)
        if dwell_override is not None
        else max(0, int((cfg.get("detection") or {}).get("safe_state_hold_cycles", 8)))
    )

    use_pg_ear_boundary = method.startswith("pg_ear")
    signing_key = secrets.token_bytes(32)
    command_policy = CommandSecurityPolicy(
        signing_key=signing_key if use_pg_ear_boundary else None,
        require_signature=use_pg_ear_boundary,
    )
    state_policy = StateSecurityPolicy()
    pipeline_cfg = pipeline_config_from_yaml(cfg)
    pipeline = TwinPipeline(
        "constrained",
        pipeline_cfg,
        signing_key=signing_key if use_pg_ear_boundary else None,
    )

    comparator = None
    if method == "network_only":
        comparator = NetworkOnlyDetector(alert_threshold=pipeline_cfg.alert_threshold)
    elif method == "single_channel_cusum":
        comparator = SingleChannelCUSUMDetector(
            cusum_drift=pipeline_cfg.cusum_drift,
            cusum_threshold=pipeline_cfg.cusum_threshold,
            warmup_cycles=pipeline_cfg.warmup_cycles,
            persistence_cycles=pipeline_cfg.persistence_cycles,
        )
    elif method == "parity_space":
        comparator = ParitySpaceDetector(
            warmup_cycles=pipeline_cfg.warmup_cycles,
            max_identical_frames=pipeline_cfg.max_identical_frames,
        )
    elif method == "kl_divergence_twin":
        comparator = KLDivergenceTwinDetector(
            persistence_cycles=pipeline_cfg.persistence_cycles,
        )

    attack_profile = _attack_profile_from_config(
        attack_kind,
        onset_s=onset_s,
        attack_duration_s=attack_duration_s,
        config=cfg,
    )
    modifier = _make_fault_modifier(
        physical_fault,
        onset_s=onset_s,
        step_s=step_s,
        fault_duration_s=fault_duration_s,
        config=cfg,
    )
    plant, backend = _build_plant(
        fmu_path=fmu_path,
        stop_s=stop_s,
        input_modifier=modifier,
    )

    rows: list[dict[str, Any]] = []
    safe_state_until_tick = -1
    previous_command = ControlCommand(
        load_torque_pu=reference_load,
        requested_speed_pu=1.0,
        cooling_flow_pu=1.0,
    )

    with plant:
        initial_state = plant.read_state()
        initial_measurement = initial_state.as_measurement()
        replay_reference = dict(initial_measurement)
        last_accepted = dict(initial_measurement)
        pipeline.reset(initial_measurement)
        if use_pg_ear_boundary:
            state_policy.validate(initial_state)
        if comparator is not None:
            comparator.reset()

        tick = 0
        while plant.current_time_s < stop_s - 1e-12:
            time_s = float(plant.current_time_s)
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
            if use_pg_ear_boundary:
                try:
                    state_policy.validate(
                        _plant_state_with_measurement(observed_state, attacked)
                    )
                except CommandSecurityError:
                    telemetry_blocked = True
                    measurement = dict(last_accepted)
                else:
                    measurement = attacked
                    last_accepted = dict(attacked)
            else:
                measurement = attacked

            result = pipeline.tick(measurement, previous_command, actual_step)

            if method == "no_security":
                alert = False
                diagnosis = "none"
                risk_score = 0.0
            elif use_pg_ear_boundary:
                alert = bool(result.cyber.alert and result.cyber.diagnosis == "cyber")
                diagnosis = result.cyber.diagnosis
                risk_score = float(result.cyber.risk_score)
                if telemetry_blocked:
                    alert = True
                    diagnosis = "cyber"
            else:
                assert comparator is not None
                ev = comparator.evaluate(
                    measurement=result.twin_measurement,
                    estimate=result.estimate,
                    command=previous_command,
                    rated_speed_rpm=pipeline_cfg.rated_speed_rpm,
                    network_anomaly_score=network_command_score(previous_command),
                    dt_s=actual_step,
                )
                alert = bool(ev.alert)
                diagnosis = ev.diagnosis
                risk_score = float(ev.risk_score)

            attempted_command = (
                attack_command(result.command, attack_profile, time_s)
                if command_attack and attack_profile is not None
                else result.command
            )
            unsafe_command_attempt = bool(
                command_attack and attempted_command != result.command
            )
            command_blocked = False
            safe_state_applied = False
            applied_command = attempted_command

            if method != "no_security":
                if use_pg_ear_boundary:
                    try:
                        command_policy.validate(attempted_command)
                    except CommandSecurityError:
                        command_blocked = unsafe_command_attempt
                        applied_command = _safe_command(time_s, tick, signing_key)
                        command_policy.validate(applied_command)
                        safe_state_applied = True
                        safe_state_until_tick = max(
                            safe_state_until_tick, tick + hold_cycles
                        )
                    else:
                        if alert or tick < safe_state_until_tick:
                            applied_command = _safe_command(time_s, tick, signing_key)
                            command_policy.validate(applied_command)
                            safe_state_applied = True
                            safe_state_until_tick = max(
                                safe_state_until_tick, tick + hold_cycles
                            )
                            command_blocked = unsafe_command_attempt
                elif alert:
                    # Comparator prevention arm without cryptographic command boundary/dwell.
                    applied_command = _safe_command(time_s, tick, signing_key)
                    safe_state_applied = True
                    command_blocked = unsafe_command_attempt

            if command_blocked and unsafe_command_attempt:
                alert = True
                diagnosis = "cyber"

            truth = plant.read_simulation_evaluation().outputs
            attack_effective = bool(
                attack_active and not telemetry_blocked and not command_blocked
            )
            unsafe_prevented = bool(
                unsafe_command_attempt
                and method != "no_security"
                and (command_blocked or safe_state_applied)
            )
            rows.append(
                {
                    "tick": tick,
                    "time_s": time_s,
                    "scenario": case["name"],
                    "security_mode": method,
                    "physical_fault": physical_fault or "",
                    "attack_active": attack_active,
                    "detector_alert": alert,
                    "diagnosis": diagnosis,
                    "risk_score": risk_score,
                    "attack_effective": attack_effective,
                    "command_attack_attempt": unsafe_command_attempt,
                    "command_attack_blocked": command_blocked,
                    "unsafe_command_prevented": unsafe_prevented,
                    "telemetry_attack_blocked": telemetry_blocked,
                    "safe_state_applied": safe_state_applied,
                    "winding_temperature_truth_C": float(truth["T_winding_C"]),
                    "critical_temperature_C": float(safety.get("winding_critical_C", 120.0)),
                }
            )
            plant.send_command(applied_command)
            previous_command = applied_command
            plant.step(actual_step)
            tick += 1

    frame = pd.DataFrame.from_records(rows)
    metrics = compute_cybersecurity_metrics(frame, step_s=step_s)
    return {
        "case": case["name"],
        "attack_kind": attack_kind or "",
        "physical_fault": physical_fault or "",
        "method": method,
        "plant_backend": backend,
        **metrics,
    }


def _aggregate_method_summary(df: pd.DataFrame) -> pd.DataFrame:
    rows = []
    for method, group in df.groupby("method", sort=False):
        cyber = group[group["attack_kind"] != ""]
        phys = group[(group["physical_fault"] != "") & (group["attack_kind"] == "")]
        normal = group[(group["physical_fault"] == "") & (group["attack_kind"] == "")]
        rows.append(
            {
                "method": method,
                "cyber_mean_recall": round(float(cyber["recall"].mean()), 4),
                "cyber_mean_precision": round(float(cyber["precision"].mean()), 4),
                "cyber_mean_f1": round(float(cyber["f1"].mean()), 4),
                "cyber_mean_fpr": round(float(cyber["false_positive_rate"].mean()), 4),
                "cyber_mean_roc_auc": round(float(cyber["roc_auc"].dropna().mean()), 4),
                "cyber_mean_pr_auc": round(float(cyber["pr_auc"].dropna().mean()), 4),
                "cyber_mean_latency_s": round(
                    float(cyber["detection_latency_s"].dropna().mean())
                    if not cyber["detection_latency_s"].dropna().empty
                    else float("nan"),
                    4,
                ),
                "cyber_missed_attacks": int(cyber["detection_latency_s"].isna().sum()),
                "cyber_post_attack_false_alarms_total": int(
                    cyber["post_attack_false_alarms"].sum()
                ),
                "physical_fault_mean_fpr": round(
                    float(phys["false_positive_rate"].mean()), 4
                ),
                "physical_fault_misclassification_rate": round(
                    float(phys["physical_fault_misclassification_rate"].mean()), 4
                ),
                "normal_fpr": round(float(normal["false_positive_rate"].mean()), 4),
            }
        )
    return pd.DataFrame(rows)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Benchmark PG-EAR against existing baseline detectors and layer ablations."
    )
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--fmu", type=Path, default=DEFAULT_FMU)
    parser.add_argument("--stop", type=float, default=120.0)
    parser.add_argument("--step", type=float, default=0.5)
    parser.add_argument("--onset", type=float, default=30.0)
    parser.add_argument("--attack-duration", type=float, default=60.0)
    parser.add_argument("--fault-duration", type=float, default=600.0)
    parser.add_argument("--noise", type=float, default=0.0)
    parser.add_argument("--seeds", type=int, default=1)
    parser.add_argument(
        "--output-root",
        type=Path,
        default=ROOT / "results" / "benchmarks",
    )
    args = parser.parse_args()

    config = yaml.safe_load(args.config.read_text(encoding="utf-8")) or {}
    cases = _scenario_suite()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out_dir = (args.output_root / stamp).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    # 1. Detection-only head-to-head across all 18 scenarios x 6 detectors
    seed_count = max(1, int(args.seeds))
    det_rows: list[dict[str, Any]] = []
    seed_summaries: list[pd.DataFrame] = []
    backend = "python_surrogate"
    for seed in range(seed_count):
        seed_rows: list[dict[str, Any]] = []
        for case in cases:
            rows, backend = run_detection_comparison_case(
                case=case,
                config=config,
                fmu_path=args.fmu,
                stop_s=args.stop,
                step_s=args.step,
                onset_s=args.onset,
                attack_duration_s=args.attack_duration,
                fault_duration_s=args.fault_duration,
                noise_std_pu=args.noise,
                seed=seed,
            )
            for r in rows:
                r["seed"] = seed
            seed_rows.extend(rows)
        det_rows.extend(seed_rows)
        s_df = _aggregate_method_summary(pd.DataFrame(seed_rows))
        s_df["seed"] = seed
        seed_summaries.append(s_df)

    det_df = pd.DataFrame(det_rows)
    summary_df = _aggregate_method_summary(det_df)
    det_df.to_csv(out_dir / "detection_comparison.csv", index=False)
    summary_df.to_csv(out_dir / "summary_by_method.csv", index=False)

    if seed_count > 1:
        all_seed_df = pd.concat(seed_summaries, ignore_index=True)
        metric_cols = [
            "cyber_mean_recall",
            "cyber_mean_f1",
            "cyber_mean_fpr",
            "cyber_mean_roc_auc",
            "cyber_mean_latency_s",
            "physical_fault_misclassification_rate",
        ]
        ci_rows: list[dict[str, Any]] = []
        for method, grp in all_seed_df.groupby("method", sort=False):
            entry: dict[str, Any] = {"method": method, "seeds": seed_count}
            for col in metric_cols:
                vals = grp[col].dropna().astype(float)
                mean_v = float(vals.mean()) if not vals.empty else float("nan")
                std_v = float(vals.std(ddof=1)) if len(vals) > 1 else 0.0
                ci95_v = 1.96 * std_v / math.sqrt(len(vals)) if len(vals) > 1 else 0.0
                entry[f"{col}_mean"] = round(mean_v, 4)
                entry[f"{col}_ci95"] = round(ci95_v, 4)
            ci_rows.append(entry)
        ci_df = pd.DataFrame(ci_rows)
        ci_df.to_csv(out_dir / "multi_seed_summary.csv", index=False)

    # 2. Closed-loop prevention head-to-head across key scenarios
    prev_cases = [
        case
        for case in cases
        if case["name"]
        in {
            "normal",
            "cyber_unauthorized_command",
            "cyber_command_tampering",
            "cyber_sensor_spoofing",
            "cyber_replay",
            "cyber_false_data_injection",
            "cyber_gradual_manipulation",
            "physical_cooling_failure",
            "physical_sensor_freeze",
            "physical_sudden_overload",
            "combined_false_data_injection_cooling_failure",
        }
    ]
    prev_methods = (
        "no_security",
        "network_only",
        "single_channel_cusum",
        "parity_space",
        "kl_divergence_twin",
        "pg_ear_prevention",
    )
    prev_rows = [
        run_closed_loop_prevention_case(
            case=case,
            method=method,
            config=config,
            fmu_path=args.fmu,
            stop_s=args.stop,
            step_s=args.step,
            onset_s=args.onset,
            attack_duration_s=args.attack_duration,
            fault_duration_s=args.fault_duration,
        )
        for case in prev_cases
        for method in prev_methods
    ]
    prev_df = pd.DataFrame(prev_rows)
    prev_df.to_csv(out_dir / "prevention_comparison.csv", index=False)

    # 3. Leave-One-Layer-Out Ablation for PG-EAR
    ablation_variants: dict[str, tuple[dict[str, Any], int | None]] = {
        "pg_ear_full": ({}, None),
        "no_l3_sensor_jump": ({"max_sensor_rise_C_per_s": 1000.0}, None),
        "no_l3b_ramp_gate": ({"ramp_min_increase_pu": 1.0}, None),
        "no_l4_cusum_accum": ({"cusum_threshold": 1000.0}, None),
        "no_l5_safe_state_dwell": ({}, 0),
    }
    ablation_cases = [
        case
        for case in cases
        if case["name"]
        in {
            "cyber_sensor_spoofing",
            "cyber_gradual_manipulation",
            "physical_sudden_overload",
            "physical_sensor_bias",
        }
    ]
    ablation_rows = []
    for case in ablation_cases:
        for variant_name, (det_over, dwell_over) in ablation_variants.items():
            row = run_closed_loop_prevention_case(
                case=case,
                method=f"pg_ear_{variant_name}",
                config=config,
                fmu_path=args.fmu,
                stop_s=args.stop,
                step_s=args.step,
                onset_s=args.onset,
                attack_duration_s=args.attack_duration,
                fault_duration_s=args.fault_duration,
                detector_overrides=det_over,
                dwell_override=dwell_over,
            )
            row["variant"] = variant_name
            ablation_rows.append(row)
    ablation_df = pd.DataFrame(ablation_rows)
    ablation_df.to_csv(out_dir / "ablation_layers.csv", index=False)

    meta = {
        "plant_backend": backend,
        "stop_s": args.stop,
        "step_s": args.step,
        "onset_s": args.onset,
        "attack_duration_s": args.attack_duration,
        "cases": len(cases),
    }
    (out_dir / "metadata.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")

    print(f"Benchmark directory: {out_dir}")
    print(f"Plant backend: {backend}")
    print("\n=== AGGREGATE DETECTION COMPARISON ===")
    print(summary_df.to_string(index=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
