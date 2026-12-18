# Simulation Cybersecurity Threat Model

## Scope and trust boundary

This threat model covers local, authorized simulation runs, the Python live
server, its Streamlit client, local result/audit files, and the optional
two-laptop demonstration on a trusted private network. It does not cover
real motors, PLCs, VFDs, fieldbus protocols, hardware firmware, external
deployment, or operation of physical equipment.

```text
Motor Streamlit -- operator token --> FastAPI simulation server
Attacker Streamlit -- demo token --> predefined simulation attack API
                                      |
       attack/fault shims --> FMU observations --> twin + detector
                                      |
       signed command --> policy + audit --> simulated FMU
```

Physical fault profiles are separate from cyberattack injection. They provide
negative controls for diagnosing thermal or mechanical symptoms without
mislabeling them as cyber activity.

## Assets

| Asset | Concern | Implementation |
|---|---|---|
| Simulated actuator commands | Invalid, replayed or tampered commands | `ControlCommand`, `CommandSecurityPolicy` |
| Simulated telemetry | Spoofed, stale, implausible or replayed observations | `PlantState`, `StateSecurityPolicy`, twin residuals |
| Twin diagnosis and prediction | False positive/negative or unsafe response | Cyber-physical detector and physics model |
| Audit evidence | Denials or interventions not traceable | `SecurityAuditLog`, campaign audit JSON |
| API controls and detection report | Unauthorized trial manipulation or truth disclosure | Bearer authentication when configured |
| FMU evaluation truth | Leakage into detector inputs | Simulation-only evaluation channel |

## Threats and controls

| Threat | Simulation control/evidence | Residual risk |
|---|---|---|
| Unauthorized or out-of-range command | Source allowlist, finite-value and setpoint checks, audit denial | Policy bounds are study assumptions |
| Command tampering/replay | HMAC verification, command identifiers, timestamps | Experiment keys are process-local; this does not establish production key management |
| Stale or implausible telemetry | Range/freshness checks and audit events | Plausible forged values can pass |
| Sensor spoofing or false-data injection | Twin residuals, power-balance checks, replay fingerprint, CUSUM | Sensor spoofing may be indistinguishable from physical sensor failure |
| Slow manipulation | Accumulated residual and persistence logic | Thresholds require calibration against representative data |
| Physical fault mistaken for cyberattack | Independent physical diagnosis; fault-only negative controls | Overlapping evidence may remain ambiguous |
| API misuse | Optional bearer token, bounded request inputs, path validation, response headers | Loopback development mode may have authentication disabled; remote deployment requires trusted TLS/auth controls |
| Resource exhaustion | Bounded retained state, audit history and WebSocket clients | No rate limiting or distributed denial-of-service protection |
| Evaluation-label leakage | Attack ground truth excluded from WebSocket state and liveness response | Authorized detection endpoint and local result files expose labels |

The remote demonstration API accepts only configured attack profiles, one per
explicitly opted-in trial, with a maximum duration of 60 seconds. It does not
accept arbitrary commands, scripts, or physical-device targets. Its dedicated
demo token cannot start or stop trials. Enabling the remote demo requires both
the operator API token and the dedicated demo token; non-loopback API binding
also requires the operator API token. Remote demonstrations should remain on
a trusted private network or use trusted TLS termination.

## Safe-state behavior

The live `prevention` mode uses a signed, bounded safe-state command when
command policy rejects data or the cyber detector raises a persistent cyber
diagnosis, and stops applying simulated telemetry injection after detection.
The action is a simulation experiment, not an emergency stop claim.
`detection_only` reports evidence without intervening; `no_detection` disables
the cyber detector and allows bounded demo injections through the simulated
command path to establish a baseline.

## Scoring protocol

The offline campaign and the live detection report share the same additive
metric contract. In addition to precision, recall, F1, false-positive rate and
first-detection latency, runs report:

- `roc_auc` / `pr_auc`: ranking quality of the continuous risk score, so a
  threshold change can be evaluated without relabelling samples.
- `post_attack_false_alarms` / `false_alarms_per_hour`: time-based false-alarm
  burden, including the tail after an attack window closes.
- `attack_mitigation_rate`: share of attacked cycles neutralized by command or
  telemetry policy rejection or by a safe-state intervention. This complements
  `attack_success_rate`, which measures whether the attack reached the plant.
- `physical_fault_misclassification_rate`: cyber diagnoses on attack-free
  physical-fault cycles only; combined attack/fault cycles are not negative
  controls.
- `detection_precision_applicable`: false when a run has no attacked cycles, so
  precision/F1 are not read as meaningful for normal and fault-only controls.

Detection uses four independent evidence channels plus CUSUM: command/network
policy, twin residuals, a physics first-law check, and a sustained-ramp channel.
The ramp channel requires a nearly monotonic speed-residual increase with a
stable measured current, so a real load step stays on the physical channel.
Replay requires a timestamp signal; identical frames with advancing timestamps
are reported as frozen telemetry and are not treated as a cyber replay.
Accumulated drift is drained once raw evidence clears and is not allowed to
relabel a physical fault as an attack. Under a safe-state command only the
command-dependent physics expectation is damped, so the speed mismatch that
justifies continued intervention remains visible; a minimum dwell keeps the
response from chattering through the intervention transient.

## Validation and limitations

- Run the matched scenario matrix and report precision, recall, F1,
  false-positive rate, latency, attack success, mitigation, and unsafe-command
  prevention.
- Include normal operation, cyber-only, physical-fault-only, and combined
  attack/fault cases.
- Keep hidden FMU state separate from detector inputs.
- Calibrate residual thresholds and thermal parameters before interpreting
  results beyond this benchmark.
- The project is simulation-only. It has no authenticated sensor protocol,
  industrial transport, hardware interface, functional-safety certification,
  or deployment recommendation.
