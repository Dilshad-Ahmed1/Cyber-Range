# Simulation Cybersecurity Architecture

The application is a closed-loop simulation. The Modelica induction-motor FMU
is the only plant; no physical communication transport or hardware integration
is present.

```text
                  cyberattack injection
                   /               \
                  v                 v
FMUPlant -> observed telemetry -> TwinPipeline -> candidate command
    ^                                 |                |
    |                                 |         command attack
    |                                 v                v
    +-- simulated actuation <- prevention policy <- CommandSecurityPolicy
                                      |
                                      +--> SecurityAuditLog
```

In the matched experiment runner, command and telemetry attacks are injected at
the simulation boundary. The detection-only arm evaluates and logs twin
evidence but does not intervene. The proposed arm validates simulated telemetry
and signed commands, records policy decisions, and places the simulated drive
in a bounded safe state on rejection or a persistent cyber diagnosis. The
no-security arm passes attack inputs without detector decisions or enforcement.
Each arm uses the same FMU, scenario, onset, integration step, controller, and
duration.

## Core interfaces and components

- `plant/interface.py` defines `PlantState`, `ControlCommand`, and
  `PlantInterface`.
- `plant/simulated/fmu_plant.py` adapts the FMU runtime to that contract.
- `simulation/fmu_runtime.py` owns FMI lifecycle and typed I/O.
- `faults/physical.py` injects modeled degradations for negative-control and
  combined scenarios. These are not cyberattack profiles.
- `server/twin_pipeline.py` runs the observer, physical-fault diagnosis,
  consequence prediction, thermal controller, and cyber-physical detector.
- `cybersecurity/cyber_attacks.py` injects simulated command or telemetry
  manipulation without modifying FMU truth.
- `communication/security.py` validates commands and telemetry, including
  signatures, allowlists, setpoint limits, freshness and replay checks.
- `communication/audit.py` maintains bounded in-memory and optional JSONL
  security events.
- `experiments/experiment_runner.py` executes one scenario/security mode;
  `experiments/run_cyber_campaign.py` creates matched comparisons.
- `analysis/cybersecurity_metrics.py` calculates cyber detection and prevention
  measures from run outputs.
- `server/live_server.py` exposes simulation lifecycle, liveness, protected
  detection metrics, and WebSocket state.

## Data separation

`PlantState` and the twin pipeline receive observable channels only. Hidden FMU
fault parameters and true winding temperature are available through the
simulation-only `FMUPlant.read_simulation_evaluation()` path for consequence
metrics. They must not be passed to detection, diagnosis, prediction, or live
state construction.

Injected attack labels are available to the experiment evaluator and protected
research endpoint only. The WebSocket state contains detector evidence,
cyber-versus-physical diagnosis, prediction and security events, not attack
ground truth.

## Prevention decisions

- **Allow:** command and telemetry pass the configured policy.
- **Block:** the command/telemetry boundary rejects a policy violation; the
  proposed simulation arm sends the bounded safe-state command.
- **Modify:** the twin classifies persistent evidence as cyber and replaces the
  candidate command with the safe-state command.
- **Alert only:** detection-only arm reports an alert but passes the command
  unchanged.

The safe state in experiments is a zero-load request with minimum modeled
speed and full cooling. It is an experimental control action, not a validated
emergency-stop design.
