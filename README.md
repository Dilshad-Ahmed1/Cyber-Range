# Cyber-Resilient Industrial Motor Control Using a Physics-Informed Digital Twin

This repository is a **simulation-only cybersecurity research project** for an
18.5 kW squirrel-cage induction motor. A Modelica FMU supplies motor physics;
a Python digital twin estimates thermal state, predicts near-future
temperature, distinguishes cyber evidence from physical degradation, and
supports evaluation of command/telemetry defenses.

There is no PLC, VFD, fieldbus, hardware adapter, or hardware deployment code.
Cyberattacks are injected only into the local simulation boundary. Results are
research evidence for the stated model and are not safety certification.

## What is included

- Modelica induction-motor plant and FMI 2.0 runtime.
- Replaceable simulation plant/communication interfaces, physical-fault
  profiles for diagnostic controls, thermal estimator and predictor.
- Command validation, HMAC signature verification, replay/freshness checks,
  telemetry plausibility/replay checks, and structured audit events.
- Cyberattack scenarios, physics-informed cyber-physical detection, and
  cyber-versus-physical diagnosis.
- Live, token-protected simulation API and cybersecurity monitor.
- Matched cybersecurity experiments and metrics for:
  - **No security:** attack injection reaches the simulation without cyber
    detection or boundary enforcement.
  - **Detection-only:** cyber detector and audit are active; no intervention is
    applied.
  - **Detection and prevention:** signed commands, command/telemetry policy,
    and safe-state command selection after a policy rejection or cyber alert.

The proposed simulation mode uses a process-local signing key generated for
each run. It is not a production key-management scheme.

## Project layout

- `models/`, `simulation/`, `plant/`: induction FMU, runtime, plant contract and
  simulation adapter.
- `twin/`, `estimation/`, `prediction/`, `control/`: observer, physical-fault
  diagnosis, consequence prediction and thermal supervisory controllers.
- `cybersecurity/`, `communication/`: attack scenarios, detection, command and
  telemetry policy, and audit events.
- `server/`, `schema/`: live cybersecurity API and versioned state payload.
- `experiments/`: single-run simulation and matched campaign runner.
- `analysis/`: cybersecurity-only evaluation metrics.
- `ui/`: live monitor, experiment launcher and campaign-result viewer.
- `faults/`: simulated physical-degradation profiles used to test
  cyber-versus-physical classification.

## Setup

Use Python 3.12 or newer. OpenModelica 1.27.1 with Modelica Standard Library
4.1.0 is needed only to generate the FMU; a generated local FMU is ignored by
Git.

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

Generate the FMU if it is not already present:

```powershell
.\.venv\Scripts\python.exe scripts\export_induction_fmu.py --overwrite
```

The exporter checks the model/MSL versions, builds FMI 2.0 Co-Simulation, and
validates required variables. The model provenance and limitations are in
[INDUCTION_MOTOR_REFERENCE.md](INDUCTION_MOTOR_REFERENCE.md).

## Quick start (Linux/macOS)

The wrappers in `scripts/` resolve the repository root themselves, so they can
be called from any working directory. First-time setup:

```bash
./scripts/setup.sh
./scripts/export_fmu.sh   # requires OpenModelica 1.27.1 with MSL 4.1.0
```

Start the simulation API and the Streamlit monitor together (Ctrl-C stops
both):

```bash
./scripts/start.sh
```

Open `http://127.0.0.1:8501` and set the server URL to
`http://127.0.0.1:8000`. If `CYBER_RANGE_API_TOKEN` is set on the server,
enter the same value in the UI. Logs are written under `results/logs/`.

Other tasks:

```bash
./scripts/test.sh                     # pytest (extra arguments forwarded)
./scripts/campaign.sh                 # core campaign with documented defaults
./scripts/campaign.sh --scenario all  # full campaign
./scripts/live_server.sh              # API only
./scripts/ui.sh                       # UI only (second terminal)
./scripts/validate.sh                 # nominal FMU validation
./scripts/export_fmu.sh --force       # regenerate the FMU
```

Useful environment variables: `PYTHON_BIN` (interpreter used by `setup.sh`),
`OMC` or `OPENMODELICAHOME` (FMU export), `CYBER_RANGE_HOST` and
`CYBER_RANGE_PORT` (API), `STREAMLIT_PORT` (UI), and `CYBER_RANGE_API_TOKEN`.
When changing `CYBER_RANGE_PORT`, update the server URL in the UI as well.

## Run cybersecurity experiments

The default `core` campaign includes normal operation, command tampering, a
physical cooling failure, and a combined false-data/cooling-failure case. Each
case is run under all three security modes with the same controller and
simulation parameters:

```powershell
.\.venv\Scripts\python.exe -m experiments.run_cyber_campaign `
  --scenario core `
  --stop 120 `
  --step 0.5 `
  --onset 30
```

Run the full set of attack types and physical-fault controls:

```powershell
.\.venv\Scripts\python.exe -m experiments.run_cyber_campaign `
  --scenario all `
  --stop 120 `
  --step 0.5 `
  --onset 30
```

Run a specific attack, physical fault, or combined case:

