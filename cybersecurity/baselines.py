from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass

from cybersecurity.digital_twin_detector import network_command_score
from plant.interface import ControlCommand
from twin.state_estimator import StateEstimate


@dataclass(frozen=True)
class BaselineEvidence:
    """Detection output shared by all comparator detectors."""

    detector_name: str
    alert: bool
    risk_score: float
    diagnosis: str
    reason: str


def _clip01(value: float) -> float:
    return min(1.0, max(0.0, float(value)))


def _core_residuals(
    *,
    measurement: dict[str, float],
    estimate: StateEstimate,
    command: ControlCommand,
    rated_speed_rpm: float,
    speed_tolerance_pu: float = 0.10,
    temperature_tolerance_C: float = 10.0,
    frame_tolerance_C: float = 5.0,
    physics_tolerance_pu: float = 0.50,
) -> dict[str, float]:
    expected_speed_rpm = rated_speed_rpm * float(command.requested_speed_pu)
    speed_residual_pu = abs(
        float(measurement["speed_rpm"]) - expected_speed_rpm
    ) / max(rated_speed_rpm, 1e-9)
    temperature_residual_C = abs(
        float(measurement["T_sensor_C"]) - float(estimate.estimated_winding_C)
    )
    frame_residual_C = abs(float(estimate.frame_innovation_C))

    observed_loss = measurement.get("observed_power_loss_W")
    expected_loss = measurement.get("expected_loss_estimate_W")
    if observed_loss is not None and expected_loss is not None and float(expected_loss) > 1.0:
        physics_residual_pu = abs(float(observed_loss) - float(expected_loss)) / float(expected_loss)
    else:
        physics_residual_pu = 0.0

    speed_score = _clip01(speed_residual_pu / speed_tolerance_pu)
    sensor_score = _clip01(temperature_residual_C / temperature_tolerance_C)
    frame_score = _clip01(frame_residual_C / frame_tolerance_C)
    physics_score = _clip01(physics_residual_pu / physics_tolerance_pu)
    return {
        "speed_residual_pu": speed_residual_pu,
        "temperature_residual_C": temperature_residual_C,
        "frame_residual_C": frame_residual_C,
        "physics_residual_pu": physics_residual_pu,
        "speed_score": speed_score,
        "sensor_score": sensor_score,
        "frame_score": frame_score,
        "physics_score": physics_score,
        "twin_score": max(speed_score, sensor_score, frame_score, physics_score),
    }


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


class NetworkOnlyDetector:
    """Command-boundary rule baseline (network/command allowlist & range only)."""

    name = "network_only"

    def __init__(self, alert_threshold: float = 0.70) -> None:
        self.alert_threshold = float(alert_threshold)

    def reset(self) -> None:
        return None

    def evaluate(
        self,
        *,
        measurement: dict[str, float],
        estimate: StateEstimate,
        command: ControlCommand,
        rated_speed_rpm: float,
        network_anomaly_score: float | None = None,
        dt_s: float = 0.5,
    ) -> BaselineEvidence:
        del measurement, estimate, rated_speed_rpm, dt_s
        score = (
            _clip01(network_anomaly_score)
            if network_anomaly_score is not None
            else network_command_score(command)
        )
        alert = score >= self.alert_threshold
        return BaselineEvidence(
            detector_name=self.name,
            alert=alert,
            risk_score=score,
            diagnosis="cyber" if alert else "none",
            reason="network command rule violation" if alert else "command rules ok",
        )


class StaticResidualDetector:
    """Single-cycle twin residual thresholding without sequential/attribution logic."""

    name = "static_residual"

    def __init__(
        self,
        alert_threshold: float = 0.70,
        *,
        persistence_cycles: int = 2,
        warmup_cycles: int = 4,
    ) -> None:
        self.alert_threshold = float(alert_threshold)
        self.persistence_cycles = max(1, int(persistence_cycles))
        self.warmup_cycles = max(0, int(warmup_cycles))
        self._streak = 0
        self._warmup_remaining = self.warmup_cycles

    def reset(self) -> None:
        self._streak = 0
        self._warmup_remaining = self.warmup_cycles

    def evaluate(
        self,
        *,
        measurement: dict[str, float],
        estimate: StateEstimate,
        command: ControlCommand,
        rated_speed_rpm: float,
        network_anomaly_score: float = 0.0,
        dt_s: float = 0.5,
    ) -> BaselineEvidence:
        del dt_s
        res = _core_residuals(
            measurement=measurement,
            estimate=estimate,
            command=command,
            rated_speed_rpm=rated_speed_rpm,
        )
        combined = max(res["twin_score"], _clip01(network_anomaly_score))
        if combined >= self.alert_threshold:
            self._streak += 1
        else:
            self._streak = 0
        alert = self._streak >= self.persistence_cycles
        if self._warmup_remaining > 0:
            self._warmup_remaining -= 1
            alert = False
        return BaselineEvidence(
            detector_name=self.name,
            alert=alert,
            risk_score=combined,
            diagnosis="cyber" if alert else "none",
            reason="static residual threshold exceeded" if alert else "within tolerance",
        )


