# Cybersecurity-Ready Motor Digital Twin Architecture

This repository implements a simulation foundation for a cyber-resilient
industrial motor control project. The only plant is the 18.5 kW MSL 4.1.0
squirrel-cage induction benchmark. A command/telemetry security boundary with an
audit trail, live cyberattack injection, a cyber-physical detector with
cyber-versus-physical diagnosis and detection metrics, and token-protected live
control are implemented. Modbus/fieldbus adapters, authenticated telemetry
frames, ML, and autonomous risk policies are not. See
[threat-model.md](threat-model.md) for assets, threats, controls, and residual
risk.

## Runtime boundary

```text
Controller / digital twin
          |
          v
CommunicationInterface
          |
SimulatedCommunication       future industrial transport
          |                   (PLC / Modbus TCP / VFD)
          v
      PlantInterface
          |
      FMUPlant                future HardwarePlant
          |                   (real sensors and drive)
          v
OpenModelica FMI 2.0 FMU
```

`plant.interface.PlantInterface` is the application-facing plant contract.
Controllers and future security code should use `PlantState` and
`ControlCommand`, not FMI variables or hardware-specific APIs.

`PlantState` contains observable motor/drive channels: timestamp, speed,
sensor and frame temperatures, current, line voltage, power, torque, frequency,
power factor, and voltage imbalance. The current motor has no radial vibration
model, so vibration is unavailable rather than reported as measured zero. The
contract deliberately omits hidden FMU fault inputs, true winding temperature,
and true thermal margin.

`ControlCommand` contains timestamp, speed/load/cooling requests, command ID,
source metadata, and optional metadata. The plant adapter translates it into
FMU inputs or, later, device-protocol values.

## Current implementation

- `plant/simulated/fmu_plant.py` owns the FMU-backed plant adapter.
- `simulation/fmu_runtime.py` remains the low-level FMI lifecycle wrapper.
- `communication/simulated.py` provides the current in-process transport.
- `plant/hardware/interface.py` is the explicit future hardware boundary and
  does not pretend that hardware exists.
- `faults/physical.py` owns induction physical degradation profiles and FMU
  fault injection. These profiles are not cybersecurity attacks.
- `estimation/thermal_state.py` exposes the retained model-based observer.
- `prediction/thermal.py` exposes the retained thermal predictor.
- `faults/diagnostics.py` exposes the retained physical diagnostic logic.
- `control/` retains the baseline, adaptive, and constrained controllers.
- `experiments/experiment_runner.py` and `server/live_server.py` both run
  through `SimulatedCommunication -> FMUPlant -> FMURuntime`.

The FMU adapter has a simulation-only `read_simulation_evaluation()` method.
This is intentionally outside `PlantInterface` and is used only for offline
metrics and result files. It must not be passed to controllers, estimators,
diagnostics, the live state schema, AAS snapshots, or future cybersecurity
logic.

## Security boundary

The security layer is a policy-enforcing wrapper at the transport boundary
rather than a separate adapter: `PlantCommunication` validates and audits every
`ControlCommand` and `PlantState` that crosses it.

```text
PlantState -> security policy + audit -> controller/twin
Controller command -> signing -> security policy + audit -> plant
```

- `CommandSecurityPolicy` rejects untrusted sources, out-of-range setpoints,
  non-finite values, oversized metadata, stale timestamps, replayed command IDs,
  and bad HMAC-SHA256 signatures. `seen_ids_path` persists accepted IDs so a
  replay is caught after a process restart; `max_command_age_s` plus `clock`
  enable wall-clock freshness checks on hardware.
- `StateSecurityPolicy` rejects non-finite/implausible telemetry and repeated
  identical frames.
- `SecurityAuditLog` keeps a bounded trail (`results/security/*.jsonl`) and
  feeds the `security` block of `twin_state_v1`, `/health`, and the UI.
- The live loop turns a rejection into a safe stop command, an audit event, and
  a visible `fail_safe` status instead of a silent task failure.

## Cyber-physical detection

