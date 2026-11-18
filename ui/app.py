"""Interactive frontend for the Industry 5.0 Motor Digital Twin.

This module is intentionally a frontend only. It invokes the existing command
line experiment and comparison modules and visualizes their generated files;
it contains no controller, FMU, or analysis implementation logic.
"""
from __future__ import annotations

import subprocess
import sys
import json
import time
from pathlib import Path
from urllib.parse import quote

import numpy as np
import pandas as pd
import requests
import streamlit as st
from websockets.sync.client import connect

PROJECT_ROOT = Path(__file__).resolve().parents[1]
RESULTS_ROOT = PROJECT_ROOT / "results"
DEFAULT_FMU = PROJECT_ROOT / "models" / "InductionMotorDigitalTwin18kW.fmu"
SCENARIOS = [
    "healthy", "sensor_bias", "sensor_drift", "sensor_freeze", "cooling",
    "cooling_failure", "rth_degradation", "overload", "sudden_overload",
    "bearing_wear_proxy", "mechanical_friction", "voltage_imbalance",
    "supply_degradation", "frequency_deviation", "combined_supported",
]
CONTROLLERS = ["baseline", "adaptive", "constrained"]
CYBER_ATTACKS = [
    "unauthorized_command",
    "command_tampering",
    "sensor_spoofing",
    "false_data_injection",
    "gradual_manipulation",
    "replay",
]
CYBER_ATTACK_NOTES = {
    "unauthorized_command": "Command arrived from an untrusted source or with an out-of-range setpoint",
    "command_tampering": "Load or speed request changed after the command was signed",
    "sensor_spoofing": "Reported temperature diverged from the twin's thermal estimate",
    "false_data_injection": "Telemetry was displaced without a matching process response",
    "gradual_manipulation": "Small residuals accumulated past the drift threshold",
    "replay": "A byte-identical telemetry frame was seen again",
    "power_balance_manipulation": "Reported power balance disagrees with the loss model",
    "telemetry_or_command_manipulation": "Speed or telemetry diverged while the thermal twin stayed healthy",
    "thermal_or_sensor_degradation": "Thermal residual is consistent with physical degradation",
}
SECURITY_RULE_LABELS = {
    "replay": "Replayed or duplicate command",
    "staleness": "Stale command timestamp",
    "untrusted_source": "Untrusted command source",
    "signature": "Invalid command signature",
    "metadata": "Invalid command metadata",
    "plausibility": "Implausible telemetry",
    "bounds": "Setpoint outside allowed range",
    "non_finite": "Non-finite value",
    "policy": "Policy violation",
    "fail_safe": "Fail-safe stop",
}
CYBER_ALERT_THRESHOLD = 0.70

st.set_page_config(page_title="Induction Twin", page_icon="⚙️", layout="wide")