```powershell
.\.venv\Scripts\python.exe -m experiments.run_cyber_campaign `
  --attack-kind command_tampering `
  --physical-fault cooling_failure `
  --stop 120 `
  --step 0.5 `
  --onset 30
```

Use `--scenario normal`, `cyberattack`, `physical_fault`, or `combined` for
focused sets. Choose `--security-mode no_security`, `detection_only`, or
`detection_and_prevention` to run a single comparison arm. Campaigns are saved
under timestamped directories in `results/cybersecurity/`, with per-run CSV,
metrics JSON, audit JSON, `comparison.csv`, and `campaign.json`.

The metrics include precision, recall, F1, false-positive rate, detection
latency, attack success rate, unsafe-command prevention rate, and simulated
unsafe-temperature observations. Attack success rate is the share of active
attack samples that affect the simulated input path. Unsafe-command prevention
rate is computed only for command-attack samples; non-applicable denominators
are reported as zero.

To re-score result CSVs:

```powershell
.\.venv\Scripts\python.exe -m analysis.cybersecurity_metrics `
  .\results\cybersecurity\<campaign-folder>
```

## Live monitor

Run the live simulation API and Streamlit client in separate terminals:

```powershell
.\.venv\Scripts\python.exe -m server.live_server --host 127.0.0.1 --port 8000
.\.venv\Scripts\python.exe -m streamlit run ui\app.py
```

The app can start/stop simulated trials, show detector evidence and security
audit events, export an incident snapshot, launch matched campaigns, and inspect
evaluation metrics. Configure `CYBER_RANGE_API_TOKEN` on the server to protect
trial controls and detection summaries. For remote UI access, use a trusted
TLS-terminating reverse proxy; do not expose the development server directly.

## Two-laptop simulation demonstration

This demonstration connects a second app instance to the first laptop's
**simulation API only**. It does not connect to or send commands to a physical
motor, PLC, VFD, or other device. Run both laptops on a trusted private network
and only against a simulation you own or are authorized to demonstrate.

On the motor laptop, use separate, non-empty tokens for operator controls and
the restricted demo-attack endpoint. Keep them private and share only the demo
token with the attacker laptop:

```powershell
$env:CYBER_RANGE_API_TOKEN = "<private operator token>"
$env:CYBER_RANGE_DEMO_TOKEN = "<separate demo-only token>"
python -m server.live_server --host 0.0.0.0 --port 8000
streamlit run .\ui\app.py
```

The API refuses a non-loopback bind unless `CYBER_RANGE_API_TOKEN` is set, and
remote demo opt-in requires both configured tokens. In the motor UI, select a
cybersecurity mode, enable **Allow one remote demo
attack this trial**, and start the simulation. Find the motor laptop's local
IP address with `ipconfig`; permit TCP port 8000 only on the trusted private
network using the operating-system firewall.

On the attacker laptop, install the same project dependencies, then run:

```powershell
streamlit run .\ui\app.py
```

Choose **Attacker station**, enter the motor laptop's URL (for example
`http://192.168.1.25:8000`) and the demo-only token, and select one predefined
attack profile. The demo endpoint allows one profile per trial, with a maximum
duration of 60 seconds; it does not accept arbitrary commands, scripts, or
payloads. Use an end-to-end trusted TLS setup instead of plain HTTP if the
demonstration network is not isolated and trusted.

The motor view presents controller-intended, attacker-modified, and applied
command values, alongside plant and twin-observed telemetry. Modified values
are highlighted. The three live modes are:

- **No detection:** the cyber detector is disabled and the bounded simulated
  attack is allowed through the demo command path.
- **Detection only:** detector evidence is shown, but the simulated command
  path is not intervened on.
- **Prevention:** a rejected command or cyber alert selects a bounded safe
  simulation command; telemetry injection is filtered after an alert.

These are educational simulation behaviors, not safety guarantees. Stop the
trial and shut down the API when the demonstration is complete.

Server endpoints:

- `GET /health`: liveness and bounded security counters.
- `GET /trials/detection`: token-protected detection summary.
- `POST /trials/start`, `POST /trials/stop`: token-protected simulation
  lifecycle.
- `POST /demo/attack`: demo-token-protected, one-shot predefined simulation
  attack injection; requires the motor operator to opt in on trial start.
- `WebSocket /ws`: live twin, cyber verdict and security-event state.

## Tests

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

FMU integration tests run when the generated FMU exists; otherwise those tests
skip explicitly. The cyber experiment tests cover the FMU-backed prevention
path and the campaign metric contract.

## Interpretation and limitations

- The MSL benchmark is not an identified commercial motor. Thermal parameters,
  fault magnitudes, and the 100/120 °C thresholds are model/study assumptions.
- Physical-fault profiles are negative controls for diagnosis; they are not
  cyberattacks.
- Telemetry is checked for plausibility and replay but is not cryptographically
  authenticated. A physically plausible forged frame can evade these checks.
- Detector thresholds and safe-state behavior need calibration and hazard
  analysis before any real equipment could be considered.
- The project does not implement hardware communication or claim real-time,
  functional-safety, or industrial-security certification.
