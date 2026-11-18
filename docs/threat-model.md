# Threat Model — Cyber-Resilient Motor Digital Twin

This document describes the assets, trust boundaries, threats, implemented
controls, and residual risk for the simulation/digital-twin foundation. It is a
living document: update it when a transport, endpoint, or deployment assumption
changes.

## Scope

In scope:

- `communication/` command and telemetry boundary
- `server/` live trial API, WebSocket state broadcast, and experiment pipeline
- `integration/basyx_bridge.py` AAS snapshot synchronization
- `cybersecurity/` attack catalog, injection scenarios, and detector
- `ui/` operator client
- local result and audit files under `results/`

Out of scope:

- The FMU/Modelica plant model and FMI runtime internals
- Real PLC/VFD/sensor firmware, Modbus TCP, and fieldbus transports (not
  implemented)
- OS, container runtime, Python interpreter, and dependency supply-chain
  compromise beyond pinned versions and CI
- Participant data governance and study ethics (separate protocol)

Physical fault profiles in `faults/` are **not** cyberattacks. The detector must
not label a plausible thermal or mechanical degradation as cyber without
independent command/network/replay evidence.

## Assets

| Asset | Why it matters | Location |
| --- | --- | --- |
| Actuator setpoints | Direct control of motor speed, load, cooling | `ControlCommand` |
| Telemetry | Drives observer, severity, and operator decisions | `PlantState` |
| Twin state / broadcast | Operator situation awareness | `twin_state_v1` |
| Cyber ground truth | Study validity; leaking it invalidates responses | detection JSON only |
| Command signing key | Authenticity of controller commands | `CYBER_RANGE_COMMAND_SIGNING_KEY` |
| API bearer token | Authorizes trial control | `CYBER_RANGE_API_TOKEN` |
| BaSyx bearer token / TLS | Authorizes and protects AAS writes | `CYBER_RANGE_BASYX_TOKEN` |
| Audit trail | Forensics and denied-event accounting | `results/security/` |
| Experiment results | Reproducibility evidence | `results/` |

## Trust boundaries

```text
 Operator UI ──HTTP(S) + bearer token──┐
 WebSocket client ──WS(S) + token──────┤
                                       v
                              Live trial server
                                       │
             signed commands / policy + audit
                                       v
                          SimulatedCommunication
                                       │
                                       v
                                    FMUPlant

 Experiment runner ──HTTPS + token──> BaSyx AAS (optional)
```

1. **Operator → server.** Untrusted network client. Mutating routes
   (`/trials/start`, `/trials/stop`, `/respond`) require a bearer token when
   `CYBER_RANGE_API_TOKEN` is set; `/ws` accepts `?token=` or an
   `Authorization` header. `/health` is unauthenticated but returns liveness
   and boundary counts only. Detection metrics (confusion matrix and detection
   latency) are study ground truth and are served only by the token-protected
   `GET /trials/detection`.
2. **Controller → plant.** Every command is validated by
   `CommandSecurityPolicy` before it reaches the plant. Signed commands are
   verified with HMAC-SHA256 and compared in constant time.
3. **Plant → twin.** Telemetry is checked for finiteness, ranges, monotonic
   timestamps, repeated identical frames, and model plausibility. Frames are
   not cryptographically authenticated.
4. **Server → BaSyx.** HTTPS is required for non-loopback hosts, hosts are
   allowlisted, redirects are refused, and an optional bearer token is attached.
5. **Local filesystem.** Audit/result paths are derived from sanitized trial
   identifiers (`_safe_filename`) and client `trial_id` values must be UUIDs.
6. **Human subject.** The broadcast state intentionally omits cyber attack
   kind, onset, and active flags so the study is not trivially answerable.

## Threats and controls

