from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import pandas as pd

from cybersecurity.metrics import DetectionSample, summarize_detection


def compute_cybersecurity_metrics(
    samples: pd.DataFrame,
    *,
    step_s: float | None = None,
) -> dict[str, Any]:
    """Score one simulation run using attack labels and observed defenses."""
    required = {
        "tick",
        "attack_active",
        "detector_alert",
        "attack_effective",
        "command_attack_attempt",
        "unsafe_command_prevented",
    }
    missing = sorted(required - set(samples.columns))
    if missing:
        raise ValueError(f"Cybersecurity result is missing columns: {missing}")
    if samples.empty:
        raise ValueError("Cybersecurity result contains no samples.")

    ordered = samples.sort_values("tick").reset_index(drop=True)
    detection = summarize_detection(
        DetectionSample(
            tick=int(row.tick),
            label=bool(row.attack_active),
            alert=bool(row.detector_alert),
            risk=float(getattr(row, "risk_score", 0.0)),
        )
        for row in ordered.itertuples(index=False)
    )
    interval = step_s
    if interval is None:
        if "time_s" in ordered and len(ordered) > 1:
            differences = ordered["time_s"].astype(float).diff().dropna()
            interval = float(differences.median()) if not differences.empty else 0.0
        else:
            interval = 0.0

    attacked = ordered["attack_active"].astype(bool)
    attack_cycles = int(attacked.sum())
    successful_cycles = int(
        (attacked & ordered["attack_effective"].astype(bool)).sum()
    )
    command_attempts = attacked & ordered["command_attack_attempt"].astype(bool)
    command_attempt_count = int(command_attempts.sum())
    prevented_commands = int(
        (
            command_attempts
            & ordered["unsafe_command_prevented"].astype(bool)
        ).sum()
    )
    attack_success_rate = (
        successful_cycles / attack_cycles if attack_cycles else 0.0
    )
    prevention_rate = (
        prevented_commands / command_attempt_count
        if command_attempt_count
        else 0.0
    )

    latency_ticks = detection["detection_latency_ticks"]
    result: dict[str, Any] = {
        **detection,
        "detection_latency_s": (
            float(latency_ticks) * float(interval)
            if latency_ticks is not None
            else None
        ),
        "attack_cycles": attack_cycles,
        "successful_attack_cycles": successful_cycles,
        "attack_success_rate": round(attack_success_rate, 6),
        "unsafe_command_attempts": command_attempt_count,
        "unsafe_commands_prevented": prevented_commands,
        "unsafe_command_prevention_rate": round(prevention_rate, 6),
    }
    if "winding_temperature_truth_C" in ordered:
        critical = ordered.get(
            "critical_temperature_C",
            pd.Series([120.0] * len(ordered), index=ordered.index),
        ).astype(float)
        result["unsafe_temperature_samples"] = int(
            (
                ordered["winding_temperature_truth_C"].astype(float)
                >= critical
            ).sum()
        )
        result["peak_winding_temperature_C"] = float(
            ordered["winding_temperature_truth_C"].astype(float).max()
        )
    else:
        result["unsafe_temperature_samples"] = 0
        result["peak_winding_temperature_C"] = None
    return result


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Summarize cybersecurity metrics from simulation CSV results."
    )
    parser.add_argument(
        "input",
        type=Path,
        help="A run result CSV or directory of run result CSVs.",
    )
    parser.add_argument("--output", type=Path, default=None)
    args = parser.parse_args()

    paths = (
        sorted(
            path
            for path in args.input.glob("*.csv")
            if path.name != "comparison.csv"
        )
        if args.input.is_dir()
        else [args.input]
    )
    if not paths or any(not path.is_file() for path in paths):
        parser.error(f"No result CSV files found at {args.input}")

    reports = []
    for path in paths:
        frame = pd.read_csv(path)
        report: dict[str, Any] = {
            "file": path.name,
            "scenario": str(frame["scenario"].iloc[0]) if "scenario" in frame else "",
            "security_mode": (
                str(frame["security_mode"].iloc[0])
                if "security_mode" in frame
                else ""
            ),
            **compute_cybersecurity_metrics(frame),
        }
        reports.append(report)

    output = args.output or args.input.with_name("cybersecurity_metrics.json")
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(reports, indent=2, allow_nan=False), encoding="utf-8")
    print(f"Cybersecurity metrics: {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
