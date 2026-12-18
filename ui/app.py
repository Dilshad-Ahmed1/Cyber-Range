from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pandas as pd
import requests
import streamlit as st
from websockets.sync.client import connect

from cybersecurity.cyber_attacks import CyberAttackKind
from experiments.experiment_runner import SECURITY_MODES
from faults.physical import SCENARIO_DEFAULTS


RESULTS_ROOT = ROOT / "results" / "cybersecurity"
DEFAULT_FMU = ROOT / "models" / "InductionMotorDigitalTwin18kW.fmu"
ATTACKS = ["none", *(kind.value for kind in CyberAttackKind)]
PHYSICAL_FAULTS = ["none", *sorted(SCENARIO_DEFAULTS)]
SECURITY_MODE_LABELS = {
    "No detection": "no_detection",
    "Detection only": "detection_only",
    "Prevention": "prevention",
}
ATTACK_DETAILS = {
    "unauthorized_command": (
        "Simulates a command from an untrusted source that requests a speed "
        "setpoint beyond the normal controller request."
    ),
    "command_tampering": (
        "Changes the controller's load-torque command before it reaches the "
        "simulated motor."
    ),
    "sensor_spoofing": (
        "Offsets the reported winding-temperature sensor while the FMU plant "
        "continues to evolve normally."
    ),
    "replay": (
        "Resends a previously observed telemetry frame to demonstrate stale "
        "or replayed data detection."
    ),
    "false_data_injection": (
        "Changes the reported speed telemetry and command-path load request."
    ),
    "gradual_manipulation": (
        "Ramps reported speed and load-command values gradually over the "
        "selected interval."
    ),
}
METRIC_COLUMNS = [
    "scenario",
    "security_mode",
    "precision",
    "recall",
    "f1",
    "false_positive_rate",
    "detection_latency_s",
    "attack_success_rate",
    "unsafe_command_prevention_rate",
]

st.set_page_config(
    page_title="Motor Cybersecurity Research",
    page_icon="🛡️",
    layout="wide",
)


def _headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"} if token else {}


def _request_error(error: requests.RequestException) -> str:
    if error.response is None:
        return str(error)
    try:
        detail = error.response.json().get("detail", error.response.text)
    except ValueError:
        detail = error.response.text
    return f"HTTP {error.response.status_code}: {detail}"


def _record_live_history(state: dict) -> pd.DataFrame:
    history = st.session_state.setdefault("cyber_history", [])
    tick = state.get("tick")
    if not history or history[-1].get("tick") != tick:
        cyber = state.get("cyber") or {}
        scores = cyber.get("scores") or {}
        history.append(
            {
                "tick": tick,
                "time_s": state.get("simulation_time_s", 0.0),
                "risk": cyber.get("risk", 0.0),
                "combined": scores.get("combined", 0.0),
                "cusum": cyber.get("cusum", 0.0),
                "alert": cyber.get("alert", False),
            }
        )
    return pd.DataFrame(history[-500:])


def _render_audit(events: list[dict]) -> None:
    st.subheader("Security audit events")
    if not events:
        st.info("No boundary or detection events have been recorded.")
        return
    frame = pd.DataFrame(
        [
            {
                "time (s)": event.get("simulation_time_s"),
                "category": event.get("category", ""),
                "decision": event.get("decision", ""),
                "rule": event.get("rule", ""),
                "source": event.get("source", ""),
                "detail": event.get("detail", ""),
            }
            for event in reversed(events)
        ]
    )
    st.dataframe(frame, width="stretch", hide_index=True)