def inject_style() -> None:
    st.markdown("""<style>
    .stApp {background:radial-gradient(circle at 20% 0%,#18365e 0,#08111f 42%,#050a12 100%);color:#f8fafc}
    [data-testid="stAppViewContainer"] {color:#f8fafc}
    [data-testid="stSidebar"] {background:#101b2a;color:#f8fafc}
    .stApp [data-testid="stMarkdownContainer"],
    .stApp [data-testid="stMarkdownContainer"] p,
    .stApp [data-testid="stMarkdownContainer"] li,
    .stApp [data-testid="stMarkdownContainer"] strong,
    .stApp [data-testid="stMarkdownContainer"] em,
    .stApp [data-testid="stWidgetLabel"],
    .stApp [data-testid="stWidgetLabel"] p,
    .stApp [data-testid="stCaptionContainer"],
    .stApp [data-testid="stHeader"],
    .stApp label {color:#edf4fc!important}
    [data-testid="stSidebar"] [data-testid="stMarkdownContainer"],
    [data-testid="stSidebar"] [data-testid="stWidgetLabel"],
    [data-testid="stSidebar"] [data-testid="stCaptionContainer"],
    [data-testid="stSidebar"] label {color:#edf4fc!important}
    .hero{padding:1.6rem 2rem;border:1px solid #426282;border-radius:8px;background:linear-gradient(110deg,rgba(26,65,104,.96),rgba(15,28,49,.96));box-shadow:0 14px 44px rgba(0,0,0,.30);margin-bottom:1.2rem}
    .hero h1{margin:0;font-size:2.25rem;color:#ffffff}.hero p{margin:.45rem 0 0;color:#e2edf7;font-size:1.05rem}
    [data-testid="stMetric"]{background:#101e30;padding:.75rem;border:1px solid #46617d;border-radius:8px}
    [data-testid="stMetricLabel"], [data-testid="stMetricLabel"] p {color:#d8e5f2!important}
    [data-testid="stMetricValue"] {color:#ffffff!important}
    [data-testid="stCaptionContainer"] {color:#d6e2ef!important}
    [data-testid="stMarkdownContainer"] a {color:#7dd3fc!important}
    input, textarea, [data-baseweb="select"] > div {background-color:#142338!important;color:#f8fafc!important}
    input::placeholder, textarea::placeholder {color:#bdcbd9!important;opacity:1}
    [role="option"], [role="listbox"] {background:#142338!important;color:#f8fafc!important}
    [role="tab"] {color:#dce8f4!important}
    [role="tab"][aria-selected="true"] {color:#ffffff!important;border-bottom-color:#67d3ff!important}
    button[kind="secondary"] {background:#1a2a3e!important;color:#f8fafc!important;border:1px solid #58718b!important}
    button[kind="primary"] {background:#14658b!important;color:#ffffff!important;border:1px solid #62c7ef!important}
    [data-testid="stAlert"] {color:#f8fafc!important}
    [data-testid="stCode"] pre {color:#edf4fc!important}
    .legend{display:flex;gap:1rem;flex-wrap:wrap;color:#e0eaf5;font-size:.88rem}.dot{display:inline-block;width:.7rem;height:.7rem;border-radius:50%;margin-right:.3rem}
    .cyber-card{padding:1rem 1.1rem;border:1px solid #426282;border-left-width:5px;border-radius:8px;background:#0d1a2b;min-height:100%}
    .cyber-kicker{font-size:.72rem;letter-spacing:.14em;text-transform:uppercase;color:#9fb5c9}
    .cyber-verdict{font-size:1.5rem;font-weight:700;line-height:1.2;margin:.35rem 0 .15rem}
    .cyber-sub{font-size:.90rem;color:#dbe8f4;line-height:1.45}
    .cyber-reason{font-size:.84rem;color:#c2d4e5;margin-top:.6rem;line-height:1.45}
    .cyber-row{display:flex;justify-content:space-between;gap:.75rem;font-size:.85rem;color:#dbe8f4;margin-top:.55rem}
    .cyber-bar{height:.5rem;border-radius:999px;background:#1b2b3e;overflow:hidden;margin-top:.2rem}
    .cyber-bar > span{display:block;height:100%;border-radius:999px}
    .cyber-panel{padding:.85rem 1rem;border:1px solid #31485f;border-radius:8px;background:#0d1a2b}
    .cyber-note{font-size:.76rem;color:#9fb5c9;margin-top:.75rem}
    .cyber-chip{display:inline-block;padding:.14rem .55rem;border-radius:999px;border:1px solid;font-size:.73rem;margin:.45rem .35rem 0 0;white-space:nowrap}
    .cyber-stat{display:flex;justify-content:space-between;border-top:1px solid #26394d;padding:.4rem 0;font-size:.86rem;color:#dbe8f4}
    .cyber-stat:first-of-type{border-top:0}
    </style>""", unsafe_allow_html=True)


def temperature_color(value: float) -> str:
    if not np.isfinite(value): return "#65758a"
    if value >= 120: return "#a40016"
    if value >= 100: return "#f22f3d"
    if value >= 80: return "#ff9f1c"
    if value >= 60: return "#f8d34f"
    return "#20d7c7"


def imbalance_color(value: float) -> str:
    if not np.isfinite(value): return "#65758a"
    if value >= 5: return "#f22f3d"
    if value >= 2: return "#ff9f1c"
    return "#7ddf64"


