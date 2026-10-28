import asyncio

from communication.simulated import SimulatedCommunication
from plant.interface import ControlCommand, PlantInterface, PlantState
from server.live_server import LiveSession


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