def _render_live_state(state: dict) -> None:
    cyber = state.get("cyber") or {}
    security = state.get("security") or {}
    faults = state.get("faults") or {}
    scores = cyber.get("scores") or {}
    residuals = cyber.get("residuals") or {}
    controller = state.get("controller") or {}
    thermal = state.get("estimated_thermal") or {}
    prediction = state.get("prediction") or {}
    detection_label = (
        "CYBER ALERT"
        if cyber.get("alert")
        else "PHYSICAL FAULT"
        if faults.get("alarm")
        else "MONITORING"
    )
    live_io = state.get("live_io") or {}
    attack = live_io.get("attack") or {}
    command = live_io.get("command") or {}
    telemetry = live_io.get("telemetry") or {}
    mode = state.get("security_mode", "prevention")

    st.caption(
        f"Schema {state.get('schema_version', 'unknown')} · "
        f"tick {state.get('tick', 0)} · "
        f"simulation {float(state.get('simulation_time_s', 0.0)):.1f} s · "
        f"mode {mode.replace('_', ' ')}"
    )
    trial = state.get("trial") or {}
    trial_status = trial.get("status")
    if trial_status == "failed":
        st.error(
            "Trial stopped unexpectedly: "
            f"{trial.get('last_error') or 'unknown error'}"
        )
    elif trial_status == "completed":
        st.success("Trial completed.")
    elif trial_status == "stopped":
        st.warning("Trial was stopped before the requested end time.")
    with st.container(horizontal=True):
        st.metric("Cyber verdict", detection_label, border=True)
        st.metric("Diagnosis", cyber.get("diagnosis", "none"), border=True)
        st.metric("Risk score", f"{float(cyber.get('risk', 0.0)):.2f}", border=True)
        st.metric("Security decision", command.get("decision", "unknown"), border=True)

    with st.container(border=True):
        st.subheader("Scenario in progress")
        kind = attack.get("kind")
        if kind:
            st.markdown(
                f"**{kind.replace('_', ' ').title()}** · "
                f"{'active now' if attack.get('active') else 'scheduled / inactive'}"
            )
            st.write(ATTACK_DETAILS.get(kind, "Simulation attack profile."))
        else:
            st.write("No cyberattack profile is active in this trial.")
        st.caption(
            f"Physical control: {state.get('scenario', 'healthy')} · "
            f"security mode: {mode.replace('_', ' ')} · "
            f"controller state: {controller.get('operating_mode', 'unknown')}"
        )

    with st.container(border=True):
        st.subheader("Command path")
        st.caption(
            "Values are per-unit setpoints. Controller = intended, attacker = "
            "after simulated injection, applied = command sent to the FMU."
        )
        command_names = {
            "load_torque_pu": "Load torque (pu)",
            "requested_speed_pu": "Speed setpoint (pu)",
            "cooling_flow_pu": "Cooling flow (pu)",
        }
        source_cols = st.columns(3)
        sources = [
            ("Controller command", command.get("controller") or {}),
            ("Attacker command", command.get("attacker") or {}),
            ("Applied command", command.get("applied") or {}),
        ]
        for column, (title, values) in zip(source_cols, sources):
            with column:
                is_modified_attacker = title == "Attacker command" and command.get(
                    "modified"
                )
                if is_modified_attacker:
                    st.error(title, icon=":material/warning:")
                else:
                    st.markdown(f"**{title}**")
                for key, label in command_names.items():
                    value = values.get(key)
                    st.metric(label, "—" if value is None else f"{float(value):.3f}")
        if command.get("reason"):
            if command.get("decision") in {"safe_state", "blocked_safe_state"}:
                st.warning(
                    f"{command.get('decision')}: {command['reason']}",
                    icon=":material/shield:",
                )
            elif command.get("modified"):
                st.error(
                    f"Command modified: {command['reason']}",
                    icon=":material/warning:",
                )

    with st.container(border=True):
        st.subheader("Live sensor and telemetry path")
        plant_values = telemetry.get("plant") or {}
        observed_values = telemetry.get("observed") or {}
        modified_channels = set(telemetry.get("modified_channels") or [])
        sensor_labels = {
            "T_sensor_C": "Winding sensor (°C)",
            "T_frame_C": "Frame temperature (°C)",
            "speed_rpm": "Speed (rpm)",
            "I_rms_A": "Current (A)",
            "P_electrical_W": "Electrical power (W)",
            "P_shaft_W": "Shaft power (W)",
            "torque_load_Nm": "Load torque (Nm)",
        }
        sensor_rows = []
        for key, label in sensor_labels.items():
            plant_value = plant_values.get(key)
            observed_value = observed_values.get(key)
            sensor_rows.append(
                {
                    "Signal": label,
                    "Plant value": (
                        None if plant_value is None else round(float(plant_value), 3)
                    ),
                    "Received by twin": (
                        None
                        if observed_value is None
                        else round(float(observed_value), 3)
                    ),
                    "Integrity": (
                        "MODIFIED" if key in modified_channels else "unchanged"
                    ),
                }
            )
        st.dataframe(
            pd.DataFrame(sensor_rows),
            width="stretch",
            hide_index=True,
        )
        if modified_channels:
            st.error(
                "Telemetry changed in this simulation: "
                + ", ".join(sorted(modified_channels)),
                icon=":material/warning:",
            )

    with st.container(border=True):
        st.subheader("Twin estimate and consequence prediction")
        with st.container(horizontal=True):
            st.metric(
                "Estimated winding",
                f"{float(thermal.get('winding_C', 0.0)):.1f} °C",
                border=True,
            )
            st.metric(
                "Estimated frame",
                f"{float(thermal.get('frame_C', 0.0)):.1f} °C",
                border=True,
            )
            st.metric(
                "Winding forecast +30 s",
                f"{float(prediction.get('winding_30s_C', 0.0)):.1f} °C",
                border=True,
            )
            st.metric(
                "Winding forecast +60 s",
                f"{float(prediction.get('winding_60s_C', 0.0)):.1f} °C",
                border=True,
            )
        st.caption(
            f"Controller: {controller.get('name', 'unknown')} · "
            f"mode: {controller.get('operating_mode', 'unknown')} · "
            f"predicted safety margin: "
            f"{float(controller.get('safety_margin_C', 0.0)):.1f} °C"
        )

    with st.expander("Detection evidence and physical diagnosis"):
        if mode == "no_detection":
            st.info("Cyber detection is disabled for this trial.")
        else:
            st.write(
                f"**Detector reason:** {cyber.get('reason') or 'No active cyber evidence'}"
            )
            st.write(
                f"**Attack classification:** {cyber.get('attack_kind') or 'none'} · "
                f"**Replay:** {'detected' if cyber.get('replay_detected') else 'not detected'}"
            )
            detector_col, residual_col = st.columns(2)
            with detector_col:
                st.subheader("Detector signals")
                st.bar_chart(
                    pd.DataFrame(
                        {
                            "score": {
                                "network": scores.get("network", 0.0),
                                "twin": scores.get("twin", 0.0),
                                "physics": scores.get("physics", 0.0),
                                "combined": scores.get("combined", 0.0),
                                "CUSUM": cyber.get("cusum", 0.0),
                            }
                        }
                    )
                )
            with residual_col:
                st.subheader("Residual evidence")
                st.dataframe(
                    pd.DataFrame(
                        [
                            {
                                "Signal": "Speed vs command (pu)",
                                "Residual": residuals.get("speed_pu", 0.0),
                            },
                            {
                                "Signal": "Sensor vs observer (°C)",
                                "Residual": residuals.get("temperature_C", 0.0),
                            },
                            {
                                "Signal": "Power balance (pu)",
                                "Residual": residuals.get("power_balance_pu", 0.0),
                            },
                        ]
                    ),
                    width="stretch",
                    hide_index=True,
                )
        st.write(
            f"**Physical diagnosis:** {faults.get('primary_fault', 'none')} · "
            f"**Boundary status:** {security.get('status', 'unknown')} · "
            f"**Safe state:** {'engaged' if security.get('fail_safe') else 'not engaged'}"
        )

    history = _record_live_history(state)
    if len(history) > 1:
        with st.container(border=True):
            st.subheader("Detection history")
            st.line_chart(history.set_index("time_s")[["risk", "combined", "cusum"]])
    with st.expander("Audit trail and incident export"):
        _render_audit(security.get("recent_events") or [])
        st.download_button(
            "Export incident snapshot",
            data=json.dumps(state, indent=2).encode("utf-8"),
            file_name=f"cyber_incident_{state.get('tick', 'latest')}.json",
            mime="application/json",
        )