def motor_svg(row: pd.Series) -> str:
    winding = float(row.get("T_winding_C", np.nan)); frame = float(row.get("T_frame_C", np.nan))
    power = float(row.get("P_electrical_W", np.nan)); imbalance = float(row.get("voltage_unbalance_percent", np.nan)); speed = float(row.get("speed_rpm", np.nan))
    power_width = int(np.clip(6 + (0 if not np.isfinite(power) else power / 1200), 6, 22))
    rotation = 0 if not np.isfinite(speed) else int(speed % 360)
    return f'''<svg viewBox="0 0 740 370" width="100%" role="img" aria-label="Live motor state">
    <defs><linearGradient id="housing" x1="0" x2="1"><stop stop-color="#365b7a"/><stop offset=".5" stop-color="#18334f"/><stop offset="1" stop-color="#244763"/></linearGradient><filter id="glow"><feGaussianBlur stdDeviation="5" result="b"/><feMerge><feMergeNode in="b"/><feMergeNode in="SourceGraphic"/></feMerge></filter></defs>
    <rect x="68" y="80" width="510" height="210" rx="45" fill="url(#housing)" stroke="#84b7d8" stroke-width="4"/><rect x="560" y="122" width="105" height="126" rx="20" fill="#294b67" stroke="#84b7d8" stroke-width="3"/><path d="M665 185 H720" stroke="#c5d7e8" stroke-width="16" stroke-linecap="round"/>
    <circle cx="323" cy="185" r="95" fill="#0b1827" stroke="{temperature_color(frame)}" stroke-width="10" filter="url(#glow)"/><circle cx="323" cy="185" r="69" fill="#172d40" stroke="{temperature_color(winding)}" stroke-width="24" filter="url(#glow)"/><circle cx="323" cy="185" r="42" fill="#8ca7ba" stroke="#dcecf6" stroke-width="4"/>
    <g transform="rotate({rotation} 323 185)" stroke="#eaf6ff" stroke-width="7" stroke-linecap="round"><path d="M323 145 V225"/><path d="M283 185 H363"/><path d="M295 157 L351 213"/><path d="M351 157 L295 213"/></g>
    <path d="M42 142 H92" stroke="#44b9ff" stroke-width="{power_width}" stroke-linecap="round" filter="url(#glow)"/><path d="M58 112 l-22 30 h19 l-16 30" fill="none" stroke="#8de9ff" stroke-width="5"/><g fill="{imbalance_color(imbalance)}" filter="url(#glow)"><circle cx="620" cy="100" r="8"/><circle cx="645" cy="84" r="5"/><circle cx="673" cy="102" r="6"/></g>
    <text x="110" y="325" fill="#b8d2e8" font-family="sans-serif" font-size="18">Electrical input</text><text x="263" y="350" fill="#b8d2e8" font-family="sans-serif" font-size="18">Winding &amp; rotor</text><text x="555" y="280" fill="#b8d2e8" font-family="sans-serif" font-size="18">Mechanical output</text></svg>'''


def result_files() -> list[Path]:
    return sorted(RESULTS_ROOT.rglob("*.csv"), key=lambda file: file.stat().st_mtime, reverse=True) if RESULTS_ROOT.exists() else []