| # | Threat (STRIDE / MITRE ICS) | Vector | Implemented control | Detection / evidence |
| --- | --- | --- | --- | --- |
| T1 | Spoofed/unauthorized command (T0855) | Direct command injection, wrong `source` | Source allowlist, finite/range checks, fail-safe stop | Audit `deny`, `security.status = blocked/fail_safe` |
| T2 | Command replay (T0830/T0855) | Resend captured command | Unique `command_id`, bounded persistent LRU, duplicate-timestamp rejection when no ID | `replay` audit rule, rejected command |
| T3 | Command tampering (T0836) | MITM modifies load/speed after signing | HMAC-SHA256 over canonical fields; signature verified at boundary | Signature failure audit; detector `telemetry_or_command_manipulation` |
| T4 | Stale command | Delayed/reordered frame | Optional wall-clock `max_command_age_s` freshness | Stale audit rule |
| T5 | Sensor spoofing / false data (T0856) | Modify temperature, speed, power | Plausibility, twin residual, frame-replay fingerprint, power-balance invariant | `cyber.diagnosis = cyber`, risk and reason |
| T6 | Gradual manipulation | Slow drift below static thresholds | CUSUM accumulation plus persistence debounce | `accumulated residual drift`, rising `cyber.cusum` |
| T7 | Telemetry replay (T0856) | Resend a valid frame | Fixed captured-frame injection, bounded fingerprint history, timestamp-regression/out-of-order match, steady-frame tolerance | `replay_detected`, `attack_kind = replay` |
| T8 | Denial of service (T0814) | Flood states, clients, or huge frames | Bounded retained states, max WS clients, `ws_max_size` (1 MiB), duplicate-cycle rejection | Bounded memory; connection close `1013` |
| T9 | Unauthenticated trial control | Call `/trials/start` or `/respond` remotely | Bearer token, constant-time compare | HTTP `401`, `WWW-Authenticate` |
| T10 | Path traversal via FMU/trial ID | `fmu=../../...`, hostile `trial_id` | FMU must resolve under `models/`; trial IDs are UUIDs; filenames sanitized | HTTP `400/422`, `_safe_filename` |
| T11 | BaSyx credential/endpoint redirect (T0832/T0886) | Redirect AAS writes to attacker host, plain HTTP downgrade | Host allowlist, HTTPS for remote, no URL credentials, redirects refused, TLS verify on | Constructor error; `RuntimeError` on redirect |
| T12 | AAS property injection | Unknown or oversized properties | Schema allowlist, finite conversion, unknown-property `KeyError` | Rejected write |
| T13 | Operator over-trust / answer leak | Cyber truth in broadcast or unauthenticated health | Ground truth only in `*_detection.json`, the start response, and the token-protected `/trials/detection`; `/health` is liveness-only; `cyber` block carries detection output, not labels | Schema/endpoint review and tests |
| T14 | Missing audit trail | Silent rejection | `SecurityAuditLog` JSONL sink, bounded memory, `denied`/`fail_safe` counters | `results/security/*.jsonl`, `/health` |
| T15 | Response-header abuse | Sniffing, framing, caching | `nosniff`, `DENY` framing, `no-referrer`, CSP `default-src 'none'`, `no-store` on control/health routes | HTTP headers |

## Detection design

`CyberPhysicalDetector` combines independent signals per control cycle:

- **Network:** command source, finiteness, and actuator bounds.
- **Twin:** measured speed vs commanded speed, sensor vs observer temperature,
  frame-model innovation.
- **Physics:** observed electrical-minus-shaft loss vs the expected loss model.
- **Replay:** exact telemetry fingerprint in a bounded recent history. A
  repeat counts immediately only if the timestamp regresses or the frame
  reappears out of order; consecutive identical frames with advancing
  timestamps are tolerated for two cycles, then treated as frozen/looped
  telemetry. This avoids labelling a settling motor as an attack while still
  catching the live replay scenario.
- **CUSUM:** accumulated residual, so low-and-slow manipulation eventually
  crosses even when each sample stays under the instantaneous threshold.

Alerts are debounced by `persistence_cycles` and suppressed for
`warmup_cycles`. `diagnosis` separates `cyber`, `physical`, `suspect`, and
`none`: a pure thermal residual is reported as `physical`, not an attack, which
preserves the study's "do not interpret physical faults as cyberattacks"
requirement. `cybersecurity/metrics.py` produces confusion-matrix precision,
recall, F1, false-positive rate, and detection latency per trial.

## Residual risk and deferred controls

- **Telemetry is not authenticated.** Integrity is plausibility + frame-replay
  based. A forged frame that stays physically plausible may pass. Full frame
  signing/MACs would require a keyed sensor transport and is deferred.
- **Bearer tokens are optional by default** so loopback development works. Any
  non-loopback deployment must set `CYBER_RANGE_API_TOKEN` and terminate TLS at
  a trusted reverse proxy; otherwise tokens travel in clear text.
- **No rate limiting or account lockout.** DoS controls are bounded resources,
  not per-client quotas.
- **No protocol implementation.** Modbus TCP/OPC UA adapters and their
  authentication/segmentation controls do not exist yet.
- **Local users are trusted.** A local process that can read environment
  variables or `results/security/` is outside the boundary.
- **Dependency and model supply chain.** Dependencies are pinned and CI runs
  tests, but there is no artifact signing or SBOM attestation.
- **No automatic `ALLOW`/`MODIFY`/`BLOCK` risk policy.** Detection informs a
  human/fail-safe path; it does not autonomously rewrite setpoints.
- **FMU/Modelica limitations.** Some physical fault amplitudes are assumptions;
  detector thresholds therefore need validation against hardware data.

## Deployment checklist

1. Set `CYBER_RANGE_COMMAND_SIGNING_KEY` and `security.require_signature: true`.
2. Set `CYBER_RANGE_API_TOKEN`; share it with the operator UI out of band.
3. Bind the server to loopback (`--host 127.0.0.1`) or place it behind a
   TLS-terminating reverse proxy with authentication.
4. For remote BaSyx, use `https://`, set `CYBER_RANGE_BASYX_ALLOWED_HOSTS`, and
   set `CYBER_RANGE_BASYX_TOKEN`; keep TLS verification enabled.
5. Mount `results/security/` on durable, access-controlled storage.
6. Do not publish `results/security/*_detection.json` to participants.
7. Re-run `python -m pytest -q` and review `/health` security/detection fields.
