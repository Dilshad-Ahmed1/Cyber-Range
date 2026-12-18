# Simulation Cybersecurity API

The API controls a local FMU-backed motor simulation. It is not a hardware
gateway.

Start from the repository root after installing dependencies and generating
`models/InductionMotorDigitalTwin18kW.fmu`:

```powershell
.\.venv\Scripts\python.exe -m server.live_server --host 127.0.0.1 --port 8000
```

## Endpoints

- `GET /health`: unauthenticated liveness, active trial identifiers and
  aggregate boundary counters. It omits audit details, detection metrics and
  fail-safe reasons.
- `GET /trials/detection`: protected per-trial detection summary.
- `POST /trials/start`: starts one bounded FMU simulation with an optional
  physical-fault negative control and simulated cyberattack.
- `POST /trials/stop`: cancels the active simulation.
- `POST /demo/attack`: accepts one bounded, predefined attack profile when the
  motor operator opted into remote demo mode for that trial.
- `WebSocket /ws`: streams the `twin_state_v1` state including cyber diagnosis,
  detector evidence, predictions, command path and plant/observed telemetry.

When `CYBER_RANGE_API_TOKEN` is configured, trial lifecycle, detection and
WebSocket access require the token. Authentication is optional for local
development. Binding beyond loopback requires `CYBER_RANGE_API_TOKEN`.
Enabling remote demo mode for a trial requires both `CYBER_RANGE_API_TOKEN` and
`CYBER_RANGE_DEMO_TOKEN`. `POST /demo/attack` always requires the separate demo
token; that token cannot start or stop trials. Remote demonstration is limited
to one predefined profile per opted-in trial, for at most 60 seconds. Use only
a trusted private network and an authorized project simulation. Do not expose
the development server directly to the internet; use a trusted TLS-terminating
reverse proxy on networks that are not isolated.

The three live modes are `no_detection`, `detection_only`, and `prevention`.
No-detection disables the cyber detector for the live pipeline. Detection-only
records evidence without intervening. Prevention uses signed bounded commands,
substitutes a safe simulation command when a command is rejected or an alert
fires, and filters simulated telemetry after detection. None of these modes is
a hardware safety function.

`security.require_signature` in `config/twin_config.yaml` can require command
HMAC verification; set `CYBER_RANGE_COMMAND_SIGNING_KEY` as base64 or hex with
at least 16 bytes. Live prevention uses a process-local ephemeral signing key
when no key is configured; this is demonstration behavior, not production key
management.

Attack labels and onset are evaluation ground truth. They are returned by the
start/protected detection APIs and stored under `results/security/`; they are
not included in the live WebSocket state.
