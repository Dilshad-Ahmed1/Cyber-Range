from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable


@dataclass(frozen=True)
class DetectionSample:
    """One labelled control cycle for detector scoring."""

    tick: int
    label: bool
    alert: bool
    risk: float = 0.0


def _safe_ratio(numerator: float, denominator: float) -> float:
    return float(numerator) / float(denominator) if denominator else 0.0


def summarize_detection(samples: Iterable[DetectionSample]) -> dict[str, object]:
    """Confusion matrix, precision/recall/F1, and attack detection latency."""
    ordered = sorted(samples, key=lambda sample: sample.tick)
    true_positive = false_positive = true_negative = false_negative = 0
    first_attack_tick: int | None = None
    first_alert_after_attack: int | None = None
    alert_ticks = 0

    for sample in ordered:
        if sample.alert:
            alert_ticks += 1
        if sample.label:
            if first_attack_tick is None:
                first_attack_tick = sample.tick
            if sample.alert:
                true_positive += 1
            else:
                false_negative += 1
        elif sample.alert:
            false_positive += 1
        else:
            true_negative += 1

    for sample in ordered:
        if (
            sample.label
            and sample.alert
            and (first_attack_tick is None or sample.tick >= first_attack_tick)
        ):
            first_alert_after_attack = sample.tick
            break

    precision = _safe_ratio(true_positive, true_positive + false_positive)
    recall = _safe_ratio(true_positive, true_positive + false_negative)
    f1 = (
        2.0 * precision * recall / (precision + recall)
        if precision + recall
        else 0.0
    )

    return {
        "schema_version": "detection_metrics_v1",
        "samples": len(ordered),
        "attacked_samples": true_positive + false_negative,
        "alert_samples": alert_ticks,
        "true_positive": true_positive,
        "false_positive": false_positive,
        "true_negative": true_negative,
        "false_negative": false_negative,
        "precision": round(precision, 6),
        "recall": round(recall, 6),
        "f1": round(f1, 6),
        "false_positive_rate": round(
            _safe_ratio(false_positive, false_positive + true_negative), 6
        ),
        "detection_latency_ticks": (
            first_alert_after_attack - first_attack_tick
            if first_alert_after_attack is not None and first_attack_tick is not None
            else None
        ),
        "first_attack_tick": first_attack_tick,
        "first_alert_tick": first_alert_after_attack,
    }