def _fetch_live_state(server_url: str, token: str) -> str | None:
    socket_url = (
        server_url.replace("https://", "wss://").replace("http://", "ws://")
        + "/ws"
    )
    if token:
        socket_url += f"?token={quote(token, safe='')}"
    try:
        with connect(socket_url, open_timeout=3, close_timeout=1) as websocket:
            frame = json.loads(websocket.recv(timeout=3))
    except Exception as error:
        return f"Could not read the live security state: {error}"
    if not isinstance(frame, dict):
        return "The server returned a non-object state payload."
    st.session_state.cyber_live_state = frame
    return None


def _render_attacker_station() -> None:
    st.header("Attacker station")
    st.caption(
        "Connect only to a motor simulation you own or have explicit permission "
        "to demonstrate against. This sends a predefined, bounded attack profile "
        "to the project simulator; it is not a general-purpose network tool."
    )
    server_url = st.text_input(
        "Motor simulation URL",
        "http://127.0.0.1:8000",
        key="attacker_server_url",
        help="For another laptop, enter the motor laptop's trusted-LAN IP and port.",
    ).rstrip("/")
    demo_token = st.text_input(
        "Demo session token",
        type="password",
        key="attacker_demo_token",
        help="Must match CYBER_RANGE_DEMO_TOKEN on the motor laptop.",
    )
    try:
        response = requests.get(f"{server_url}/health", timeout=3)
        response.raise_for_status()
        health = response.json()
    except requests.RequestException as error:
        health = None
        st.error(f"Could not connect to the motor simulator: {_request_error(error)}")

    if health is not None:
        st.write(
            f"**Motor:** {'running' if health.get('running') else 'idle'} · "
            f"**Trial:** {health.get('trial_id') or 'none'} · "
            f"**Mode:** {(health.get('security_mode') or 'unknown').replace('_', ' ')}"
        )
        if not health.get("remote_demo_enabled") or not health.get("running"):
            st.session_state.pop("cyber_live_state", None)
        if not health.get("remote_demo_enabled"):
            st.warning(
                "The motor operator has not enabled remote demo attacks for this trial."
            )
        elif not health.get("running"):
            st.info("Wait for the motor operator to start a simulation trial.")

    with st.form("remote_demo_attack"):
        kind = st.selectbox("Attack profile", list(ATTACK_DETAILS))
        st.caption(ATTACK_DETAILS[kind])
        duration_s = st.number_input(
            "Injection duration (seconds)",
            min_value=1.0,
            max_value=60.0,
            value=15.0,
            step=1.0,
        )
        launch = st.form_submit_button(
            "Inject into simulation",
            type="primary",
            disabled=(
                not demo_token
                or health is None
                or not health.get("running")
                or not health.get("remote_demo_enabled")
            ),
        )
    if launch:
        try:
            response = requests.post(
                f"{server_url}/demo/attack",
                json={"kind": kind, "duration_s": duration_s},
                headers=_headers(demo_token),
                timeout=5,
            )
            response.raise_for_status()
            receipt = response.json()
            st.success(
                f"Accepted {receipt['attack_kind'].replace('_', ' ')} for "
                f"{receipt['duration_s']:.0f} seconds at tick {receipt['start_tick']}."
            )
        except requests.RequestException as error:
            st.error(f"Attack profile was not accepted: {_request_error(error)}")

    refresh, auto = st.columns(2)
    refresh_clicked = refresh.button("Refresh motor data", key="attacker_refresh")
    auto_refresh = auto.toggle("Auto-refresh motor data", key="attacker_auto_refresh")

    def update_remote_state() -> None:
        error = _fetch_live_state(server_url, demo_token)
        if error:
            st.error(error)
            return
        state = st.session_state.get("cyber_live_state")
        if state:
            _render_live_state(state)

    if refresh_clicked:
        update_remote_state()
    elif auto_refresh:

        @st.fragment(run_every=1.0)
        def remote_monitor() -> None:
            update_remote_state()

        remote_monitor()
    elif st.session_state.get("cyber_live_state"):
        _render_live_state(st.session_state.cyber_live_state)


