import asyncio
import time
from pathlib import Path

import pytest

from communication.audit import SecurityAuditLog
from communication.security import CommandSecurityPolicy
from communication.simulated import SimulatedCommunication
from plant.interface import ControlCommand, PlantInterface, PlantState
from server.live_server import (
    DemoAttackRequest,
    LiveSession,
    StartTrialRequest,
)


class RecordingPlant(PlantInterface):
    def __init__(self) -> None:
        self.current_time_s = 3.0
        self.commands: list[ControlCommand] = []

    def start(self):
        return self.read_state()

    def stop(self):
        pass

    def reset(self):
        pass

    def read_state(self):
        return PlantState(
            self.current_time_s, 1460.0, 50.0, 10.0, 400.0, 6000.0, 35.0
        )

    def send_command(self, command):
        self.commands.append(command)

    def step(self, step_s):
        self.current_time_s += step_s
        return self.read_state()


class DemonstrationPlant(RecordingPlant):
    def __init__(self, *_args, **_kwargs) -> None:
        super().__init__()
        self.current_time_s = 0.0


def test_stopping_active_live_trial_cancels_task():
    async def exercise_stop():
        live_session = LiveSession()
        started = asyncio.Event()

        async def wait_for_stop():
            started.set()
            await asyncio.Event().wait()

        live_session.trial_id = "trial-test"
        live_session.task = asyncio.create_task(wait_for_stop())
        await started.wait()

        result = await live_session.stop()

        assert result["stopped"]
        assert not result["running"]
        assert result["trial_id"] == "trial-test"
        assert live_session.task is None

    asyncio.run(exercise_stop())


def test_stopping_when_idle_is_idempotent():
    async def exercise_stop():
        result = await LiveSession().stop()

        assert not result["stopped"]
        assert not result["running"]

    asyncio.run(exercise_stop())


def test_fail_safe_sends_bounded_stop_and_records_reason():
    live_session = LiveSession()
    plant = RecordingPlant()
    live_session.plant = plant
    live_session.communication = SimulatedCommunication(plant)
    live_session.trial_id = "trial-security"
    live_session.tick = 7

    live_session._fail_safe("replayed command rejected")

    assert live_session.security_stop == {
        "reason": "replayed command rejected",
        "tick": 7,
        "simulation_time_s": 3.0,
        "trial_id": "trial-security",
    }
    stop = plant.commands[-1]
    assert stop.source == "safety_controller"
    assert stop.requested_speed_pu == 0.0
    assert stop.load_torque_pu == 0.0
    assert stop.cooling_flow_pu == 1.0


@pytest.mark.parametrize(
    ("security_mode", "expected_decision"),
    [
        ("no_detection", "allow"),
        ("detection_only", "allow"),
        ("prevention", "blocked_safe_state"),
    ],
)
def test_live_demo_shows_command_change_and_mode_decision(
    security_mode,
    expected_decision,
    tmp_path,
    monkeypatch,
):
    import server.live_server as live_server

    monkeypatch.setenv("CYBER_RANGE_API_TOKEN", "test-operator-token")
    monkeypatch.setenv("CYBER_RANGE_DEMO_TOKEN", "test-demo-token")
    monkeypatch.setattr(live_server, "FMUPlant", DemonstrationPlant)
    original_safe_load = live_server.yaml.safe_load

    def load_config(stream):
        config = original_safe_load(stream)
        config["security"]["audit_dir"] = str(tmp_path)
        return config

    monkeypatch.setattr(live_server.yaml, "safe_load", load_config)
    monkeypatch.setattr(
        live_server,
        "build_security_context",
        lambda _config, trial_id: (
            SecurityAuditLog(
                sink_path=tmp_path / f"{trial_id}_events.jsonl"
            ),
            CommandSecurityPolicy(),
            None,
        ),
    )

    live = LiveSession()
    trial_request = StartTrialRequest(
        fmu=str(
            Path("models/InductionMotorDigitalTwin18kW.fmu").resolve()
        ),
        stop_s=1.5,
        step_s=0.1,
        security_mode=security_mode,
        remote_demo_enabled=True,
    )
    asyncio.run(live.start(trial_request))
    live.inject_demo_attack(
        DemoAttackRequest(kind="command_tampering", duration_s=1.0)
    )

    deadline = time.monotonic() + 5.0
    observed_state = None
    while time.monotonic() < deadline:
        state = live.latest_state
        if (
            state
            and state["live_io"]["attack"]["kind"] == "command_tampering"
            and state["live_io"]["command"]["modified"]
        ):
            observed_state = state
            break
        if not live.is_running():
            break
        time.sleep(0.02)

    if live.is_running():
        asyncio.run(live.stop())

    assert observed_state is not None
    live_command = observed_state["live_io"]["command"]
    assert live_command["controller"]["load_torque_pu"] != pytest.approx(
        live_command["attacker"]["load_torque_pu"]
    )
    assert live_command["decision"] == expected_decision
    if security_mode == "prevention":
        assert live_command["applied"]["load_torque_pu"] == 0.0
        assert live_command["applied"]["requested_speed_pu"] == 0.5
    else:
        assert live_command["applied"]["load_torque_pu"] == pytest.approx(
            live_command["attacker"]["load_torque_pu"]
        )