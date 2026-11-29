from __future__ import annotations

import argparse
import csv
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from experiments.experiment_runner import run_experiment


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_FMU = ROOT / "models" / "InductionMotorDigitalTwin18kW.fmu"
DEFAULT_CONFIG = ROOT / "config" / "twin_config.yaml"

# The ramp channel is the new evidence path. The no-ramp variant makes the
# minimum increase unreachable, so the rest of the detector is unchanged.
VARIANTS: dict[str, dict[str, Any]] = {
    "full": {},
    "no_ramp": {"ramp_min_increase_pu": 1.0},
    "no_dwell": {"safe_state_hold_cycles": 0},
    "no_ramp_no_dwell": {
        "ramp_min_increase_pu": 1.0,
        "safe_state_hold_cycles": 0,
    },
}

CASES = (
    {
        "name": "normal_detection",
        "attack_kind": None,
        "physical_fault": None,
        "security_mode": "detection_only",
        "variants": ("full", "no_ramp"),
    },
    {
        "name": "sudden_overload_detection",
        "attack_kind": None,
        "physical_fault": "sudden_overload",
        "security_mode": "detection_only",
        "variants": ("full", "no_ramp"),
    },
    {
        "name": "gradual_detection",
        "attack_kind": "gradual_manipulation",
        "physical_fault": None,
        "security_mode": "detection_only",
        "variants": ("full", "no_ramp"),
    },
    {
        "name": "gradual_prevention",
        "attack_kind": "gradual_manipulation",
        "physical_fault": None,
        "security_mode": "detection_and_prevention",
        "variants": ("full", "no_ramp", "no_dwell", "no_ramp_no_dwell"),
    },
)

COLUMNS = (
    "case",
    "variant",
    "security_mode",
    "recall",
    "false_positive_rate",
    "detection_latency_s",
    "post_attack_false_alarms",
    "attack_success_rate",
    "attack_mitigation_rate",
)


def _write_config(base: dict[str, Any], path: Path, overrides: dict[str, Any]) -> None:
    config = json.loads(json.dumps(base))  # cheap deep copy of YAML data
    detection = config.setdefault("detection", {})
    detection.update(overrides)
    path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Ablate the sustained-ramp channel and safe-state dwell."
    )
    parser.add_argument("--fmu", type=Path, default=DEFAULT_FMU)
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument(
        "--output-root",
        type=Path,
        default=ROOT / "results" / "cybersecurity",
    )
    parser.add_argument("--stop", type=float, default=120.0)
    parser.add_argument("--step", type=float, default=0.5)
    parser.add_argument("--onset", type=float, default=30.0)
    parser.add_argument("--attack-duration", type=float, default=60.0)
    args = parser.parse_args()

    fmu = args.fmu.resolve()
    if not fmu.is_file():
        parser.error(f"Induction FMU not found: {fmu}; export it first.")

    base = yaml.safe_load(args.config.read_text(encoding="utf-8")) or {}
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    output_dir = (args.output_root / f"{stamp}_ramp_ablation").resolve()
    output_dir.mkdir(parents=True, exist_ok=False)
    config_dir = output_dir / "configs"
    config_dir.mkdir()

    rows: list[dict[str, Any]] = []
    total = sum(len(case["variants"]) for case in CASES)
    index = 0
    for case in CASES:
        for variant_name in case["variants"]:
            index += 1
            variant = VARIANTS[variant_name]
            config_path = config_dir / f"{case['name']}_{variant_name}.yaml"
            _write_config(base, config_path, variant)
            prefix = f"{case['name']}_{variant_name}"
            print(f"[{index}/{total}] {prefix}", flush=True)
            _, metrics, _ = run_experiment(
                fmu_path=fmu,
                output_path=output_dir / f"{prefix}.csv",
                attack_kind=case["attack_kind"],
                physical_fault=case["physical_fault"],
                security_mode=case["security_mode"],
                controller="constrained",
                stop_s=args.stop,
                step_s=args.step,
                onset_s=args.onset,
                attack_duration_s=args.attack_duration,
                config_path=config_path,
            )
            rows.append(
                {
                    "case": case["name"],
                    "variant": variant_name,
                    "security_mode": case["security_mode"],
                    **{name: metrics.get(name) for name in COLUMNS[3:]},
                }
            )

    with (output_dir / "ablation.csv").open(
        "w", newline="", encoding="utf-8"
    ) as handle:
        writer = csv.DictWriter(handle, fieldnames=COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
    (output_dir / "ablation.json").write_text(
        json.dumps(rows, indent=2, allow_nan=False),
        encoding="utf-8",
    )
    print(f"Ramp ablation: {output_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
