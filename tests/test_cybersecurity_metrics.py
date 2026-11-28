import json

import pandas as pd
import pytest

from analysis.cybersecurity_metrics import (
    compute_cybersecurity_metrics,
    main,
)


def test_cybersecurity_metrics_include_detection_and_prevention_rates():
    samples = pd.DataFrame(
        [
            {
                "tick": 0,
                "time_s": 0.0,
                "attack_active": False,
                "detector_alert": False,
                "attack_effective": False,
                "command_attack_attempt": False,
                "unsafe_command_prevented": False,
            },
            {
                "tick": 1,
                "time_s": 0.5,
                "attack_active": False,
                "detector_alert": True,
                "attack_effective": False,
                "command_attack_attempt": False,
                "unsafe_command_prevented": False,
            },
            {
                "tick": 2,
                "time_s": 1.0,
                "attack_active": True,
                "detector_alert": True,
                "attack_effective": True,
                "command_attack_attempt": True,
                "unsafe_command_prevented": True,
                "winding_temperature_truth_C": 121.0,
            },
            {
                "tick": 3,
                "time_s": 1.5,
                "attack_active": True,
                "detector_alert": False,
                "attack_effective": False,
                "command_attack_attempt": True,
                "unsafe_command_prevented": False,
                "winding_temperature_truth_C": 118.0,
            },
        ]
    )

    metrics = compute_cybersecurity_metrics(samples, step_s=0.5)

    assert metrics["precision"] == pytest.approx(0.5)
    assert metrics["recall"] == pytest.approx(0.5)
    assert metrics["f1"] == pytest.approx(0.5)
    assert metrics["false_positive_rate"] == pytest.approx(0.5)
    assert metrics["detection_latency_s"] == pytest.approx(0.0)
    assert metrics["attack_success_rate"] == pytest.approx(0.5)
    assert metrics["unsafe_command_prevention_rate"] == pytest.approx(0.5)
    assert metrics["unsafe_temperature_samples"] == 1
    assert metrics["peak_winding_temperature_C"] == pytest.approx(121.0)


def test_metrics_fail_explicitly_when_required_result_fields_are_missing():
    with pytest.raises(ValueError, match="missing columns"):
        compute_cybersecurity_metrics(pd.DataFrame([{"tick": 0}]))


def test_metrics_cli_ignores_campaign_comparison_csv(
    tmp_path,
    monkeypatch,
):
    results = pd.DataFrame(
        [
            {
                "tick": 0,
                "time_s": 0.0,
                "attack_active": False,
                "detector_alert": False,
                "attack_effective": False,
                "command_attack_attempt": False,
                "unsafe_command_prevented": False,
            }
        ]
    )
    results.to_csv(tmp_path / "normal_no_security.csv", index=False)
    (tmp_path / "comparison.csv").write_text(
        "scenario,security_mode\nnormal,no_security\n",
        encoding="utf-8",
    )
    output = tmp_path / "metrics.json"
    monkeypatch.setattr(
        "sys.argv",
        [
            "cybersecurity_metrics",
            str(tmp_path),
            "--output",
            str(output),
        ],
    )

    assert main() == 0
    reports = json.loads(output.read_text(encoding="utf-8"))
    assert [report["file"] for report in reports] == ["normal_no_security.csv"]