`server/twin_pipeline.py` runs `CyberPhysicalDetector` every control cycle and
exposes the result as `PipelineResult.cyber` and the `cyber` block of
`twin_state_v1`:

- network score (command source, finiteness, setpoint bounds)
- speed residual vs the commanded reference
- sensor vs observer winding temperature
- frame-model innovation
- power-balance (observed electrical-minus-shaft loss vs expected loss)
- telemetry frame-replay fingerprints
- CUSUM accumulation for slow drift

Replay detection distinguishes a manipulated frame from steady output: a
repeat is an immediate replay when the frame timestamp moves backwards or the
frame reappears out of order. Consecutive identical frames with advancing
timestamps are tolerated for two cycles, then treated as frozen/looped
telemetry. This keeps a settling motor from being labelled an attack while
still catching the live replay scenario, whose frames carry the original
timestamp.

Alerts require persistence across cycles and are suppressed during warmup. The
diagnosis is one of `none`, `suspect`, `cyber`, or `physical`; a pure thermal or
mechanical residual is labelled `physical` so physical degradation is not
reported as an attack. `cybersecurity/metrics.py` summarizes precision, recall,
F1, false-positive rate, and detection latency per trial.

The Streamlit operator client renders the `cyber` and `security` blocks as a
verdict card, boundary card, detector-signal bars, residual metrics, a
per-browser detection history, a boundary-event table, and an incident-snapshot
download. With auto-refresh enabled it polls `/ws` every 1, 2, or 5 seconds;
history is client-side and never written into the broadcast payload.

Live scenarios in `cybersecurity/cyber_attacks.py` can alter commands after
signing (`command_tampering`, `unauthorized_command`) or telemetry after
transport validation (`sensor_spoofing`, `false_data_injection`,
`gradual_manipulation`, `replay`). Attack kind, onset, and active flags are
ground truth for evaluation only: they are returned by the trial-start response
and written to `results/security/<trial>_detection.json`, never placed in the
broadcast state.

## Server hardening

- Mutating HTTP routes (`/trials/start`, `/trials/stop`, `/respond`) require a
  constant-time-compared bearer token when `CYBER_RANGE_API_TOKEN` is set.
  `/ws` accepts `?token=` or the `Authorization` header. `/health` stays
  unauthenticated and returns liveness, trial identifiers, and boundary counts
  only: no event details, fail-safe reasons, or detection metrics.
- `GET /trials/detection` is token-protected and returns the per-trial
  detection summary (confusion matrix, precision, recall, F1, false-positive
  rate, latency, boundary counts). Study ground truth stays out of `/health`
  and out of the WebSocket broadcast.
- `trial_id` must be a UUID, participant IDs are bounded and character-checked,
  `step_s`/`stop_s`/cyber values are bounded, FMU paths must resolve under
  `models/`, and WebSocket frame size and retained state/client counts are
  capped.
- Responses carry `nosniff`, `DENY` framing, `no-referrer`,
  `default-src 'none'` CSP, and `no-store` on control/health routes.

## BaSyx transport hardening

`BaSyxBridge` requires an absolute `http(s)` URL without embedded credentials or
query/fragment, enforces a host allowlist (loopback by default,
`CYBER_RANGE_BASYX_ALLOWED_HOSTS` for deployments), requires HTTPS for
non-loopback hosts, attaches an optional `CYBER_RANGE_BASYX_TOKEN` bearer token,
keeps TLS verification on, and refuses redirects.

Telemetry integrity is currently plausibility + frame-replay based; it does not
authenticate state frames. Command modification/blocking remains operator-driven
(plus fail-safe stop), not an autonomous policy.

## Replacing simulation with hardware

When the motor, VFD, PLC, and sensors become available, implement the concrete
`HardwarePlant` and PLC/VFD `CommunicationInterface` adapter. Replace
`FMUPlant` and `SimulatedCommunication`; the existing controllers, estimator,
predictor, diagnostics, experiment coordination, and security boundary should
continue to use the same `PlantState` and `ControlCommand` contracts.