def _render_live_workspace() -> None:
    role = st.segmented_control(
        "Choose laptop role",
        ["Motor simulator", "Attacker station"],
        default="Motor simulator",
        key="live_demo_role",
    )
    if role == "Attacker station":
        _render_attacker_station()
        return

    st.header("Motor simulator")
    st.caption(
        "This laptop owns the FMU simulation. Enable remote demo attacks only "
        "when you intend to run an authorized two-laptop demonstration."
    )
    server_url = st.text_input(
        "Simulation server URL",
        "http://127.0.0.1:8000",
        key="live_server_url",
    ).rstrip("/")
    token = st.text_input(
        "API bearer token",
        type="password",
        help="Required when CYBER_RANGE_API_TOKEN is configured on the server.",
    )
    headers = _headers(token)

    try:
        response = requests.get(f"{server_url}/health", timeout=3)
        response.raise_for_status()
        health = response.json()
    except requests.RequestException as error:
        health = None
        st.error(f"Simulation server is unavailable: {_request_error(error)}")

    if health is not None:
        status = health.get("status") or (
            "running" if health.get("running") else "idle"
        )
        st.write(
            f"**Server:** online · "
            f"**Trial:** {status} · "
            f"**Trial ID:** {health.get('trial_id') or 'none'} · "
            f"**API authentication:** "
            f"{'required' if health.get('auth_required') else 'optional'} · "
            f"**Demo token:** "
            f"{'configured' if health.get('demo_auth_required') else 'not configured'}"
        )
        if status == "failed":
            st.error(
                "The last trial stopped unexpectedly: "
                f"{health.get('last_error') or 'unknown error'}"
            )
        if health.get("auth_required") and not token:
            st.warning("Enter the bearer token before controlling this server.")

    with st.expander("Start or stop a simulation trial"):
        left, right = st.columns(2)
        with left:
            physical_fault = st.selectbox("Physical condition", PHYSICAL_FAULTS)
            security_mode_label = st.selectbox(
                "Cybersecurity mode",
                list(SECURITY_MODE_LABELS),
                index=2,
            )
            remote_demo_enabled = st.checkbox(
                "Allow one remote demo attack this trial",
                value=False,
                help=(
                    "Requires CYBER_RANGE_DEMO_TOKEN on the motor server. "
                    "The attacker can only select a predefined simulation profile."
                ),
            )
            attack_kind = st.selectbox(
                "Local attack profile (optional)",
                ATTACKS,
                disabled=remote_demo_enabled,
            )
            if remote_demo_enabled:
                st.caption(
                    "Remote mode is enabled. Choose attacks from the attacker "
                    "laptop after this trial starts."
                )
                if health and not health.get("auth_required"):
                    st.warning(
                        "Set CYBER_RANGE_API_TOKEN on the motor server before "
                        "enabling remote demo mode."
                    )
                elif health and not health.get("demo_auth_required"):
                    st.warning(
                        "Set CYBER_RANGE_DEMO_TOKEN on the motor server before "
                        "enabling remote demo mode."
                    )
            controller = st.selectbox(
                "Thermal supervisory controller",
                ["constrained", "adaptive", "baseline"],
            )
        with right:
            duration_s = st.number_input(
                "Duration (seconds)", min_value=1.0, max_value=7200.0, value=180.0
            )
            step_s = st.number_input(
                "Control step (seconds)", min_value=0.05, max_value=5.0, value=0.5
            )
            start_s = st.number_input(
                "Attack/fault onset (seconds)",
                min_value=0.0,
                max_value=7199.0,
                value=30.0,
            )
        start_col, stop_col = st.columns(2)
        with start_col:
            start_clicked = st.button("Start simulation", type="primary")
        with stop_col:
            stop_clicked = st.button("Stop active trial")

        if start_clicked:
            body = {
                "scenario": (
                    "healthy" if physical_fault == "none" else physical_fault
                ),
                "controller": controller,
                "fmu": str(DEFAULT_FMU),
                "step_s": step_s,
                "stop_s": duration_s,
                "cyber_attack": None if attack_kind == "none" else attack_kind,
                "cyber_start_s": start_s if attack_kind != "none" else None,
                "security_mode": SECURITY_MODE_LABELS[security_mode_label],
                "remote_demo_enabled": remote_demo_enabled,
            }
            try:
                started = requests.post(
                    f"{server_url}/trials/start",
                    json=body,
                    headers=headers,
                    timeout=5,
                )
                started.raise_for_status()
                st.session_state.cyber_live_state = None
                st.session_state.cyber_history = []
                st.success(
                    f"Started simulation trial {started.json().get('trial_id')}."
                )
            except requests.RequestException as error:
                st.error(f"Could not start trial: {_request_error(error)}")
        if stop_clicked:
            try:
                stopped = requests.post(
                    f"{server_url}/trials/stop",
                    headers=headers,
                    timeout=5,
                )
                stopped.raise_for_status()
                st.success("Stop request completed.")
            except requests.RequestException as error:
                st.error(f"Could not stop trial: {_request_error(error)}")

    refresh_col, auto_col, interval_col = st.columns([1.2, 0.8, 0.8])
    with refresh_col:
        refresh = st.button("Refresh live monitor")
    with auto_col:
        auto_refresh = st.toggle("Auto-refresh")
    with interval_col:
        interval = st.selectbox(
            "Refresh interval (s)",
            [1.0, 2.0, 5.0],
            index=1,
            disabled=not auto_refresh,
        )

    def refresh_and_render() -> None:
        error = _fetch_live_state(server_url, token)
        if error:
            st.error(error)
            return
        current = st.session_state.get("cyber_live_state")
        if current:
            _render_live_state(current)

    if refresh:
        refresh_and_render()
    elif auto_refresh:

        @st.fragment(run_every=float(interval))
        def live_monitor() -> None:
            refresh_and_render()

        live_monitor()
    else:
        state = st.session_state.get("cyber_live_state")
        running_trial = (
            health.get("trial_id") if health and health.get("running") else None
        )
        state_trial = (state or {}).get("trial", {}).get("trial_id")
        if health and health.get("running") and (
            state is None or state_trial != running_trial
        ):
            # Show an already-running trial without requiring a manual refresh.
            refresh_and_render()
        elif state:
            _render_live_state(state)
        elif health is None:
            pass
        elif health.get("status") == "failed":
            st.error(
                "The last trial stopped unexpectedly: "
                f"{health.get('last_error') or 'unknown error'}"
            )
        elif health.get("status") == "completed":
            st.info(
                "The last trial has finished. Start a new trial to monitor it."
            )
        else:
            st.info("Start a trial, or connect to a running simulation to inspect it.")

    if st.session_state.get("cyber_live_state") and st.button(
        "Load protected detection summary"
    ):
        try:
            summary = requests.get(
                f"{server_url}/trials/detection",
                headers=headers,
                timeout=5,
            )
            summary.raise_for_status()
            st.session_state.cyber_detection_summary = summary.json()
        except requests.RequestException as error:
            st.error(f"Could not load detection metrics: {_request_error(error)}")
    if st.session_state.get("cyber_detection_summary"):
        st.json(st.session_state.cyber_detection_summary)