def run_command(command: list[str], title: str) -> bool:
    st.code(" ".join(f'"{part}"' if " " in part else part for part in command), language="powershell")
    log, lines = st.empty(), []
    try:
        with st.spinner(f"{title}…"):
            process = subprocess.Popen(command, cwd=PROJECT_ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
            assert process.stdout is not None
            for line in process.stdout:
                lines.append(line.rstrip()); log.code("\n".join(lines[-120:]), language="text")
            exit_code = process.wait()
    except OSError as error:
        st.error(f"Could not start the existing project command: {error}"); return False
    if exit_code == 0:
        st.success(f"{title} completed."); return True
    st.error(f"{title} failed (exit code {exit_code})."); return False


def response_detail(response: requests.Response) -> str:
    try:
        payload = response.json()
    except ValueError:
        return response.text or f"HTTP {response.status_code}"
    detail = payload.get("detail") if isinstance(payload, dict) else None
    return str(detail or response.text or f"HTTP {response.status_code}")


def download_buttons(dataframe: pd.DataFrame, stem: str) -> None:
    first, second = st.columns(2)
    first.download_button("Download CSV", dataframe.to_csv(index=False).encode("utf-8"), f"{stem}.csv", "text/csv", width="stretch")
    second.download_button("Download JSON", dataframe.to_json(orient="records", indent=2).encode("utf-8"), f"{stem}.json", "application/json", width="stretch")


def clamp01(value: float) -> float:
    try:
        return min(1.0, max(0.0, float(value)))
    except (TypeError, ValueError):
        return 0.0


def score_color(value: float) -> str:
    if value >= CYBER_ALERT_THRESHOLD:
        return "#ff5d6c"
    if value >= 0.45:
        return "#ffb02e"
    return "#20d7c7"


def score_bar(label: str, value: float) -> str:
    value = clamp01(value)
    return (
        f"<div class='cyber-row'><span>{label}</span>"
        f"<span>{value:.2f}</span></div>"
        f"<div class='cyber-bar'><span style='width:{value * 100:.1f}%;"
        f"background:{score_color(value)}'></span></div>"
    )


def verdict_style(alert: bool, diagnosis: str) -> tuple[str, str, str]:
    """Return (label, accent colour, plain-language description)."""
    if alert and diagnosis == "cyber":
        return (
            "ATTACK SIGNAL",
            "#ff5d6c",
            "Independent network, replay, or physics evidence overrides the thermal explanation.",
        )
    if alert and diagnosis == "physical":
        return (
            "PHYSICAL FAULT",
            "#ffb02e",
            "Residual matches thermal or mechanical degradation; no independent cyber evidence.",
        )
    if diagnosis == "suspect":
        return (
            "UNDER OBSERVATION",
            "#ffd65c",
            "Residuals are below the alert threshold but drifting from the twin prediction.",
        )
    return (
        "NOMINAL",
        "#20d7c7",
        "Command, telemetry, and the physics-informed twin agree.",
    )


def record_cyber_history(state: dict) -> pd.DataFrame:
    """Keep a per-trial, per-browser-session history of detector snapshots."""
    trial = state.get("trial") or {}
    key = str(trial.get("trial_id") or state.get("scenario") or "trial")
    history = st.session_state.setdefault("cyber_history", {})
    rows = history.setdefault(key, [])
    tick = int(state.get("tick", 0))
    cyber = state.get("cyber") or {}
    if not rows or rows[-1]["tick"] != tick:
        rows.append(
            {
                "tick": tick,
                "simulation_time_s": float(state.get("simulation_time_s", 0.0)),
                "risk": clamp01(cyber.get("risk", 0.0)),
                "combined": clamp01((cyber.get("scores") or {}).get("combined", 0.0)),
                "twin": clamp01((cyber.get("scores") or {}).get("twin", 0.0)),
                "network": clamp01((cyber.get("scores") or {}).get("network", 0.0)),
                "physics": clamp01((cyber.get("scores") or {}).get("physics", 0.0)),
                "cusum": clamp01(cyber.get("cusum", 0.0)),
                "alert": 1 if cyber.get("alert") else 0,
            }
        )
        del rows[:-2000]
    return pd.DataFrame(rows)


def render_cyber_area(state: dict) -> None:
    """Render the cyber-physical detection and security-boundary area."""
    cyber = state.get("cyber") or {}
    security = state.get("security") or {}
    scores = cyber.get("scores") or {}
    residuals = cyber.get("residuals") or {}
    diagnosis = str(cyber.get("diagnosis", "none"))
    alert = bool(cyber.get("alert"))
    risk = clamp01(cyber.get("risk", 0.0))
    cusum = clamp01(cyber.get("cusum", 0.0))
    attack_kind = str(cyber.get("attack_kind") or "")
    label, accent, description = verdict_style(alert, diagnosis)

    st.markdown("### Cyber-physical security")
    if alert and diagnosis == "physical":
        st.error(
            "Physical degradation detected, not classified as a cyberattack. "
            f"Risk {risk:.2f} · {cyber.get('reason', 'no detail')}"
        )
    elif alert:
        st.error(
            f"Cyber-physical attack detected · {attack_kind or 'unclassified'} "
            f"· risk {risk:.2f} · {cyber.get('reason', 'no detail')}"
        )
    elif diagnosis == "suspect":
        st.warning(f"Residual drift under observation · risk {risk:.2f}")

    note = CYBER_ATTACK_NOTES.get(attack_kind, "")
    chips = []
    if cyber.get("replay_detected"):
        chips.append(("<span class='cyber-chip' style='color:#ffb3ba;border-color:#ff5d6c'>replay fingerprint</span>"))
    if cusum >= 1.0:
        chips.append(("<span class='cyber-chip' style='color:#ffb3ba;border-color:#ff5d6c'>CUSUM crossed</span>"))
    if alert:
        chips.append(("<span class='cyber-chip' style='color:#ffd9a0;border-color:#ffb02e'>persistence confirmed</span>"))
    verdict_card = (
        f"<div class='cyber-card' style='border-left-color:{accent}'>"
        f"<div class='cyber-kicker'>Detection verdict</div>"
        f"<div class='cyber-verdict' style='color:{accent}'>{label}</div>"
        f"<div class='cyber-sub'>{description}</div>"
        f"<div class='cyber-row'><span>Risk score</span><span>{risk:.2f}</span></div>"
        f"<div class='cyber-bar'><span style='width:{risk * 100:.1f}%;"
        f"background:{accent}'></span></div>"
        f"<div class='cyber-sub' style='margin-top:.7rem'>"
        f"Diagnosis <strong>{diagnosis}</strong>"
        + (f" · {attack_kind.replace('_', ' ')}" if attack_kind else "")
        + "</div>"
        + (f"<div class='cyber-reason'>{note}</div>" if note else "")
        + "".join(chips)
        + "</div>"
    )

    status = str(security.get("status", "ok"))
    if status == "fail_safe":
        status_text, status_color = "FAIL-SAFE ENGAGED", "#ff5d6c"
    elif status == "blocked":
        status_text, status_color = "ENFORCING", "#ffb02e"
    else:
        status_text, status_color = "ALL CHECKS PASSED", "#20d7c7"
    last_event = security.get("last_event") or {}
    last_rule = SECURITY_RULE_LABELS.get(
        str(last_event.get("rule", "")), str(last_event.get("rule", "")) or "none"
    )
    fail_safe = security.get("fail_safe") or {}
    boundary_card = (
        f"<div class='cyber-card' style='border-left-color:{status_color}'>"
        f"<div class='cyber-kicker'>Command &amp; telemetry boundary</div>"
        f"<div class='cyber-verdict' style='color:{status_color};font-size:1.15rem'>{status_text}</div>"
        f"<div class='cyber-stat'><span>Events checked</span><span>{int(security.get('total', 0))}</span></div>"
        f"<div class='cyber-stat'><span>Rejected</span><span style='color:{'#ff5d6c' if security.get('denied', 0) else '#dbe8f4'}'>"
        f"{int(security.get('denied', 0))}</span></div>"
        f"<div class='cyber-stat'><span>Last rule</span><span>{last_rule}</span></div>"
        + (
            f"<div class='cyber-reason' style='color:#ffb3ba'>Stopped: {fail_safe.get('reason', 'unspecified')}</div>"
            if fail_safe
            else ""
        )
        + "</div>"
    )

    left, right = st.columns([1.15, 1])
    with left:
        st.markdown(verdict_card, unsafe_allow_html=True)
    with right:
        st.markdown(boundary_card, unsafe_allow_html=True)

    signal_col, residual_col = st.columns([1.2, 1])
    with signal_col:
        st.markdown("#### Detector signals")
        bars = "".join(
            score_bar(name, value)
            for name, value in [
                ("Network", scores.get("network", 0.0)),
                ("Twin model", scores.get("twin", 0.0)),
                ("Physics balance", scores.get("physics", 0.0)),
                ("Combined", scores.get("combined", 0.0)),
                ("CUSUM drift", cusum),
            ]
        )
        st.markdown(
            f"<div class='cyber-panel'>{bars}"
            f"<div class='cyber-note'>Alert threshold {CYBER_ALERT_THRESHOLD:.2f} · "
            "alerts require two consecutive cycles after warmup</div></div>",
            unsafe_allow_html=True,
        )
    with residual_col:
        st.markdown("#### Residuals")
        st.metric(
            "Speed vs command",
            f"{float(residuals.get('speed_pu', 0.0)):.3f} pu",
            border=True,
        )
        st.metric(
            "Sensor vs observer",
            f"{float(residuals.get('temperature_C', 0.0)):.1f} °C",
            border=True,
        )
        st.metric(
            "Power balance",
            f"{float(residuals.get('power_balance_pu', 0.0)):.3f} pu",
            border=True,
        )

    history = record_cyber_history(state)
    if len(history) > 1:
        st.markdown("#### Detection history")
        chart = history.set_index("simulation_time_s")[
            ["risk", "combined", "cusum"]
        ].rename(
            columns={
                "risk": "Risk",
                "combined": "Combined score",
                "cusum": "CUSUM",
            }
        )
        st.line_chart(chart, height=230)
        st.caption(
            f"{len(history)} snapshots recorded in this browser session · "
            f"threshold {CYBER_ALERT_THRESHOLD:.2f}"
        )
    else:
        st.caption(
            "Refresh the shared state to build a detection history for this trial."
        )

    events = security.get("recent_events") or []
    with st.expander(f"Security audit · {len(events)} recent event(s)"):
        if events:
            event_table = pd.DataFrame(
                [
                    {
                        "time (s)": event.get("simulation_time_s"),
                        "category": event.get("category", ""),
                        "decision": event.get("decision", ""),
                        "rule": SECURITY_RULE_LABELS.get(
                            str(event.get("rule", "")),
                            str(event.get("rule", "")),
                        ),
                        "detail": event.get("detail", ""),
                    }
                    for event in reversed(events)
                ]
            )
            st.dataframe(event_table, width="stretch", hide_index=True)
        else:
            st.caption("No boundary events retained for this trial.")
    with st.expander("Raw twin state"):
        st.json(state)

    trial = state.get("trial") or {}
    incident = {
        "schema_version": state.get("schema_version"),
        "trial_id": trial.get("trial_id"),
        "scenario": state.get("scenario"),
        "tick": state.get("tick"),
        "simulation_time_s": state.get("simulation_time_s"),
        "cyber": cyber,
        "security": security,
        "history": history.to_dict(orient="records"),
    }
    st.download_button(
        "Export incident snapshot",
        data=json.dumps(incident, indent=2).encode("utf-8"),
        file_name=f"incident_{trial.get('trial_id') or 'trial'}.json",
        mime="application/json",
        icon=":material/download:",
    )


def fetch_live_state(server_url: str, api_token: str) -> str | None:
    """Read one shared twin frame; return an error message instead of raising."""
    websocket_url = (
        server_url.replace("https://", "wss://").replace("http://", "ws://")
        + "/ws"
    )
    if api_token:
        websocket_url = f"{websocket_url}?token={quote(api_token, safe='')}"
    try:
        with connect(websocket_url, open_timeout=3, close_timeout=1) as websocket:
            state = json.loads(websocket.recv(timeout=3))
    except Exception as error:
        return str(error)
    if not isinstance(state, dict):
        return "server returned an unexpected payload"
    st.session_state.live_state = state
    return None


def render_live_state(
    state: dict,
    *,
    server_url: str,
    auth_headers: dict[str, str],
) -> None:
    """Render one shared-state frame, including the cyber area and response."""
    trial = st.session_state.get("live_trial") or {}
    st.caption(
        f"Schema {state.get('schema_version', 'unknown')} · "
        f"tick {state.get('tick', 0)} · "
        f"simulation {float(state.get('simulation_time_s', 0.0)):.1f} s"
    )
    first, second, third = st.columns(3)
    severity = state.get("severity") or {}
    first.metric(
        "Severity",
        f"{float(severity.get('overall', 0.0)):.2f} · {severity.get('band', 'unknown')}",
    )
    second.metric(
        "Controller mode",
        (state.get("controller") or {}).get("operating_mode", "unknown"),
    )
    third.metric(
        "Trial action",
        (state.get("trial") or {}).get("action_label", "unknown"),
    )
    first, second, third = st.columns(3)
    thermal = state.get("estimated_thermal") or {}
    prediction = state.get("prediction") or {}
    first.metric(
        "Winding estimate",
        f"{float(thermal.get('winding_C', 0.0)):.1f} °C",
    )
    second.metric(
        "Forecast +30 s",
        f"{float(prediction.get('winding_30s_C', 0.0)):.1f} °C",
    )
    third.metric(
        "Forecast +60 s",
        f"{float(prediction.get('winding_60s_C', 0.0)):.1f} °C",
    )

    render_cyber_area(state)

    action = st.selectbox(
        "Operator response",
        ["continue", "derate", "shutdown"],
        key="live_action",
    )
    submitted = st.button("Submit response", icon=":material/send:")
    if submitted:
        body = {
            "participant_id": st.session_state.get("live_participant"),
            "condition": st.session_state.get("live_condition"),
            "trial_id": trial.get("trial_id"),
            "action": action,
            "client_timestamp": time.time(),
        }
        try:
            response = requests.post(
                f"{server_url}/respond",
                json=body,
                headers=auth_headers,
                timeout=5,
            )
            response.raise_for_status()
            st.session_state.live_response_ack = (
                f"Response recorded: {response.json().get('correct')}"
            )
        except requests.RequestException as error:
            st.session_state.live_response_ack = None
            st.error(f"Could not record the response: {error}")
    ack = st.session_state.get("live_response_ack")
    if ack:
        st.success(ack)


def render_live_view() -> None:
    st.title("Live Twin | Operator Study")
    server_url = st.text_input("Twin server URL", "http://127.0.0.1:8000").rstrip("/")
    api_token = st.text_input(
        "API token (optional for localhost)",
        type="password",
        help="Set CYBER_RANGE_API_TOKEN on the server and paste the same value here.",
    )
    auth_headers = (
        {"Authorization": f"Bearer {api_token}"} if api_token else {}
    )

    server_status = None
    try:
        health_response = requests.get(f"{server_url}/health", timeout=3)
        health_response.raise_for_status()
        server_status = health_response.json()
    except requests.RequestException as error:
        st.error(f"Live server is unavailable: {error}")

    if server_status is not None and server_status.get("auth_required") and not api_token:
        st.warning(
            "This server requires a bearer token for trial control; paste it above."
        )

    server_running = bool(server_status and server_status.get("running"))
    if server_status is not None:
        if server_running:
            st.warning(
                "A live trial is already running "
                f"({server_status.get('scenario')} / {server_status.get('trial_id')}, "
                f"tick {server_status.get('tick')}). Stop it or wait for it to finish "
                "before starting another trial."
            )
            if st.button("Stop active trial", icon=":material/stop:"):
                try:
                    stop_response = requests.post(
                        f"{server_url}/trials/stop",
                        headers=auth_headers,
                        timeout=10,
                    )
                    stop_response.raise_for_status()
                    st.success("The active trial was stopped.")
                    st.rerun()
                except requests.RequestException as error:
                    detail = (
                        response_detail(error.response)
                        if error.response is not None
                        else str(error)
                    )
                    st.error(f"Could not stop the trial: {detail}")
        else:
            st.success("Live server is ready; no trial is running.")

    with st.form("start_trial"):
        participant_id = st.text_input("Participant ID", "participant-001")
        condition = st.selectbox("Condition", ["dashboard", "vr"])
        trial_id = st.text_input("Trial ID", "")
        scenario = st.selectbox("Scenario", [item for item in SCENARIOS if item != "healthy"])
        cyber_attack = st.selectbox(
            "Cyber attack (optional)",
            ["none", *CYBER_ATTACKS],
        )
        controller = "constrained"
        stop_s = st.number_input("Trial duration (s)", min_value=60.0, value=900.0, step=60.0)
        start_clicked = st.form_submit_button(
            "Start live trial",
            disabled=server_running,
            icon=":material/play_arrow:",
        )

    if start_clicked:
        body = {
            "participant_id": participant_id,
            "condition": condition,
            "trial_id": trial_id or None,
            "scenario": scenario,
            "controller": controller,
            "fmu": str(DEFAULT_FMU),
            "step_s": 0.5,
            "stop_s": stop_s,
            "cyber_attack": None if cyber_attack == "none" else cyber_attack,
        }
        try:
            response = requests.post(
                f"{server_url}/trials/start",
                json=body,
                headers=auth_headers,
                timeout=5,
            )
            response.raise_for_status()
            st.session_state.live_trial = response.json()
            st.session_state.live_participant = participant_id
            st.session_state.live_condition = condition
            st.session_state.live_state = None
            st.session_state.live_response_ack = None
            st.success(f"Started trial {st.session_state.live_trial['trial_id']}")
        except requests.RequestException as error:
            detail = (
                response_detail(error.response)
                if error.response is not None
                else str(error)
            )
            if error.response is not None and error.response.status_code == 409:
                st.warning(
                    f"Could not start the trial: {detail}. Stop the active trial "
                    "above or wait for it to finish, then try again."
                )
            else:
                st.error(f"Could not start the trial: {detail}")

    trial = st.session_state.get("live_trial")
    if not trial:
        st.info("Start a live trial after launching the Python twin server.")
        return

    st.caption(
        f"Trial {trial['trial_id']} · {trial['scenario']} · "
        f"planned fault tick {trial['fault_onset_tick']}"
    )

    manual_col, auto_col, interval_col = st.columns([1.25, 0.85, 0.9])
    with manual_col:
        manual_refresh = st.button(
            "Refresh shared twin state",
            width="stretch",
            icon=":material/refresh:",
        )
    with auto_col:
        auto_refresh = st.toggle("Auto-refresh", value=False)
    with interval_col:
        interval_s = st.selectbox(
            "Interval (s)",
            [1.0, 2.0, 5.0],
            index=1,
            disabled=not auto_refresh,
        )

    if manual_refresh:
        error = fetch_live_state(server_url, api_token)
        if error:
            st.error(f"Could not read the shared WebSocket state: {error}")

    if auto_refresh:

        @st.fragment(run_every=float(interval_s))
        def live_monitor() -> None:
            error = fetch_live_state(server_url, api_token)
            if error:
                st.error(f"Could not read the shared WebSocket state: {error}")
                return
            state = st.session_state.get("live_state")
            if not state:
                st.info("Waiting for the first twin state…")
                return
            render_live_state(
                state,
                server_url=server_url,
                auth_headers=auth_headers,
            )

        live_monitor()
    else:
        state = st.session_state.get("live_state")
        if state:
            render_live_state(
                state,
                server_url=server_url,
                auth_headers=auth_headers,
            )
        else:
            st.info("Refresh the shared state to begin monitoring.")


def show_motor(dataframe: pd.DataFrame) -> None:
    if dataframe.empty or "time_s" not in dataframe.columns:
        st.info("Select a time-series result to inspect the motor state.")
        return
    index = st.slider("Simulation sample", 0, len(dataframe) - 1, len(dataframe) - 1)
    row = dataframe.iloc[index]
    left, right = st.columns([1.55, 1])
    with left:
        st.markdown(motor_svg(row), unsafe_allow_html=True)
        st.markdown(
            "<div class='legend'><span><i class='dot' style='background:#20d7c7'></i>normal</span>"
            "<span><i class='dot' style='background:#ff9f1c'></i>warning</span>"
            "<span><i class='dot' style='background:#f22f3d'></i>critical</span></div>",
            unsafe_allow_html=True,
        )
    with right:
        st.markdown("#### Motor state")
        st.caption(f"Simulation time: {float(row['time_s']):.2f} s")
        metrics = [
            ("Winding", "T_winding_C", "°C"),
            ("Frame", "T_frame_C", "°C"),
            ("Electrical power", "P_electrical_W", "W"),
            ("Speed", "speed_rpm", "rpm"),
            ("Voltage imbalance", "voltage_unbalance_percent", "%"),
            ("Load command", "u_load_torque_pu", "pu"),
        ]
        for label, column, unit in metrics:
            value = row.get(column, np.nan)
            st.metric(label, "-" if pd.isna(value) else f"{float(value):,.2f} {unit}")


def main() -> None:
    inject_style()
    mode = st.sidebar.radio("Workspace", ["Batch results", "Live operator study"])
    if mode == "Live operator study":
        render_live_view()
        return

    st.markdown(
        """<div class='hero'><h1>CGVR Induction Twin</h1><p>Run induction-motor experiments and inspect measured or estimated state.</p></div>""",
        unsafe_allow_html=True,
    )
    if "selected_result" not in st.session_state:
        st.session_state.selected_result = None
    with st.sidebar:
        st.header("Experiment launcher")
        scenario = st.selectbox(
            "Scenario",
            SCENARIOS,
            index=SCENARIOS.index("combined_supported"),
        )
        controller = st.selectbox(
            "Controller",
            CONTROLLERS,
            index=CONTROLLERS.index("constrained"),
        )
        stop = st.number_input("Stop time (s)", min_value=1.0, value=1800.0, step=60.0)
        step = st.number_input("Communication step (s)", min_value=0.01, value=0.5, step=0.1, format="%.2f")
        fault = st.number_input("Fault injection time (s)", min_value=0.0, value=600.0, step=30.0)
        basyx = st.toggle("Enable BaSyx AAS synchronization")
        host = st.text_input("AAS environment URL", "http://localhost:8081", disabled=not basyx)
        period = st.number_input("BaSyx synchronization period (s)", min_value=0.1, value=10.0, step=0.5, disabled=not basyx)
        output_name = f"{scenario}_{controller}_{stop:g}s{'_basyx' if basyx else ''}.csv"
        st.caption(f"Output: results/{output_name}")
        if st.button("Run experiment", type="primary", width="stretch"):
            command = [
                sys.executable,
                "-m",
                "experiments.experiment_runner",
                "--fmu",
                str(DEFAULT_FMU),
                "--plant-profile",
                "induction",
                "--scenario",
                scenario,
                "--controller",
                controller,
                "--stop",
                str(stop),
                "--step",
                str(step),
                "--fault-time",
                str(fault),
                "--output",
                str(RESULTS_ROOT / output_name),
            ]
            if basyx:
                command += ["--basyx", "--basyx-host", host, "--basyx-period", str(period)]
            if run_command(command, "Experiment"):
                st.session_state.selected_result = str(RESULTS_ROOT / output_name)
                st.rerun()
        st.divider()
        st.header("Comparison")
        input_dir = st.text_input("Results directory", str(RESULTS_ROOT))
        compare_name = st.text_input("Comparison filename", "ui_comparison.csv")
        if st.button("Compare evaluations", width="stretch"):
            output = Path(input_dir) / compare_name
            if run_command(
                [sys.executable, "-m", "analysis.compare_evaluation", "--input-dir", input_dir, "--output", str(output)],
                "Comparison",
            ):
                st.session_state.selected_result = str(output)
                st.rerun()

    files = result_files()
    mapping = {str(file.relative_to(PROJECT_ROOT)): file for file in files}
    label = st.selectbox("Open a result", list(mapping) or ["No CSV results found"])
    path = mapping.get(label)
    if st.session_state.selected_result and Path(st.session_state.selected_result).exists():
        path = Path(st.session_state.selected_result)
        st.session_state.selected_result = None
    if path is None:
        st.info("No result CSV is available yet. Use the launcher to create one.")
        return
    try:
        dataframe = pd.read_csv(path)
    except (OSError, pd.errors.ParserError, UnicodeDecodeError) as error:
        st.error(f"Could not read {path.name}: {error}")
        return
    st.markdown(f"### {path.name}")
    motor_tab, plot_tab, table_tab, download_tab = st.tabs(
        ["Motor view", "Plots", "Structured results", "Downloads"]
    )
    with motor_tab:
        show_motor(dataframe)
    with plot_tab:
        signals = [
            column
            for column in [
                "T_winding_C", "T_frame_C", "T_sensor_C", "speed_rpm",
                "P_electrical_W", "voltage_unbalance_percent", "u_load_torque_pu",
            ]
            if column in dataframe.columns
        ]
        if "time_s" in dataframe and signals:
            chosen = st.multiselect("Signals", signals, default=signals[:3])
            if chosen:
                st.line_chart(dataframe.set_index("time_s")[chosen], height=420)
        else:
            st.info("This comparison table has no time-series signals to plot.")
    with table_tab:
        if {"scenario", "controller", "run_variant"}.issubset(dataframe.columns):
            columns = [
                column
                for column in [
                    "scenario", "controller", "run_variant", "duration_s",
                    "max_winding_temp_C", "time_above_100C_s", "electrical_energy_kWh",
                    "basyx_end_to_end_loop_mean_latency_ms", "basyx_absolute_overhead_mean_ms",
                ]
                if column in dataframe.columns
            ]
            st.dataframe(dataframe[columns], width="stretch", hide_index=True)
        else:
            st.dataframe(dataframe, width="stretch", hide_index=True, height=420)
    with download_tab:
        st.caption("Download the currently displayed table.")
        download_buttons(dataframe, path.stem)


if __name__ == "__main__":
    main()
