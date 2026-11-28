import pytest

from communication.security import CommandSecurityError, CommandSecurityPolicy
from plant.interface import ControlCommand


def test_policy_rejects_out_of_range_motor_command():
    policy = CommandSecurityPolicy()

    with pytest.raises(CommandSecurityError, match="load_torque_pu"):
        policy.validate(ControlCommand(load_torque_pu=4.0))


def test_policy_rejects_replayed_command_id():
    policy = CommandSecurityPolicy()
    command = ControlCommand(timestamp_s=1.0, command_id="cmd-1")

    policy.validate(command)
    with pytest.raises(CommandSecurityError, match="replayed"):
        policy.validate(command)


def test_policy_rejects_untrusted_source_and_stale_timestamp():
    policy = CommandSecurityPolicy()

    with pytest.raises(CommandSecurityError, match="untrusted"):
        policy.validate(ControlCommand(source="attacker"))

    policy.validate(ControlCommand(timestamp_s=2.0))
    with pytest.raises(CommandSecurityError, match="stale"):
        policy.validate(ControlCommand(timestamp_s=1.0))


def test_policy_rejects_non_finite_metadata():
    policy = CommandSecurityPolicy()

    with pytest.raises(CommandSecurityError, match="unsafe"):
        policy.validate(ControlCommand(metadata={"operator_note": float("nan")}))