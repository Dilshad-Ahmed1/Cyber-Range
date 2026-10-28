# Live Twin Server

`server/twin_pipeline.py` is the shared induction-motor estimator, detector/severity, predictor, controller, and trial-oracle implementation used by both batch and live modes. The live server defaults to `models/InductionMotorDigitalTwin18kW.fmu` and accepts only the MSL 18.5 kW induction FMU.

Run from the repository root after exporting the FMU:

```powershell
.\.venv\Scripts\python.exe -m server.live_server --host 127.0.0.1 --port 8000
```

- `GET /health` reports whether a session is running, its trial ID/scenario,
  current tick, schema version, whether API auth is required, a `security`
  summary (status, totals, last event, fail-safe reason), and detection totals.
- `POST /trials/start` starts one session with scenario, controller, participant, condition, duration, and an optional cyber attack scenario. `trial_id` must be a UUID; participant IDs, `step_s`, `stop_s`, and cyber values are bounded.
- `POST /trials/stop` cancels the active session and releases the single-trial slot. A second start request receives HTTP 409 while a trial is active.
- `WebSocket /ws` broadcasts the versioned payload defined by `schema/twin_state_v1.json`, including the `security` and `cyber` blocks. Connections beyond `security.max_websocket_clients` are closed with code 1013. With auth enabled, pass `?token=` or an `Authorization` header.
- `POST /respond` scores and persists a participant action.

Set `CYBER_RANGE_API_TOKEN` to require `Authorization: Bearer <token>` on
`/trials/start`, `/trials/stop`, and `/respond` (compared in constant time).
Auth stays optional on loopback so local development works; any non-loopback
deployment must also terminate TLS and share the token with the operator UI.
FMU paths must resolve inside `models/`. Response headers include `nosniff`,
`DENY` framing, `no-referrer`, a `default-src 'none'` CSP, and `no-store` on
control/health routes.

Security configuration lives in the `security` block of `config/twin_config.yaml`:
`require_signature` (rejects unsigned commands; requires
`CYBER_RANGE_COMMAND_SIGNING_KEY` as base64 or hex, >= 16 bytes), `audit_dir`
(JSONL event sink), `max_retained_events`, `max_retained_states`, and
`max_websocket_clients`. A policy rejection stops the trial with a bounded
safe-stop command, records a `fail_safe` audit event, and is visible in the
state payload and `/health`.

Cyber attack defaults live in the `cyber_attacks` block. Ground truth is
returned only by the start response and written to
`results/security/<trial>_detection.json`; the broadcast `cyber` block contains
detector output (alert, risk, diagnosis, residuals), not the injected label.

Both Streamlit live-study view and future Unity/WebXR clients must consume this same payload. BaSyx is an optional AAS snapshot path and is not the real-time transport.

The payload separately exposes `controller.operating_mode` and `trial.action_label`. The `shutdown` label is an experimental reinterpretation of `EMERGENCY` for the human-subjects study. It is not a command issued by the automatic controller, which currently derates to its minimum configured load.

The induction model has no radial dynamics. `bearing_wear_proxy` is a friction-only proxy and does not create vibration telemetry.