def _render_campaign_launcher() -> None:
    st.header("Matched cybersecurity simulation")
    st.caption(
        "Each selected scenario runs with the same plant/controller settings "
        "under no security, detection-only, and detection plus prevention."
    )
    with st.form("cyber_campaign"):
        scenario = st.selectbox(
            "Scenario set",
            ["core", "all", "normal", "cyberattack", "physical_fault", "combined", "custom"],
        )
        attack = st.selectbox("Custom cyberattack", ATTACKS, disabled=scenario != "custom")
        fault = st.selectbox(
            "Custom physical condition",
            PHYSICAL_FAULTS,
            disabled=scenario != "custom",
        )
        duration = st.number_input(
            "Duration (seconds)", min_value=1.0, value=120.0, step=10.0
        )
        step = st.number_input(
            "Control step (seconds)", min_value=0.05, max_value=5.0, value=0.5
        )
        onset = st.number_input(
            "Injection onset (seconds)", min_value=0.0, value=30.0, step=5.0
        )
        controller = st.selectbox(
            "Thermal supervisory controller",
            ["constrained", "adaptive", "baseline"],
        )
        run_clicked = st.form_submit_button(
            "Run cybersecurity comparison", type="primary"
        )

    if run_clicked:
        if onset >= duration:
            st.error("Injection onset must be earlier than the simulation end.")
            return
        command = [
            sys.executable,
            "-m",
            "experiments.run_cyber_campaign",
            "--fmu",
            str(DEFAULT_FMU),
            "--scenario",
            scenario if scenario != "custom" else "normal",
            "--controller",
            controller,
            "--stop",
            str(duration),
            "--step",
            str(step),
            "--onset",
            str(onset),
            "--output-root",
            str(RESULTS_ROOT),
        ]
        if scenario == "custom":
            command.extend(
                [
                    "--attack-kind",
                    attack,
                    "--physical-fault",
                    fault,
                ]
            )
        with st.spinner("Running the simulation matrix..."):
            try:
                completed = subprocess.run(
                    command,
                    cwd=ROOT,
                    capture_output=True,
                    text=True,
                    check=False,
                )
            except OSError as error:
                st.error(f"Could not start the experiment runner: {error}")
                return
        if completed.stdout:
            st.code(completed.stdout)
        if completed.stderr:
            st.code(completed.stderr)
        if completed.returncode:
            st.error(f"Campaign failed with exit code {completed.returncode}.")
        else:
            st.success("Cybersecurity campaign completed.")


