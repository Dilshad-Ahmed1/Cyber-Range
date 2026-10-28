from __future__ import annotations

from communication.audit import SecurityAuditLog
from communication.interface import PlantCommunication
from communication.security import CommandSecurityPolicy, StateSecurityPolicy
from plant.interface import PlantInterface


class SimulatedCommunication(PlantCommunication):
    """In-process transport for the FMU-backed simulation."""

    def __init__(
        self,
        plant: PlantInterface,
        security_policy: CommandSecurityPolicy | None = None,
        state_security_policy: StateSecurityPolicy | None = None,
        audit_log: SecurityAuditLog | None = None,
    ) -> None:
        super().__init__(
            plant,
            security_policy=security_policy,
            state_security_policy=state_security_policy,
            audit_log=audit_log,
        )
