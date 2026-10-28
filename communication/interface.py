from __future__ import annotations

from abc import ABC, abstractmethod

from communication.audit import (
    SecurityAuditLog,
    SecurityEvent,
    command_fingerprint,
)
from communication.security import (
    CommandSecurityError,
    CommandSecurityPolicy,
    StateSecurityPolicy,
)
from plant.interface import ControlCommand, PlantInterface, PlantState


class CommunicationInterface(ABC):
    """Replaceable controller-to-device transport boundary."""

    @abstractmethod
    def read_state(self) -> PlantState:
        raise NotImplementedError

    @abstractmethod
    def send_command(self, command: ControlCommand) -> None:
        raise NotImplementedError

    @abstractmethod
    def step(self, step_s: float) -> PlantState:
        raise NotImplementedError


class PlantCommunication(CommunicationInterface):
    """Internal transport used by the current simulation."""

    def __init__(
        self,
        plant: PlantInterface,
        security_policy: CommandSecurityPolicy | None = None,
        state_security_policy: StateSecurityPolicy | None = None,
        audit_log: SecurityAuditLog | None = None,
    ) -> None:
        self.plant = plant
        self.security_policy = security_policy or CommandSecurityPolicy()
        self.state_security_policy = state_security_policy or StateSecurityPolicy()
        self.audit_log = audit_log or SecurityAuditLog()

    def _record_allow(
        self,
        command: ControlCommand,
        simulation_time_s: float | None,
    ) -> None:
        self.audit_log.record(
            self._event(
                category="command",
                decision="allow",
                rule="policy",
                detail="command accepted",
                command=command,
                simulation_time_s=simulation_time_s,
            )
        )

    def _record_deny(
        self,
        error: Exception,
        *,
        category: str,
        command: ControlCommand | None = None,
        simulation_time_s: float | None = None,
    ) -> None:
        self.audit_log.record_policy_failure(
            category=category,
            error=error,
            source=command.source if command is not None else "",
            command_id=command.command_id if command is not None else "",
            fingerprint=command_fingerprint(command) if command is not None else "",
            simulation_time_s=simulation_time_s,
        )

    def _event(
        self,
        *,
        category: str,
        decision: str,
        rule: str,
        detail: str,
        command: ControlCommand | None = None,
        simulation_time_s: float | None = None,
    ) -> SecurityEvent:
        return SecurityEvent(
            category=category,
            decision=decision,
            rule=rule,
            detail=detail,
            source=command.source if command is not None else "",
            command_id=command.command_id if command is not None else "",
            fingerprint=command_fingerprint(command) if command is not None else "",
            simulation_time_s=simulation_time_s,
        )

    def read_state(self) -> PlantState:
        state = self.plant.read_state()
        try:
            self.state_security_policy.validate(state)
        except CommandSecurityError as error:
            self._record_deny(
                error,
                category="telemetry",
                simulation_time_s=state.timestamp_s,
            )
            raise
        return state

    def send_command(self, command: ControlCommand) -> None:
        try:
            self.security_policy.validate(command)
        except CommandSecurityError as error:
            self._record_deny(
                error,
                category="command",
                command=command,
                simulation_time_s=command.timestamp_s,
            )
            raise
        self._record_allow(command, command.timestamp_s)
        self.plant.send_command(command)

    def step(self, step_s: float) -> PlantState:
        state = self.plant.step(step_s)
        try:
            self.state_security_policy.validate(state)
        except CommandSecurityError as error:
            self._record_deny(
                error,
                category="telemetry",
                simulation_time_s=state.timestamp_s,
            )
            raise
        return state
