import pytest

from cybersecurity.cyber_attacks import (
    CyberAttackKind,
    CyberAttackProfile,
    attack_command,
    attack_measurement,
)
from cybersecurity.digital_twin_detector import CyberPhysicalDetector
from cybersecurity.metrics import DetectionSample, summarize_detection
from plant.interface import ControlCommand
from server.live_server import LiveSession
from server.twin_pipeline import TwinPipeline
from twin.state_estimator import StateEstimate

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


def _estimate(winding_C: float = 90.0, frame_innovation_C: float = 0.0) -> StateEstimate:
    return StateEstimate(winding_C, 78.0, 0.1, 0.0, frame_innovation_C, 0.0)


def _measurement(**overrides) -> dict[str, float]:
    values = dict(MEASUREMENT)
    values.update(
        {
            "observed_power_loss_W": values["P_electrical_W"] - values["P_shaft_W"],
            "expected_loss_estimate_W": values["P_electrical_W"] - values["P_shaft_W"],
        }
    )
    values.update(overrides)
    return values


def _detector(**kwargs) -> CyberPhysicalDetector:
    return CyberPhysicalDetector(**kwargs)


def test_physics_invariant_detects_value_manipulation_in_range():
    detector = _detector()
    estimate = _estimate()
    command = ControlCommand(requested_speed_pu=1.0)
    # Speed and temperature stay plausible; only the power balance is broken.
    measurement = _measurement(
        expected_loss_estimate_W=1500.0,
        observed_power_loss_W=6000.0,
    )

    evidence = detector.evaluate(
        measurement=measurement,
        estimate=estimate,
        command=command,
        rated_speed_rpm=1462.5,
    )

    assert evidence.physics_score == 1.0
    assert evidence.twin_alert is True
    assert evidence.diagnosis == "cyber"
    assert evidence.attack_kind == "power_balance_manipulation"


def test_replayed_telemetry_is_detected_by_fingerprint():
    detector = _detector()
    estimate = _estimate()
    command = ControlCommand(requested_speed_pu=1.0)
    measurement = _measurement()

    evidence = None
    for index in range(3):
        evidence = detector.evaluate(
            measurement={**measurement, "timestamp_s": 0.5 * index},
            estimate=estimate,
            command=command,
            rated_speed_rpm=1462.5,
        )

    assert evidence is not None
    assert evidence.replay_detected is True
    assert "replayed telemetry frame" in evidence.reason
    assert evidence.diagnosis == "cyber"
    assert evidence.attack_kind == "replay"


def test_steady_output_is_not_flagged_as_replay_before_tolerance():
    detector = _detector(max_identical_frames=2)
    command = ControlCommand(requested_speed_pu=1.0)

    first = detector.evaluate(
        measurement={**_measurement(), "timestamp_s": 0.0},
        estimate=_estimate(),
        command=command,
        rated_speed_rpm=1462.5,
    )
    second = detector.evaluate(
        measurement={**_measurement(), "timestamp_s": 0.5},
        estimate=_estimate(),
        command=command,
        rated_speed_rpm=1462.5,
    )

    assert first.replay_detected is False
    assert second.replay_detected is False


def test_stale_timestamp_replay_is_detected_immediately():
    detector = _detector()
    command = ControlCommand(requested_speed_pu=1.0)

    original = {**_measurement(), "timestamp_s": 10.0}
    detector.evaluate(
        measurement=original,
        estimate=_estimate(),
        command=command,
        rated_speed_rpm=1462.5,
    )
    detector.evaluate(
        measurement={**_measurement(speed_rpm=1460.0), "timestamp_s": 10.5},
        estimate=_estimate(),
        command=command,
        rated_speed_rpm=1462.5,
    )
    evidence = detector.evaluate(
        measurement=original,
        estimate=_estimate(),
        command=command,
        rated_speed_rpm=1462.5,
    )

    assert evidence.replay_detected is True
    assert evidence.diagnosis == "cyber"
    assert evidence.attack_kind == "replay"


def test_frozen_sensor_is_not_mistaken_for_a_full_frame_replay():
    detector = _detector()
    command = ControlCommand(requested_speed_pu=1.0)
    evidence = None
    for index in range(6):
        evidence = detector.evaluate(
            measurement={
                **_measurement(
                    T_sensor_C=90.0,
                    speed_rpm=1462.5 + 0.1 * index,
                ),
                "timestamp_s": 0.5 * index,
            },
            estimate=_estimate(),
            command=command,
            rated_speed_rpm=1462.5,
        )

    assert evidence is not None
    assert evidence.replay_detected is False
    assert evidence.diagnosis != "cyber"


def test_cusum_catches_slow_drift_below_threshold():
    detector = _detector(
        alert_threshold=0.70,
        persistence_cycles=1,
        cusum_drift=0.10,
        cusum_threshold=2.0,
    )
    command = ControlCommand(requested_speed_pu=1.0)
    # Each sample scores 0.5 on speed: below the 0.70 alert threshold but
    # above the CUSUM drift allowance, so only accumulation crosses.
    drifted = _measurement(speed_rpm=1462.5 - 0.05 * 1462.5)

    alerts = [
        detector.evaluate(
            measurement={**drifted, "T_sensor_C": 90.0 + 0.1 * index},
            estimate=_estimate(),
            command=command,
            rated_speed_rpm=1462.5,
        )
        for index in range(12)
    ]

    assert alerts[0].combined_alert is False
    assert alerts[-1].cusum_score >= 1.0
    assert alerts[-1].diagnosis == "cyber"
    assert "accumulated residual drift" in alerts[-1].reason


