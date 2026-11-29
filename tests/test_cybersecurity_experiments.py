from pathlib import Path

import pytest

from experiments.experiment_runner import SECURITY_MODES, run_experiment
from experiments.run_cyber_campaign import campaign_cases


ROOT = Path(__file__).resolve().parents[1]
FMU = ROOT / "models" / "InductionMotorDigitalTwin18kW.fmu"
CONFIG = ROOT / "config" / "twin_config.yaml"


def test_core_campaign_covers_normal_attack_physical_and_combined_cases():
    cases = campaign_cases("core")

    assert [case["name"] for case in cases] == [
        "normal",
        "cyber_command_tampering",
        "physical_cooling_failure",
        "combined_false_data_cooling_failure",
    ]
    assert len(SECURITY_MODES) == 3


def test_proposed_mode_blocks_tampered_commands_in_fmu_simulation():
    if not FMU.is_file():
        pytest.skip("Export the induction-motor FMU to run this integration test.")

    frame, metrics, audit = run_experiment(
        fmu_path=FMU,
        attack_kind="command_tampering",
        security_mode="detection_and_prevention",
        stop_s=2.0,
        step_s=0.5,
        onset_s=0.0,
        attack_duration_s=1.0,
        config_path=CONFIG,
    )

    assert frame["command_attack_attempt"].any()
    assert frame["command_attack_blocked"].any()
    assert metrics["unsafe_command_prevention_rate"] == pytest.approx(1.0)
    assert metrics["attack_success_rate"] == pytest.approx(0.0)
    assert metrics["attack_mitigation_rate"] == pytest.approx(1.0)
    # A blocked command is a detection event at the command boundary; the
    # twin never sees a plant effect to detect in this short prevented run.
    assert frame["detector_alert"].any()
    assert metrics["recall"] == pytest.approx(1.0)
    assert any(event["decision"] == "deny" for event in audit)
    assert any(event["decision"] == "fail_safe" for event in audit)
