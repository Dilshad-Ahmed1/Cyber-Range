from __future__ import annotations

import argparse
import csv
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from cybersecurity.cyber_attacks import CyberAttackKind
from experiments.experiment_runner import SECURITY_MODES, run_experiment
from faults.physical import SCENARIO_DEFAULTS


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_FMU = ROOT / "models" / "InductionMotorDigitalTwin18kW.fmu"
ATTACK_KINDS = tuple(kind.value for kind in CyberAttackKind)
PHYSICAL_FAULTS = tuple(sorted(SCENARIO_DEFAULTS))
METRICS = (
    "precision",
    "recall",
    "f1",
    "false_positive_rate",
    "false_alarms_per_hour",
    "post_attack_false_alarms",
    "detection_latency_s",
    "roc_auc",
    "pr_auc",
    "missed_episodes",
    "physical_fault_misclassification_rate",
    "attack_success_rate",
    "attack_mitigation_rate",
    "unsafe_command_prevention_rate",
    "unsafe_temperature_duration_s",
)


def _case(
    name: str,
    attack_kind: str | None = None,
    physical_fault: str | None = None,
) -> dict[str, str | None]:
    return {
        "name": name,
        "attack_kind": attack_kind,
        "physical_fault": physical_fault,
    }


def campaign_cases(selection: str) -> list[dict[str, str | None]]:
    """Return a reproducible scenario matrix for the requested campaign."""
    attacks = [_case(f"cyber_{kind}", attack_kind=kind) for kind in ATTACK_KINDS]
    faults = [
        _case(f"physical_{fault}", physical_fault=fault)
        for fault in PHYSICAL_FAULTS
    ]
    if selection == "normal":
        return [_case("normal")]
    if selection == "cyberattack":
        return attacks
    if selection == "physical_fault":
        return faults
    if selection == "combined":
        return [
            _case(
                "combined_false_data_cooling_failure",
                attack_kind="false_data_injection",
                physical_fault="cooling_failure",
            )
        ]
    if selection == "core":
        return [
            _case("normal"),
            _case("cyber_command_tampering", attack_kind="command_tampering"),
            _case("physical_cooling_failure", physical_fault="cooling_failure"),
            _case(
                "combined_false_data_cooling_failure",
                attack_kind="false_data_injection",
                physical_fault="cooling_failure",
            ),
        ]
    if selection == "all":
        combinations = [
            _case(
                f"combined_{kind}_cooling_failure",
                attack_kind=kind,
                physical_fault="cooling_failure",
            )
            for kind in ATTACK_KINDS
        ]
        return [_case("normal"), *attacks, *faults, *combinations]
    raise ValueError(f"Unknown campaign selection: {selection}")


def _write_summary(output_dir: Path, results: list[dict[str, Any]]) -> None:
    (output_dir / "campaign.json").write_text(
        json.dumps(results, indent=2, allow_nan=False),
        encoding="utf-8",
    )
    columns = [
        "scenario",
        "attack_kind",
        "physical_fault",
        "security_mode",
        "csv",
        *METRICS,
    ]
    with (output_dir / "comparison.csv").open(
        "w", newline="", encoding="utf-8"
    ) as handle:
        writer = csv.DictWriter(handle, fieldnames=columns)
        writer.writeheader()
        for result in results:
            metrics = result["metrics"]
            writer.writerow(
                {
                    "scenario": result["scenario"],
                    "attack_kind": result["attack_kind"] or "",
                    "physical_fault": result["physical_fault"] or "",
                    "security_mode": result["security_mode"],
                    "csv": result["csv"],
                    **{name: metrics.get(name) for name in METRICS},
                }
            )


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Compare simulation-only motor cybersecurity modes across normal, "
            "cyberattack, physical-fault, and combined scenarios."
        )
    )
    parser.add_argument("--fmu", type=Path, default=DEFAULT_FMU)
    parser.add_argument(
        "--scenario",
        choices=(
            "core",
            "all",
            "normal",
            "cyberattack",
            "physical_fault",
            "combined",
        ),
        default="core",
    )
    parser.add_argument("--attack-kind", choices=("none", *ATTACK_KINDS), default=None)
    parser.add_argument(
        "--physical-fault",
        choices=("none", *PHYSICAL_FAULTS),
        default=None,
    )
    parser.add_argument(
        "--security-mode",
        choices=("all", *SECURITY_MODES),
        default="all",
    )
    parser.add_argument(
        "--controller",
        choices=("baseline", "adaptive", "constrained"),
        default="constrained",
    )
    parser.add_argument("--stop", type=float, default=120.0)
    parser.add_argument("--step", type=float, default=0.5)
    parser.add_argument("--onset", type=float, default=30.0)
    parser.add_argument("--attack-duration", type=float, default=60.0)
    parser.add_argument("--fault-duration", type=float, default=600.0)
    parser.add_argument(
        "--output-root",
        type=Path,
        default=ROOT / "results" / "cybersecurity",
    )
    args = parser.parse_args()

    fmu = args.fmu.resolve()
    if not fmu.is_file():
        parser.error(f"Induction FMU not found: {fmu}; export it first.")
    if args.attack_kind is not None or args.physical_fault is not None:
        attack = None if args.attack_kind in (None, "none") else args.attack_kind
        fault = (
            None
            if args.physical_fault in (None, "none")
            else args.physical_fault
        )
        if attack is None and fault is None:
            cases = [_case("normal")]
        else:
            name = "combined" if attack and fault else "cyber" if attack else "physical"
            cases = [_case(name, attack, fault)]
    else:
        cases = campaign_cases(args.scenario)

    modes = SECURITY_MODES if args.security_mode == "all" else (args.security_mode,)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    output_dir = (args.output_root / stamp).resolve()
    output_dir.mkdir(parents=True, exist_ok=False)

    results: list[dict[str, Any]] = []
    total = len(cases) * len(modes)
    for index, (case, mode) in enumerate(
        ((case, mode) for case in cases for mode in modes),
        start=1,
    ):
        prefix = f"{case['name']}_{mode}"
        csv_path = output_dir / f"{prefix}.csv"
        print(f"[{index}/{total}] {case['name']} / {mode}", flush=True)
        _, metrics, audit_events = run_experiment(
            fmu_path=fmu,
            output_path=csv_path,
            attack_kind=case["attack_kind"],
            physical_fault=case["physical_fault"],
            security_mode=mode,
            controller=args.controller,
            stop_s=args.stop,
            step_s=args.step,
            onset_s=args.onset,
            attack_duration_s=args.attack_duration,
            fault_duration_s=args.fault_duration,
            config_path=ROOT / "config" / "twin_config.yaml",
        )
        audit_path = csv_path.with_name(f"{csv_path.stem}_audit.json")
        results.append(
            {
                "scenario": case["name"],
                "attack_kind": case["attack_kind"],
                "physical_fault": case["physical_fault"],
                "security_mode": mode,
                "csv": csv_path.name,
                "metrics": metrics,
                "audit_file": audit_path.name,
                "audit_events": len(audit_events),
            }
        )
        _write_summary(output_dir, results)

    print(f"Cybersecurity campaign: {output_dir}")
    print(f"Completed: {len(results)}/{total}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
