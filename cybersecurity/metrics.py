from __future__ import annotations

import math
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


def _finite_risk(sample: DetectionSample) -> float:
    risk = float(sample.risk)
    return risk if math.isfinite(risk) else 0.0


def _ranked_auc(ordered: list[DetectionSample]) -> float | None:
    """Tie-aware ROC AUC from the continuous risk score."""
    scores = [_finite_risk(sample) for sample in ordered]
    positives = [index for index, sample in enumerate(ordered) if sample.label]
    negatives = [index for index, sample in enumerate(ordered) if not sample.label]
    if not positives or not negatives:
        return None
    ranked = sorted(range(len(scores)), key=lambda index: scores[index])
    ranks = [0.0] * len(scores)
    start = 0
    while start < len(ranked):
        end = start + 1
        while end < len(ranked) and scores[ranked[end]] == scores[ranked[start]]:
            end += 1
        average_rank = (start + 1 + end) / 2.0
        for position in range(start, end):
            ranks[ranked[position]] = average_rank
        start = end
    positive_rank_sum = sum(ranks[index] for index in positives)
    count_positive, count_negative = len(positives), len(negatives)
    auc = (
        positive_rank_sum - count_positive * (count_positive + 1) / 2.0
    ) / (count_positive * count_negative)
    return round(auc, 6)


def _average_precision(ordered: list[DetectionSample]) -> float | None:
    """Tie-aware area under the precision-recall curve."""
    positive_count = sum(1 for sample in ordered if sample.label)
    if not positive_count:
        return None
    scores = [_finite_risk(sample) for sample in ordered]
    ranked = sorted(range(len(scores)), key=lambda index: (-scores[index], index))
    true_positive = false_positive = 0
    previous_recall = 0.0
    area = 0.0
    start = 0
    while start < len(ranked):
        end = start + 1
        while end < len(ranked) and scores[ranked[end]] == scores[ranked[start]]:
            end += 1
        for position in range(start, end):
            if ordered[ranked[position]].label:
                true_positive += 1
            else:
                false_positive += 1
        recall = true_positive / positive_count
        precision = true_positive / (true_positive + false_positive)
        area += precision * (recall - previous_recall)
        previous_recall = recall
        start = end
    return round(area, 6)


def _attack_episodes(
    ordered: list[DetectionSample],
) -> list[tuple[int, int]]:
    """Return ``(start_tick, end_tick_exclusive)`` for each attack episode."""
    episodes: list[tuple[int, int]] = []
    start: int | None = None
    last_tick: int | None = None
    for sample in ordered:
        last_tick = sample.tick
        if sample.label and start is None:
            start = sample.tick
        elif not sample.label and start is not None:
            episodes.append((start, sample.tick))
            start = None
    if start is not None and last_tick is not None:
        episodes.append((start, last_tick + 1))
    return episodes


def summarize_detection(
    samples: Iterable[DetectionSample],
    *,
    step_s: float = 0.0,
) -> dict[str, object]:
    """Confusion matrix, threshold metrics, ranking metrics, and latency."""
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
    latency_ticks = (
        first_alert_after_attack - first_attack_tick
        if first_alert_after_attack is not None and first_attack_tick is not None
        else None
    )
    latency_s = (
        float(latency_ticks) * float(step_s)
        if latency_ticks is not None and step_s > 0.0
        else None
    )

    episodes = _attack_episodes(ordered)
    episode_latencies: list[int] = []
    for start, end in episodes:
        for sample in ordered:
            if start <= sample.tick < end and sample.alert:
                episode_latencies.append(sample.tick - start)
                break

    last_attack_tick = next(
        (sample.tick for sample in reversed(ordered) if sample.label), None
    )
    post_attack_false_alarms = (
        sum(
            1
            for sample in ordered
            if sample.tick > last_attack_tick and sample.alert and not sample.label
        )
        if last_attack_tick is not None
        else 0
    )
    duration_s = len(ordered) * float(step_s)
    false_alarms_per_hour = (
        round(false_positive / (duration_s / 3600.0), 6)
        if duration_s > 0.0
        else None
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
        "detection_latency_ticks": latency_ticks,
        "detection_latency_s": latency_s,
        "first_attack_tick": first_attack_tick,
        "first_alert_tick": first_alert_after_attack,
        # Additive v1 extensions: ranking quality and time-based behavior.
        "roc_auc": _ranked_auc(ordered),
        "pr_auc": _average_precision(ordered),
        "attack_episodes": len(episodes),
        "detected_episodes": len(episode_latencies),
        "missed_episodes": len(episodes) - len(episode_latencies),
        "mean_episode_latency_ticks": (
            round(sum(episode_latencies) / len(episode_latencies), 6)
            if episode_latencies
            else None
        ),
        "max_episode_latency_ticks": (
            max(episode_latencies) if episode_latencies else None
        ),
        "post_attack_false_alarms": post_attack_false_alarms,
        "false_alarms_per_hour": false_alarms_per_hour,
    }
