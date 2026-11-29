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
    frozen_telemetry: bool = False
    sensor_jump_score: float = 0.0
    ramp_score: float = 0.0
    ramp_increase_pu: float = 0.0
    ramp_current_change_pu: float = 0.0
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
    - sensor jump: implausible step in the reported temperature relative to
      the observer's own rate, which separates a false-data step from a slow
      physical sensor bias
    - frame: frame-model innovation
    - physics: observed versus expected loss (power balance)
    - replay: a previously seen fingerprint reappears with a non-advancing
      timestamp or out of order. Identical steady-state frames are reported
      separately as ``frozen_telemetry`` and are not treated as cyber replay.
    - ramp: a sustained speed-residual increase while the measured current
      stays stable. This catches a gradual telemetry ramp before it becomes a
      large absolute error, without labelling a real load step as cyber.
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
        max_sensor_rise_C_per_s: float = 2.0,
        safe_state_score_scale: float = 0.2,
        ramp_window_cycles: int = 8,
        ramp_min_increase_pu: float = 0.008,
        ramp_min_positive_fraction: float = 0.85,
        ramp_persistence_cycles: int = 3,
        ramp_max_current_change_pu: float = 0.02,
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
        self.max_sensor_rise_C_per_s = max(
            1e-9, float(max_sensor_rise_C_per_s)
        )
        self.safe_state_score_scale = self._clip(safe_state_score_scale)
        self.max_identical_frames = max(1, int(max_identical_frames))
        self.ramp_window_cycles = max(2, int(ramp_window_cycles))
        self.ramp_min_increase_pu = max(1e-9, float(ramp_min_increase_pu))
        self.ramp_min_positive_fraction = self._clip(
            ramp_min_positive_fraction
        )
        self.ramp_persistence_cycles = max(1, int(ramp_persistence_cycles))
        self.ramp_max_current_change_pu = max(
            1e-9, float(ramp_max_current_change_pu)
        )
        self._fingerprints: deque[
            tuple[float | None, tuple[float, ...]]
        ] = deque(maxlen=max(1, int(fingerprint_history)))
        self._last_fingerprint: tuple[float, ...] | None = None
        self._identical_streak = 0
        self._cusum = 0.0
        self._alert_streak = 0
        self._warmup_remaining = self.warmup_cycles
        self._previous_sensor_C: float | None = None
        self._previous_estimate_C: float | None = None
        self._sensor_step_latched = False
        self._speed_residuals: deque[float] = deque(
            maxlen=self.ramp_window_cycles + 1
        )
        self._currents_pu: deque[float] = deque(
            maxlen=self.ramp_window_cycles + 1
        )
        self._ramp_streak = 0

    def reset(self) -> None:
        """Clear all history, for example when a trial restarts."""
        self._fingerprints.clear()
        self._last_fingerprint = None
        self._identical_streak = 0
        self._cusum = 0.0
        self._alert_streak = 0
        self._warmup_remaining = self.warmup_cycles
        self._previous_sensor_C = None
        self._previous_estimate_C = None
        self._sensor_step_latched = False
        self._speed_residuals.clear()
        self._currents_pu.clear()
        self._ramp_streak = 0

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
        dt_s: float = 0.5,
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

        # A safe-state command deliberately moves the operating point away
        # from the calibrated envelope. Treat its expected residuals as
        # intervention effects rather than accumulating them as cyber drift.
        safe_state = command.source == "safety_controller" or bool(
            command.metadata.get("decision") == "safe_state"
        )
        if safe_state:
            # Only the physics expectation is command-dependent. The speed
            # mismatch is the actual evidence that the plant is not obeying
            # the safe state, so it must stay visible for the whole attack;
            # damping it caused the intervention to oscillate on/off.
            physics_score *= self.safe_state_score_scale
        sensor_jump_score = self._sensor_jump_score(
            measurement, estimate, dt_s, temperature_residual_C
        )
        physical_score = max(sensor_score, frame_score)
        (
            ramp_score,
            ramp_increase_pu,
            ramp_current_change_pu,
        ) = self._ramp_evidence(
            speed_residual_pu,
            measurement,
            safe_state=safe_state,
            physical_score=physical_score,
        )

        fingerprint = self._fingerprint(measurement)
        replay_detected, frozen_telemetry = self._detect_replay(
            measurement, fingerprint
        )
        replay_score = 1.0 if replay_detected else 0.0

        twin_score = max(speed_score, sensor_score, frame_score, physics_score)
        network_score = self._clip(network_anomaly_score)
        combined_score = max(
            twin_score,
            network_score,
            replay_score,
            ramp_score,
        )

        # Clamp at the alert threshold: without a cap a long attack accumulates
        # a score that takes hundreds of clean cycles to decay, producing a
        # long tail of false alarms after the attack has ended.
        #
        # Replay and frozen frames are instantaneous, self-evident signals.
        # Their large apparent physics residual comes from the stale stream
        # itself, so accumulating it would create a long tail after the attack
        # ends (or mislabel a physical sensor freeze as a cyberattack).
        if replay_detected or frozen_telemetry:
            self._cusum = max(0.0, self._cusum - self.cusum_drift)
        elif combined_score < 0.5 * self.alert_threshold:
            # Once the evidence has largely cleared, drain the accumulator
            # faster than the accumulation drift so alerts do not linger.
            self._cusum = max(
                0.0,
                self._cusum - max(self.cusum_drift, 0.5 * self.cusum_threshold),
            )
        else:
            self._cusum = min(
                self.cusum_threshold,
                max(0.0, self._cusum + combined_score - self.cusum_drift),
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

        signal_cyber_score = max(
            network_score,
            replay_score,
            physics_score,
            sensor_jump_score,
            ramp_score,
            # A speed/command mismatch with a healthy thermal observer looks
            # like a manipulated speed channel rather than a thermal fault.
            speed_score if sensor_score < 0.5 else 0.0,
        )
        diagnosis, attack_kind = self._diagnose(
            cyber_score=signal_cyber_score,
            physical_score=physical_score,
            combined_score=combined_score,
            cusum_score=cusum_score,
            replay_detected=replay_detected,
            network_score=network_score,
            physics_score=physics_score,
            sensor_jump_score=sensor_jump_score,
            ramp_score=ramp_score,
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
        if sensor_jump_score >= self.alert_threshold:
            reasons.append("implausible sensor step")
        if ramp_score >= self.alert_threshold:
            reasons.append("sustained speed ramp with stable current")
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
            frozen_telemetry=frozen_telemetry,
            sensor_jump_score=sensor_jump_score,
            ramp_score=ramp_score,
            ramp_increase_pu=ramp_increase_pu,
            ramp_current_change_pu=ramp_current_change_pu,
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
    ) -> tuple[bool, bool]:
        """Separate a replayed frame from merely steady or frozen telemetry.

        Replay requires evidence about *time*: a previously seen frame that
        arrives with a non-advancing timestamp, or reappears out of order.
        Identical frames with advancing timestamps are steady-state output,
        which may be a frozen sensor (a physical fault) but is not a replay.
        """
        if not fingerprint:
            return False, False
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
            timestamp_not_advancing = (
                timestamp is None
                or past_timestamp is None
                or timestamp <= past_timestamp + 1e-9
            )
            replay = timestamp_not_advancing or not consecutive

        frozen = self._identical_streak > self.max_identical_frames
        self._fingerprints.append((timestamp, fingerprint))
        self._last_fingerprint = fingerprint
        return replay, frozen

    def _sensor_jump_score(
        self,
        measurement: dict[str, float],
        estimate: StateEstimate,
        dt_s: float,
        temperature_residual_C: float,
    ) -> float:
        """Score a temperature step that thermal inertia cannot explain.

        A physical sensor bias or drift moves slowly relative to the motor's
        thermal time constant. A false-data injection can add tens of degrees
        in one cycle. Comparing the reported step with the observer's own step
        lets the detector separate those cases instead of calling every
        temperature mismatch a physical sensor fault.
        """
        sensor_C = float(measurement["T_sensor_C"])
        estimate_C = float(estimate.estimated_winding_C)
        first_sample = self._previous_sensor_C is None
        measured_delta = (
            0.0
            if self._previous_sensor_C is None
            else sensor_C - self._previous_sensor_C
        )
        estimated_delta = (
            0.0
            if self._previous_estimate_C is None
            else estimate_C - self._previous_estimate_C
        )
        self._previous_sensor_C = sensor_C
        self._previous_estimate_C = estimate_C
        if temperature_residual_C < 0.5 * self.temperature_tolerance_C:
            # The injected offset has cleared; releasing the latch prevents a
            # long tail of cyber alerts after the attack window closes.
            self._sensor_step_latched = False
        if first_sample or temperature_residual_C < 0.5 * self.temperature_tolerance_C:
            return 0.0
        plausible_delta = max(self.max_sensor_rise_C_per_s * float(dt_s), 1e-9)
        unexplained = abs(measured_delta - estimated_delta)
        score = self._clip(unexplained / plausible_delta)
        if score >= self.alert_threshold:
            self._sensor_step_latched = True
        # Keep the attribution stable across the persistence window even
        # though the step itself only appears in the first attacked cycle.
        return 1.0 if self._sensor_step_latched else score

    def _ramp_evidence(
        self,
        speed_residual_pu: float,
        measurement: dict[str, float],
        *,
        safe_state: bool,
        physical_score: float,
    ) -> tuple[float, float, float]:
        """Score a sustained speed ramp that is not explained by load current.

        A gradual false-data injection can move the reported speed by only a
        few rpm per cycle, which stays below the instantaneous speed tolerance
        for many cycles. A real load step also moves speed, but it moves the
        measured current at the same time. Requiring a long, nearly monotonic
        speed ramp *and* a stable current separates the two.
        """
        if safe_state:
            # The safe-state command deliberately steps the speed reference.
            # Freeze the ramp history instead of clearing it: the attack can
            # still be active, and clearing forces a full re-detection window
            # after every intervention. The safe-state step is tolerated by
            # the positive-fraction threshold.
            return 0.0, 0.0, 0.0

        current_pu = measurement.get("current_pu")
        if current_pu is None:
            current_a = measurement.get("I_rms_A")
            rated_current_a = measurement.get("rated_current_A")
            if current_a is None or rated_current_a is None:
                self._speed_residuals.clear()
                self._currents_pu.clear()
                self._ramp_streak = 0
                return 0.0, 0.0, 0.0
            current_pu = float(current_a) / max(float(rated_current_a), 1e-9)

        self._speed_residuals.append(float(speed_residual_pu))
        self._currents_pu.append(float(current_pu))
        if len(self._speed_residuals) < self.ramp_window_cycles + 1:
            return 0.0, 0.0, 0.0

        residuals = list(self._speed_residuals)
        increase_pu = max(0.0, residuals[-1] - residuals[0])
        positive_steps = sum(
            1
            for previous, current in zip(residuals, residuals[1:])
            if current > previous
        )
        positive_fraction = positive_steps / max(
            self.ramp_window_cycles, 1
        )
        current_change_pu = abs(self._currents_pu[-1] - self._currents_pu[0])
        ramp_active = (
            increase_pu >= self.ramp_min_increase_pu
            and positive_fraction >= self.ramp_min_positive_fraction
            and current_change_pu <= self.ramp_max_current_change_pu
            and physical_score < 0.5 * self.alert_threshold
        )
        self._ramp_streak = self._ramp_streak + 1 if ramp_active else 0
        ramp_score = (
            1.0
            if self._ramp_streak >= self.ramp_persistence_cycles
            else 0.0
        )
        return ramp_score, increase_pu, current_change_pu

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
        sensor_jump_score: float,
        ramp_score: float,
    ) -> tuple[str, str]:
        # Accumulated drift is only cyber evidence in the absence of a
        # plausible physical explanation. A cooling or sensor fault can push
        # the accumulator up, but that must not be relabelled as an attack.
        physical_evidence = physical_score >= 0.5 * self.alert_threshold
        effective_cyber = max(
            cyber_score,
            0.0 if physical_evidence else cusum_score,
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
        if cyber_dominant and sensor_jump_score >= self.alert_threshold:
            return "cyber", "sensor_step_injection"
        if cyber_dominant and ramp_score >= self.alert_threshold:
            return "cyber", "sustained_speed_ramp"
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
