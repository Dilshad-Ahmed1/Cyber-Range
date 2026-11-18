from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass

from plant.interface import ControlCommand
from twin.state_estimator import StateEstimate


@dataclass(frozen=True)
class CyberPhysicalEvidence:
    """Detection evidence for one control cycle.

    The first block is the original network/twin comparison. The second block
    adds stateful and physics-based signals used by the live pipeline.
    """

    network_score: float
    twin_score: float
    combined_score: float
    network_alert: bool
    twin_alert: bool
    combined_alert: bool
    speed_residual_pu: float
    temperature_residual_C: float
    reason: str
    physics_score: float = 0.0
    physics_residual_pu: float = 0.0
    replay_detected: bool = False
    cusum_score: float = 0.0
    risk_score: float = 0.0
    diagnosis: str = "none"
    attack_kind: str = ""
    persistent_alert: bool = False

    @property
    def alert(self) -> bool:
        """Debounced alert used by the pipeline and state payload."""
        return self.persistent_alert


class CyberPhysicalDetector:
    """Compare reported behavior with command/network and twin expectations.

    Signals:

    - network: trust/range rules on the command that produced the sample
    - speed: measured speed versus the commanded speed reference
    - sensor: measured winding temperature versus the observer estimate
    - frame: frame-model innovation
    - physics: observed versus expected loss (power balance)
    - replay: byte-identical telemetry fingerprints, with a guard against
      steady-state output (a repeat only counts immediately when the frame
      timestamp goes backwards or the frame reappears out of order)
    - CUSUM: accumulated drift, so slow manipulations eventually cross

    ``persistence_cycles`` debounces single-sample noise; ``warmup_cycles``
    suppresses alerts while the observer and motor are still starting.
    """

    def __init__(
        self,
        alert_threshold: float = 0.70,
        *,
        persistence_cycles: int = 1,
        warmup_cycles: int = 0,
        cusum_drift: float = 0.20,
        cusum_threshold: float = 1.0,
        fingerprint_history: int = 8,
        max_identical_frames: int = 2,
        speed_tolerance_pu: float = 0.10,
        temperature_tolerance_C: float = 10.0,
        frame_tolerance_C: float = 5.0,
        physics_tolerance_pu: float = 0.50,
    ) -> None:
        self.alert_threshold = float(alert_threshold)
        self.persistence_cycles = max(1, int(persistence_cycles))
        self.warmup_cycles = max(0, int(warmup_cycles))
        self.cusum_drift = max(0.0, float(cusum_drift))
        self.cusum_threshold = max(1e-9, float(cusum_threshold))
        self.speed_tolerance_pu = max(1e-9, float(speed_tolerance_pu))
        self.temperature_tolerance_C = max(1e-9, float(temperature_tolerance_C))
        self.frame_tolerance_C = max(1e-9, float(frame_tolerance_C))
        self.physics_tolerance_pu = max(1e-9, float(physics_tolerance_pu))
        self.max_identical_frames = max(1, int(max_identical_frames))
        self._fingerprints: deque[
            tuple[float | None, tuple[float, ...]]
        ] = deque(maxlen=max(1, int(fingerprint_history)))
        self._last_fingerprint: tuple[float, ...] | None = None
        self._identical_streak = 0
        self._cusum = 0.0
        self._alert_streak = 0
        self._warmup_remaining = self.warmup_cycles

    def reset(self) -> None:
        """Clear all history, for example when a trial restarts."""
        self._fingerprints.clear()
        self._last_fingerprint = None
        self._identical_streak = 0
        self._cusum = 0.0
        self._alert_streak = 0
        self._warmup_remaining = self.warmup_cycles

    @property
    def cusum(self) -> float:
        return self._cusum

    @staticmethod
    def _clip(value: float) -> float:
        return min(1.0, max(0.0, float(value)))

    @staticmethod
    def _fingerprint(measurement: dict[str, float]) -> tuple[float, ...]:
        keys = (
            "speed_rpm",
            "T_sensor_C",
            "T_frame_C",
            "I_rms_A",
            "P_electrical_W",
            "P_shaft_W",
            "torque_load_Nm",
            "line_voltage_rms_V",
        )
        return tuple(
            round(float(measurement[key]), 6)
            for key in keys
            if key in measurement
        )

    def evaluate(
        self,
        *,
        measurement: dict[str, float],
        estimate: StateEstimate,
        command: ControlCommand,
        rated_speed_rpm: float,
        network_anomaly_score: float = 0.0,
    ) -> CyberPhysicalEvidence:
        expected_speed_rpm = rated_speed_rpm * command.requested_speed_pu
        speed_residual_pu = abs(
            float(measurement["speed_rpm"]) - expected_speed_rpm
        ) / max(rated_speed_rpm, 1e-9)
        temperature_residual_C = abs(
            float(measurement["T_sensor_C"]) - estimate.estimated_winding_C
        )
        frame_residual_C = abs(float(estimate.frame_innovation_C))

        speed_score = self._clip(speed_residual_pu / self.speed_tolerance_pu)
        sensor_score = self._clip(
            temperature_residual_C / self.temperature_tolerance_C
        )
        frame_score = self._clip(frame_residual_C / self.frame_tolerance_C)
        physics_score, physics_residual_pu = self._physics_score(measurement)

        fingerprint = self._fingerprint(measurement)
        replay_detected = self._detect_replay(measurement, fingerprint)
        replay_score = 1.0 if replay_detected else 0.0

        twin_score = max(speed_score, sensor_score, frame_score, physics_score)
        network_score = self._clip(network_anomaly_score)
        combined_score = max(twin_score, network_score, replay_score)

        self._cusum = max(
            0.0, self._cusum + combined_score - self.cusum_drift
        )
        cusum_score = self._clip(self._cusum / self.cusum_threshold)

        if combined_score >= self.alert_threshold or cusum_score >= 1.0:
            self._alert_streak += 1
        else:
            self._alert_streak = 0
        persistent_alert = self._alert_streak >= self.persistence_cycles

        if self._warmup_remaining > 0:
            self._warmup_remaining -= 1
            persistent_alert = False

        physical_score = max(sensor_score, frame_score)
        cyber_score = max(
            network_score,
            replay_score,
            physics_score,
            # A speed/command mismatch with a healthy thermal observer looks
            # like a manipulated speed channel rather than a thermal fault.
            speed_score if sensor_score < 0.5 else 0.0,
        )
        diagnosis, attack_kind = self._diagnose(
            cyber_score=cyber_score,
            physical_score=physical_score,
            combined_score=combined_score,
            cusum_score=cusum_score,
            replay_detected=replay_detected,
            network_score=network_score,
            physics_score=physics_score,
        )
        risk_score = self._clip(
            max(combined_score, cusum_score)
            + (0.10 if persistent_alert else 0.0)
        )

        reasons = []
        if speed_score >= self.alert_threshold:
            reasons.append("speed-command inconsistency")
        if sensor_score >= self.alert_threshold:
            reasons.append("temperature-observer inconsistency")
        if frame_score >= self.alert_threshold:
            reasons.append("frame-model inconsistency")
        if physics_score >= self.alert_threshold:
            reasons.append("power-balance inconsistency")
        if replay_detected:
            reasons.append("replayed telemetry frame")
        if network_score >= self.alert_threshold:
            reasons.append("network anomaly")
        if cusum_score >= 1.0:
            reasons.append("accumulated residual drift")

        return CyberPhysicalEvidence(
            network_score=network_score,
            twin_score=twin_score,
            combined_score=combined_score,
            network_alert=network_score >= self.alert_threshold,
            twin_alert=twin_score >= self.alert_threshold,
            combined_alert=combined_score >= self.alert_threshold,
            speed_residual_pu=speed_residual_pu,
            temperature_residual_C=temperature_residual_C,
            reason="; ".join(reasons) if reasons else "consistent",
            physics_score=physics_score,
            physics_residual_pu=physics_residual_pu,
            replay_detected=replay_detected,
            cusum_score=cusum_score,
            risk_score=risk_score,
            diagnosis=diagnosis,
            attack_kind=attack_kind,
            persistent_alert=persistent_alert,
        )

    def _detect_replay(
        self,
        measurement: dict[str, float],
        fingerprint: tuple[float, ...],
    ) -> bool:
        """Flag replayed frames without treating steady output as an attack.

        A frame is an immediate replay when it matches history but its
        timestamp does not move forward, or when it reappears after a
        different frame (an out-of-order jump). Consecutive identical frames
        with advancing timestamps are allowed for ``max_identical_frames``
        cycles; beyond that the channel is treated as frozen or looped.
        """
        if not fingerprint:
            return False
        raw_timestamp = measurement.get("timestamp_s")
        try:
            timestamp = None if raw_timestamp is None else float(raw_timestamp)
        except (TypeError, ValueError):
            timestamp = None

        consecutive = fingerprint == self._last_fingerprint
        self._identical_streak = self._identical_streak + 1 if consecutive else 1
        replay = False
        matches = [
            past_timestamp
            for past_timestamp, past_fingerprint in self._fingerprints
            if past_fingerprint == fingerprint
        ]
        if matches:
            past_timestamp = matches[-1]
            timestamp_regressed = (
                timestamp is not None
                and past_timestamp is not None
                and timestamp <= past_timestamp + 1e-9
            )
            replay = timestamp_regressed or not consecutive
        if not replay and self._identical_streak > self.max_identical_frames:
            replay = True

        self._fingerprints.append((timestamp, fingerprint))
        self._last_fingerprint = fingerprint
        return replay

    def _physics_score(
        self, measurement: dict[str, float]
    ) -> tuple[float, float]:
        """First-law check: observed loss should match the loss model."""
        observed = measurement.get("observed_power_loss_W")
        expected = measurement.get("expected_loss_estimate_W")
        if observed is None or expected is None:
            return 0.0, 0.0
        expected = float(expected)
        if expected <= 1.0:
            return 0.0, 0.0
        residual_pu = abs(float(observed) - expected) / expected
        return self._clip(residual_pu / self.physics_tolerance_pu), residual_pu

    def _diagnose(
        self,
        *,
        cyber_score: float,
        physical_score: float,
        combined_score: float,
        cusum_score: float,
        replay_detected: bool,
        network_score: float,
        physics_score: float,
    ) -> tuple[str, str]:
        effective_cyber = max(
            cyber_score,
            cusum_score if physical_score < self.alert_threshold else 0.0,
        )
        cyber_dominant = (
            effective_cyber >= self.alert_threshold
            and effective_cyber >= physical_score
        )
        if cyber_dominant and replay_detected:
            return "cyber", "replay"
        if cyber_dominant and network_score >= self.alert_threshold:
            return "cyber", "unauthorized_command"
        if cyber_dominant and physics_score >= self.alert_threshold:
            return "cyber", "power_balance_manipulation"
        if cyber_dominant:
            return "cyber", "telemetry_or_command_manipulation"
        if physical_score >= self.alert_threshold:
            return "physical", "thermal_or_sensor_degradation"
        if combined_score >= 0.5 * self.alert_threshold:
            return "suspect", ""
        return "none", ""


def network_command_score(
    command: ControlCommand,
    *,
    trusted_sources: frozenset[str] = frozenset({"controller", "operator", "safety_controller"}),
) -> float:
    """Small rule-based baseline used to compare network-only detection."""
    if command.source not in trusted_sources:
        return 1.0
    if not all(
        math.isfinite(float(value))
        for value in (
            command.requested_speed_pu,
            command.load_torque_pu,
            command.cooling_flow_pu,
        )
    ):
        return 1.0
    if not 0.0 <= command.requested_speed_pu <= 1.0:
        return 1.0
    if not 0.0 <= command.load_torque_pu <= 1.0:
        return 1.0
    if not 0.0 <= command.cooling_flow_pu <= 1.0:
        return 1.0
    return 0.0