class SingleChannelCUSUMDetector:
    """Tuned single-channel sequential CUSUM without clamping, drain, or fault attribution.

    Models classical residual-CUSUM (cf. Pasqualetti/Chamanbaz/Das) applied to
    normalized twin + network residuals without PG-EAR's bounded drain,
    physical-fault attribution guard, replay/freeze separation, or ramp gate.
    """

    name = "single_channel_cusum"

    def __init__(
        self,
        *,
        cusum_drift: float = 0.20,
        cusum_threshold: float = 1.0,
        cusum_cap: float = 10.0,
        warmup_cycles: int = 4,
        persistence_cycles: int = 2,
    ) -> None:
        self.cusum_drift = max(0.0, float(cusum_drift))
        self.cusum_threshold = max(1e-9, float(cusum_threshold))
        self.cusum_cap = max(self.cusum_threshold, float(cusum_cap))
        self.warmup_cycles = max(0, int(warmup_cycles))
        self.persistence_cycles = max(1, int(persistence_cycles))
        self._cusum = 0.0
        self._streak = 0
        self._warmup_remaining = self.warmup_cycles

    def reset(self) -> None:
        self._cusum = 0.0
        self._streak = 0
        self._warmup_remaining = self.warmup_cycles

    def evaluate(
        self,
        *,
        measurement: dict[str, float],
        estimate: StateEstimate,
        command: ControlCommand,
        rated_speed_rpm: float,
        network_anomaly_score: float = 0.0,
        dt_s: float = 0.5,
    ) -> BaselineEvidence:
        del dt_s
        res = _core_residuals(
            measurement=measurement,
            estimate=estimate,
            command=command,
            rated_speed_rpm=rated_speed_rpm,
        )
        raw_score = max(res["twin_score"], _clip01(network_anomaly_score))
        # Classical one-sided CUSUM without fast post-attack drain or fault guard.
        self._cusum = min(
            self.cusum_cap,
            max(0.0, self._cusum + raw_score - self.cusum_drift),
        )
        above = self._cusum >= self.cusum_threshold
        self._streak = self._streak + 1 if above else 0
        alert = self._streak >= self.persistence_cycles
        if self._warmup_remaining > 0:
            self._warmup_remaining -= 1
            alert = False
        risk = _clip01(0.5 * raw_score + 0.5 * min(1.0, self._cusum / self.cusum_threshold))
        return BaselineEvidence(
            detector_name=self.name,
            alert=alert,
            risk_score=risk,
            diagnosis="cyber" if alert else "none",
            reason="single-channel CUSUM threshold exceeded" if alert else "normal",
        )


class ParitySpaceDetector:
    """Parity-space windowed residual + naive duplicate-frame replay detector.

    Inspired by passive parity-space replay/FDI monitoring (cf. Zhao et al. 2023):
    combines a moving-window linear parity residual (speed + power balance +
    thermal residual) with naive frame-fingerprint repetition detection (without
    PG-EAR's timestamp-advancement check separating replay from frozen sensors).
    """

    name = "parity_space"

    def __init__(
        self,
        *,
        window_cycles: int = 6,
        alert_threshold: float = 0.65,
        max_identical_frames: int = 2,
        warmup_cycles: int = 4,
    ) -> None:
        self.window_cycles = max(2, int(window_cycles))
        self.alert_threshold = float(alert_threshold)
        self.max_identical_frames = max(1, int(max_identical_frames))
        self.warmup_cycles = max(0, int(warmup_cycles))
        self._parity_window: deque[float] = deque(maxlen=self.window_cycles)
        self._last_fp: tuple[float, ...] | None = None
        self._repeat_streak = 0
        self._warmup_remaining = self.warmup_cycles

    def reset(self) -> None:
        self._parity_window.clear()
        self._last_fp = None
        self._repeat_streak = 0
        self._warmup_remaining = self.warmup_cycles

    def evaluate(
        self,
        *,
        measurement: dict[str, float],
        estimate: StateEstimate,
        command: ControlCommand,
        rated_speed_rpm: float,
        network_anomaly_score: float = 0.0,
        dt_s: float = 0.5,
    ) -> BaselineEvidence:
        del dt_s
        res = _core_residuals(
            measurement=measurement,
            estimate=estimate,
            command=command,
            rated_speed_rpm=rated_speed_rpm,
        )
        # Parity vector magnitude across speed, thermal, and power-balance equations.
        parity_mag = math.sqrt(
            (
                res["speed_score"] ** 2
                + res["sensor_score"] ** 2
                + res["physics_score"] ** 2
            )
            / 1.5
        )
        self._parity_window.append(_clip01(parity_mag))
        window_mean = sum(self._parity_window) / len(self._parity_window)

        fp = _fingerprint(measurement)
        if fp and fp == self._last_fp:
            self._repeat_streak += 1
        else:
            self._repeat_streak = 1 if fp else 0
        self._last_fp = fp
        naive_replay = self._repeat_streak > self.max_identical_frames

        score = max(
            window_mean,
            res["speed_score"],
            _clip01(network_anomaly_score),
            1.0 if naive_replay else 0.0,
        )
        alert = score >= self.alert_threshold
        if self._warmup_remaining > 0:
            self._warmup_remaining -= 1
            alert = False
        return BaselineEvidence(
            detector_name=self.name,
            alert=alert,
            risk_score=_clip01(score),
            diagnosis="cyber" if alert else "none",
            reason=(
                "naive duplicate frame"
                if naive_replay and alert
                else "parity-space residual exceeded"
                if alert
                else "parity consistent"
            ),
        )