def test_persistence_debounces_a_single_sample():
    detector = _detector(persistence_cycles=3)
    command = ControlCommand(requested_speed_pu=1.0)
    spiked = _measurement(speed_rpm=800.0)

    evidence = detector.evaluate(
        measurement=spiked,
        estimate=_estimate(),
        command=command,
        rated_speed_rpm=1462.5,
    )

    assert evidence.combined_alert is True
    assert evidence.persistent_alert is False
    assert evidence.alert is False


def test_warmup_suppresses_startup_alerts():
    detector = _detector(warmup_cycles=2, persistence_cycles=1)
    command = ControlCommand(requested_speed_pu=1.0)
    zero_speed = _measurement(speed_rpm=0.0)

    first = detector.evaluate(
        measurement=zero_speed,
        estimate=_estimate(),
        command=command,
        rated_speed_rpm=1462.5,
    )
    second = detector.evaluate(
        measurement={**zero_speed, "T_sensor_C": 90.5},
        estimate=_estimate(),
        command=command,
        rated_speed_rpm=1462.5,
    )

    assert first.alert is False
    assert second.alert is False


def test_physical_thermal_fault_is_not_labelled_cyber():
    detector = _detector()
    evidence = detector.evaluate(
        measurement=_measurement(T_sensor_C=130.0),
        estimate=_estimate(winding_C=100.0),
        command=ControlCommand(requested_speed_pu=1.0),
        rated_speed_rpm=1462.5,
    )

    assert evidence.diagnosis == "physical"
    assert evidence.attack_kind == "thermal_or_sensor_degradation"


def test_detection_metrics_report_confusion_latency_and_f1():
    samples = [
        DetectionSample(tick=0, label=False, alert=False),
        DetectionSample(tick=1, label=False, alert=True),
        DetectionSample(tick=2, label=True, alert=False),
        DetectionSample(tick=3, label=True, alert=True),
        DetectionSample(tick=4, label=True, alert=True),
    ]

    summary = summarize_detection(samples)

    assert summary["true_positive"] == 2
    assert summary["false_positive"] == 1
    assert summary["false_negative"] == 1
    assert summary["detection_latency_ticks"] == 1
    assert summary["precision"] == pytest.approx(2 / 3, abs=1e-6)
    assert summary["recall"] == pytest.approx(2 / 3, abs=1e-6)
    assert summary["f1"] == pytest.approx(2 / 3, abs=1e-6)


def test_pipeline_emits_cyber_evidence_every_cycle():
    pipeline = TwinPipeline(controller_name="constrained")
    pipeline.reset(dict(MEASUREMENT))

    result = pipeline.tick(dict(MEASUREMENT), ControlCommand(), 0.5)

    assert result.cyber.diagnosis in {"none", "suspect"}
    assert 0.0 <= result.cyber.risk_score <= 1.0
    assert result.cyber.reason


def test_live_session_applies_and_labels_telemetry_attack():
    session = LiveSession()
    session.step_s = 0.5
    session.cyber_profile = CyberAttackProfile(
        kind=CyberAttackKind.SENSOR_SPOOFING,
        start_time_s=1.0,
        magnitude=12.0,
        duration_s=10.0,
    )

    before = session._apply_measurement_attack(dict(MEASUREMENT), 0.5)
    after = session._apply_measurement_attack(dict(MEASUREMENT), 2.0)

    assert before["T_sensor_C"] == MEASUREMENT["T_sensor_C"]
    assert after["T_sensor_C"] == MEASUREMENT["T_sensor_C"] + 12.0


def test_live_replay_resends_one_fixed_historical_frame():
    session = LiveSession()
    session.step_s = 0.5
    for index in range(24):
        session._apply_measurement_attack(
            {**MEASUREMENT, "timestamp_s": float(index)}, 0.0
        )
    session.cyber_profile = CyberAttackProfile(
        kind=CyberAttackKind.REPLAY,
        start_time_s=20.0,
        magnitude=0.0,
        duration_s=5.0,
    )

    first = session._apply_measurement_attack(
        {**MEASUREMENT, "timestamp_s": 20.0}, 20.0
    )
    second = session._apply_measurement_attack(
        {**MEASUREMENT, "timestamp_s": 20.5}, 20.5
    )

    assert first == second
    assert first["timestamp_s"] < 20.0


def test_live_session_command_tampering_keeps_trusted_source():
    profile = CyberAttackProfile(
        kind=CyberAttackKind.COMMAND_TAMPERING,
        start_time_s=0.0,
        magnitude=0.3,
        duration_s=10.0,
    )
    command = ControlCommand(load_torque_pu=0.5, source="controller")

    tampered = attack_command(command, profile, 1.0)

    assert tampered.load_torque_pu == pytest.approx(0.8)
    assert tampered.source == "controller"
    assert tampered.metadata["cyber_attack"] == "command_tampering"


def test_attack_measurement_never_leaks_truth_channels():
    profile = CyberAttackProfile(
        kind=CyberAttackKind.FALSE_DATA_INJECTION,
        start_time_s=0.0,
        magnitude=250.0,
        duration_s=10.0,
    )
    attacked = attack_measurement(dict(MEASUREMENT), profile, 1.0)

    assert attacked["speed_rpm"] == MEASUREMENT["speed_rpm"] + 250.0
    assert not any(key.startswith("truth_") for key in attacked)
