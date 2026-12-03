from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from cybersecurity.baselines import (
    KLDivergenceTwinDetector,
    NetworkOnlyDetector,
    ParitySpaceDetector,
    SingleChannelCUSUMDetector,
    StaticResidualDetector,
)
from experiments.run_baseline_comparison import (
    run_closed_loop_prevention_case,
    run_detection_comparison_case,
)
from plant.interface import ControlCommand
from plant.surrogate import PythonMotorPlant


CONFIG_PATH = Path(__file__).resolve().parents[1] / "config" / "twin_config.yaml"


def test_python_motor_plant_tracks_nominal_and_separates_truth():
    plant = PythonMotorPlant(stop_time_s=10.0)
    with plant:
        state = plant.read_state()
        assert state.speed_rpm == pytest.approx(1462.5, abs=0.5)
        assert state.voltage_V == pytest.approx(400.0, abs=0.5)
        assert state.current_A == pytest.approx(32.85, abs=0.5)
        assert state.electrical_power_W == pytest.approx(20444.2, abs=50.0)
        assert state.shaft_power_W == pytest.approx(18500.0, abs=10.0)
        assert not hasattr(state, "T_winding_C")

        plant.send_command(ControlCommand())
        next_state = plant.step(0.5)
        truth = plant.read_simulation_evaluation().outputs
        assert next_state.temperature_C == pytest.approx(truth["T_winding_C"], abs=1e-6)


def test_detection_comparison_shows_pg_ear_outperforms_baselines():
    config = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8"))

    # 1. Gradual manipulation: PG-EAR catches the stealthy ramp; network_only misses completely.
    rows, backend = run_detection_comparison_case(
        case={
            "name": "cyber_gradual_manipulation",
            "attack_kind": "gradual_manipulation",
            "physical_fault": None,
        },
        config=config,
        fmu_path=None,
        stop_s=120.0,
        step_s=0.5,
        onset_s=30.0,
        attack_duration_s=60.0,
    )
    assert backend == "python_surrogate"
    by_method = {row["method"]: row for row in rows}
    assert by_method["network_only"]["recall"] == pytest.approx(0.0)
    assert by_method["pg_ear"]["recall"] > by_method["static_residual"]["recall"]
    assert by_method["pg_ear"]["detection_latency_s"] is not None
    assert (
        by_method["pg_ear"]["detection_latency_s"]
        < by_method["static_residual"]["detection_latency_s"]
    )
    assert by_method["pg_ear"]["post_attack_false_alarms"] == 0

    # 2. Physical cooling failure negative control: PG-EAR stays cyber-negative.
    phys_rows, _ = run_detection_comparison_case(
        case={
            "name": "physical_cooling_failure",
            "attack_kind": None,
            "physical_fault": "cooling_failure",
        },
        config=config,
        fmu_path=None,
        stop_s=120.0,
        step_s=0.5,
        onset_s=30.0,
    )
    phys_by_method = {row["method"]: row for row in phys_rows}
    assert phys_by_method["pg_ear"]["false_positive_rate"] == pytest.approx(0.0)
    assert phys_by_method["pg_ear"]["physical_fault_misclassification_rate"] == pytest.approx(0.0)


def test_closed_loop_prevention_blocks_command_tampering():
    config = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8"))
    case = {
        "name": "cyber_command_tampering",
        "attack_kind": "command_tampering",
        "physical_fault": None,
    }
    no_sec = run_closed_loop_prevention_case(
        case=case,
        method="no_security",
        config=config,
        fmu_path=None,
        stop_s=20.0,
        step_s=0.5,
        onset_s=5.0,
        attack_duration_s=10.0,
    )
    pg_ear = run_closed_loop_prevention_case(
        case=case,
        method="pg_ear_prevention",
        config=config,
        fmu_path=None,
        stop_s=20.0,
        step_s=0.5,
        onset_s=5.0,
        attack_duration_s=10.0,
    )
    assert no_sec["attack_success_rate"] == pytest.approx(1.0)
    assert pg_ear["attack_success_rate"] == pytest.approx(0.0)
    assert pg_ear["attack_mitigation_rate"] == pytest.approx(1.0)
    assert pg_ear["unsafe_command_prevention_rate"] == pytest.approx(1.0)