class KLDivergenceTwinDetector:
    """Information-theoretic Gaussian KL-divergence twin detector (cf. Kreso et al. 2026).

    Fits a nominal multivariate Gaussian baseline N(mu_0, Sigma_0) over the
    initial healthy window on [speed_residual_pu, temperature_residual_C,
    physics_residual_pu] and scores sliding-window distribution shifts via
    closed-form D_KL(N(mu_t, Sigma_t) || N(mu_0, Sigma_0)), plus network rules.
    """

    name = "kl_divergence_twin"

    def __init__(
        self,
        *,
        baseline_cycles: int = 12,
        window_cycles: int = 8,
        kl_scale: float = 12.0,
        alert_threshold: float = 0.65,
        persistence_cycles: int = 2,
    ) -> None:
        self.baseline_cycles = max(6, int(baseline_cycles))
        self.window_cycles = max(4, int(window_cycles))
        self.kl_scale = max(1e-6, float(kl_scale))
        self.alert_threshold = float(alert_threshold)
        self.persistence_cycles = max(1, int(persistence_cycles))
        self._baseline_samples: list[tuple[float, float, float]] = []
        self._mu0: tuple[float, float, float] | None = None
        self._var0: tuple[float, float, float] | None = None
        self._window: deque[tuple[float, float, float]] = deque(
            maxlen=self.window_cycles
        )
        self._streak = 0

    def reset(self) -> None:
        self._baseline_samples.clear()
        self._mu0 = None
        self._var0 = None
        self._window.clear()
        self._streak = 0

    @staticmethod
    def _mean_var(
        samples: list[tuple[float, float, float]],
        floors: tuple[float, float, float],
    ) -> tuple[tuple[float, float, float], tuple[float, float, float]]:
        n = float(len(samples))
        means = tuple(
            sum(row[i] for row in samples) / n for i in range(3)
        )
        variances = tuple(
            max(
                floors[i],
                sum((row[i] - means[i]) ** 2 for row in samples) / max(1.0, n - 1.0),
            )
            for i in range(3)
        )
        return means, variances  # type: ignore[return-value]

    def evaluate(
        self,
        *,
        measurement: dict[str, float],
        estimate: StateEstimate,
        command: ControlCommand,
        rated_speed_rpm: float,
        network_anomaly_score: float = 0.0,
        dt_s: float = 0.5,
    ) -> BaselineEvidence:
        del dt_s
        res = _core_residuals(
            measurement=measurement,
            estimate=estimate,
            command=command,
            rated_speed_rpm=rated_speed_rpm,
        )
        vec = (
            res["speed_residual_pu"],
            res["temperature_residual_C"],
            res["physics_residual_pu"],
        )
        # Variance floors match physical sensor quantization + steady solver jitter.
        floors = (1e-4, 0.25, 1e-3)

        if self._mu0 is None:
            self._baseline_samples.append(vec)
            self._window.append(vec)
            if len(self._baseline_samples) >= self.baseline_cycles:
                self._mu0, self._var0 = self._mean_var(self._baseline_samples, floors)
            return BaselineEvidence(
                detector_name=self.name,
                alert=False,
                risk_score=0.0,
                diagnosis="none",
                reason="calibrating baseline distribution",
            )

        assert self._var0 is not None
        self._window.append(vec)
        mu1, var1 = self._mean_var(list(self._window), floors)

        # Diagonal Gaussian KL divergence: 0.5 * sum(var1/var0 + (mu0-mu1)^2/var0 - 1 + ln(var0/var1))
        kl_value = 0.0
        for i in range(3):
            v0 = self._var0[i]
            v1 = var1[i]
            kl_value += 0.5 * (
                (v1 / v0)
                + ((self._mu0[i] - mu1[i]) ** 2) / v0
                - 1.0
                + math.log(v0 / v1)
            )
        kl_value = max(0.0, kl_value)
        kl_score = _clip01(kl_value / self.kl_scale)
        risk = max(kl_score, _clip01(network_anomaly_score))

        if risk >= self.alert_threshold:
            self._streak += 1
        else:
            self._streak = 0
        alert = self._streak >= self.persistence_cycles
        return BaselineEvidence(
            detector_name=self.name,
            alert=alert,
            risk_score=risk,
            diagnosis="cyber" if alert else "none",
            reason=(
                f"KL residual distribution shift ({kl_value:.2f})"
                if alert
                else "distribution nominal"
            ),
        )