def _campaign_directories() -> list[Path]:
    if not RESULTS_ROOT.is_dir():
        return []
    return sorted(
        (path for path in RESULTS_ROOT.iterdir() if path.is_dir()),
        key=lambda path: path.name,
        reverse=True,
    )


def _render_campaign_results() -> None:
    st.header("Cybersecurity evaluation results")
    directories = _campaign_directories()
    if not directories:
        st.info("No cybersecurity campaigns have been run yet.")
        return
    selected = st.selectbox(
        "Campaign",
        directories,
        format_func=lambda path: path.name,
    )
    summary_path = selected / "comparison.csv"
    if not summary_path.is_file():
        st.error(f"Campaign summary is missing: {summary_path.name}")
        return
    try:
        comparison = pd.read_csv(summary_path)
    except (OSError, pd.errors.ParserError) as error:
        st.error(f"Could not read campaign summary: {error}")
        return
    visible_columns = [name for name in METRIC_COLUMNS if name in comparison]
    st.dataframe(comparison[visible_columns], width="stretch", hide_index=True)
    if {"scenario", "security_mode", "f1"}.issubset(comparison.columns):
        st.subheader("Mode comparison")
        plot = comparison.pivot_table(
            index="scenario",
            columns="security_mode",
            values="f1",
            aggfunc="first",
        )
        st.bar_chart(plot)

    audits = sorted(selected.glob("*_audit.json"))
    if audits:
        audit_path = st.selectbox("Audit trace", audits, format_func=lambda path: path.name)
        try:
            events = json.loads(audit_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            st.error(f"Could not read audit trace: {error}")
        else:
            _render_audit(events)

    data = summary_path.read_bytes()
    st.download_button(
        "Download comparison CSV",
        data=data,
        file_name=summary_path.name,
        mime="text/csv",
    )


def main() -> None:
    st.title("Cyber-Resilient Industrial Motor Control")
    st.caption("Physics-informed digital-twin cybersecurity research — simulation only")
    live_tab, experiments_tab, results_tab = st.tabs(
        ["Live security monitor", "Cybersecurity experiments", "Evaluation results"]
    )
    with live_tab:
        _render_live_workspace()
    with experiments_tab:
        _render_campaign_launcher()
    with results_tab:
        _render_campaign_results()


if __name__ == "__main__":
    main()
