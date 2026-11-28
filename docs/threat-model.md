# Simulation Cybersecurity Threat Model

## Scope and trust boundary

This threat model covers local, authorized simulation runs, the Python live
server, its Streamlit client, and local result/audit files. It does not cover
real motors, PLCs, VFDs, fieldbus protocols, hardware firmware, external
deployment, or operation of physical equipment.

```text
Streamlit client -- optional local bearer token --> FastAPI simulation server
                                                   |
 cyberattack/fault shims --> FMU observations --> twin + detector
                                                   |
 signed command --> security policy + audit --> simulated FMU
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

## Safe-state behavior

The proposed experiment mode uses a signed, bounded safe-state command when
command/telemetry policy rejects data or the cyber detector raises a persistent
cyber diagnosis. The action is a simulation experiment, not an emergency stop
claim. Detection-only and no-security arms intentionally omit intervention to
provide baselines.

## Validation and limitations

- Run the matched scenario matrix and report precision, recall, F1,
  false-positive rate, latency, attack success, and unsafe-command prevention.
- Include normal operation, cyber-only, physical-fault-only, and combined
  attack/fault cases.
- Keep hidden FMU state separate from detector inputs.
- Calibrate residual thresholds and thermal parameters before interpreting
  results beyond this benchmark.
- The project is simulation-only. It has no authenticated sensor protocol,
  industrial transport, hardware interface, functional-safety certification,
  or deployment recommendation.
