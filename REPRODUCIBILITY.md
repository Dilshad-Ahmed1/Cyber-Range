# Cybersecurity Experiment Reproducibility

## Frozen simulation inputs

- Plant: `MotorDigitalTwin.InductionMotorDigitalTwin18kW`
- FMU: FMI 2.0 Co-Simulation generated from
  `models/InductionMotorDigitalTwin18kW.mo`
- Security arms: `no_security`, `detection_only`,
  `detection_and_prevention`
- Default campaign: `core` (normal, command tampering, physical cooling
  failure, and combined false-data/cooling-failure)
- Default control interval: 0.5 seconds
- Default attack/fault onset: 30 seconds
- Default campaign duration: 120 seconds
- Controller: constrained thermal controller, held constant across comparison
  arms

Campaign inputs and per-run outputs are written together under
`results/cybersecurity/<UTC timestamp>/`. Each run has a time-series CSV,
cybersecurity metrics JSON, and audit-event JSON. `comparison.csv` and
`campaign.json` bind the matched arms and their parameters.

For expanded coverage, `--scenario all` enumerates each configured cyberattack,
each physical-fault negative control, and each attack combined with the
cooling-failure control. Set `--attack-kind` and `--physical-fault` to reproduce
a single attack/fault pair. The campaign runner records its selected scenario,
controller, timing, security mode, and metric outputs.

## Metric definitions

- **Precision, recall, F1, false-positive rate:** sample-level cyber-alert
  classification against the injected-attack label. A diagnosis is scored as a
  cyber alert only when the detector classifies it as `cyber`.
- **Detection latency:** elapsed simulation time from the first active attack
  sample to the first cyber alert during an active attack.
- **Attack success rate:** active attack samples that affected the simulated
  command/telemetry path divided by active attack samples.
- **Unsafe-command prevention rate:** attempted command-attack samples blocked
  by command policy or moved to the safe state divided by attempted
  command-attack samples. It is zero where no command attack was attempted.
- **Unsafe-temperature observations:** count and peak of FMU winding truth at
  or above the configured critical threshold; this truth is evaluation-only
  and is not passed to the estimator or detector.

## Reproduction

Install dependencies and generate the FMU as described in `README.md`, then:

```powershell
.\.venv\Scripts\python.exe -m experiments.run_cyber_campaign --scenario core --stop 120 --step 0.5 --onset 30
.\.venv\Scripts\python.exe -m analysis.cybersecurity_metrics .\results\cybersecurity\<campaign-folder>
.\.venv\Scripts\python.exe -m pytest -q
```

Results are specific to the FMU build, Python/dependency versions, selected
configuration, and scenario parameters. There are no pre-claimed hardware,
real-time, or functional-safety results in this repository.
