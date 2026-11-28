# Cybersecurity Research UI

The Streamlit app is limited to simulation cybersecurity work:

- Start/stop a live FMU trial and view cyber verdicts, physical diagnosis,
  detector signals, decision status and audit events.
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

Set `CYBER_RANGE_API_TOKEN` on the API and enter the same token in the live
monitor for authenticated trial control. The UI reads the shared
`schema/twin_state_v1.json` payload and does not duplicate detector or
controller calculations.
