# Cybersecurity Research UI

The Streamlit app is limited to simulation cybersecurity work:

- Run a live FMU trial as the **motor simulator** or connect as the
  **attacker station** on a second laptop.
- View controller, attacker-modified and applied commands; compare plant
  telemetry with values observed by the twin; inspect cyber verdicts, physical
  diagnosis, detector signals, safe-state decisions and audit events.
- Launch matched no-security, detection-only, and prevention campaigns for
  normal, attack, physical-fault negative-control, and combined scenarios.
- Inspect precision, recall, F1, false-positive rate, latency, attack success,
  unsafe-command prevention, and campaign audit traces.

Run the API and UI in separate terminals after installing dependencies and
exporting the FMU:

```powershell
.\.venv\Scripts\python.exe -m server.live_server --host 127.0.0.1 --port 8000
.\.venv\Scripts\python.exe -m streamlit run ui\app.py
```

For local use, set `CYBER_RANGE_API_TOKEN` on the API and enter it in the motor
simulator UI. For two laptops, bind the API to the motor laptop's private LAN
interface and configure both `CYBER_RANGE_API_TOKEN` and a separate
`CYBER_RANGE_DEMO_TOKEN`. The motor operator must opt into remote demo attacks
when starting a trial; the attacker station can then submit one predefined
profile lasting no more than 60 seconds. It cannot send arbitrary commands or
target a physical device. Follow the network and token setup in the root
`README.md`.

The UI consumes the shared `schema/twin_state_v1.json` state payload and does
not duplicate detector or controller calculations.
