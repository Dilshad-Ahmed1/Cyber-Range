from __future__ import annotations

import shutil
import sys
import time
from pathlib import Path
from typing import Any

from fmpy import extract, read_model_description
from fmpy.fmi2 import FMU2Slave

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


INPUTS = [
    "u_load_torque_pu",
    "u_speed_pu",
    "u_cooling_flow_pu",
]

OPTIONAL_INPUTS = [
    "f_sensor_bias_C",
    "f_sensor_freeze",
    "f_cooling_eff",
    "f_rth_degradation",
    "f_unbalance_severity",
    "u_ambient_C",
    "f_load_overload_pu",
    "f_mechanical_friction_factor",
    "f_voltage_unbalance_pu",
    "f_supply_voltage_degradation_pu",
    "f_supply_frequency_deviation_pu",
]

OUTPUTS = [
    "T_winding_C",
    "T_frame_C",
    "T_sensor_C",
    "omega_rad_s",
    "speed_rpm",
    "torque_load_Nm",
    "torque_motor_Nm",
    "P_electrical_W",
    "P_shaft_W",
    "P_loss_total_W",
    "I_rms_A",
    "vibration_mm_s_out",
    "thermal_margin_to_critical_K",
    "thermal_state",
]

OPTIONAL_OUTPUTS = [
    "T_winding_K",
    "T_frame_K",
    "T_ambient_K",
    "T_ambient_C",
    "P_motor_losses_W",
    "P_winding_losses_W",
    "P_fixed_losses_W",
    "current_pu",
    "load_torque_pu",
    "power_factor",
    "reactive_power_var",
    "supply_frequency_Hz",
    "line_voltage_rms_V",
    "voltage_unbalance_percent",
    "cooling_effectiveness",
    "mechanical_unbalance_supported",
]

_OPTIONAL_INPUT_DEFAULTS: dict[str, Any] = {
    "f_sensor_bias_C": 0.0,
    "f_sensor_freeze": False,
    "f_cooling_eff": 1.0,
    "f_rth_degradation": 1.0,
    "f_unbalance_severity": 0.0,
    "u_ambient_C": 20.0,
    "f_load_overload_pu": 0.0,
    "f_mechanical_friction_factor": 1.0,
    "f_voltage_unbalance_pu": 0.0,
    "f_supply_voltage_degradation_pu": 0.0,
    "f_supply_frequency_deviation_pu": 0.0,
}

# OpenModelica 1.27.1's exported CVODE FMU fails above this interval during
# the load transient; larger Digital Twin cycles are subdivided.
_INDUCTION_MAX_COMMUNICATION_STEP_S = 0.1


class FMURuntime:
    """Single reusable FMI 2.0 Co-Simulation runtime for the project.

    Handles FMU lifecycle, typed FMI I/O, stepping, and solver timing.
    """

    def __init__(self, fmu_path: Path, stop_time: float | None = None) -> None:
        self.fmu_path = Path(fmu_path).resolve()
        self.stop_time = stop_time

        self.md = read_model_description(str(self.fmu_path))
        if self.md.fmiVersion != "2.0":
            raise RuntimeError(f"Expected FMI 2.0, got {self.md.fmiVersion}")
        if self.md.coSimulation is None:
            raise RuntimeError("FMU is not a Co-Simulation FMU.")

        by_name = {v.name: v for v in self.md.modelVariables}
        if "InductionMotorDigitalTwin18kW" not in str(self.md.modelName):
            raise RuntimeError(
                "The cybersecurity simulation requires the MSL 18.5 kW "
                "induction-motor FMU; "
                f"received {self.md.modelName!r}."
            )
        missing = [n for n in INPUTS + OUTPUTS if n not in by_name]
        if missing:
            raise KeyError(f"FMU variables not found: {missing}")

        self.in_var = {
            n: by_name[n]
            for n in INPUTS + OPTIONAL_INPUTS
            if n in by_name
        }
        self.out_var = {
            n: by_name[n]
            for n in OUTPUTS + OPTIONAL_OUTPUTS
            if n in by_name
        }
        self.plant_profile = "induction"

        self.in_vr = {n: v.valueReference for n, v in self.in_var.items()}
        self.out_vr = {n: v.valueReference for n, v in self.out_var.items()}

        self.unzip_dir = Path(extract(str(self.fmu_path)))
        self.fmu = FMU2Slave(
            guid=self.md.guid,
            unzipDirectory=str(self.unzip_dir),
            modelIdentifier=self.md.coSimulation.modelIdentifier,
            instanceName="motorTwin",
        )
        self.initialized = False
        self.current_time = 0.0

    @staticmethod
    def _kind(variable: Any) -> str:
        """Return a normalized FMI variable type name."""
        value = getattr(variable, "type", "")
        return str(getattr(value, "name", value)).strip().lower()

    def initialize(self, inputs: dict[str, Any] | None = None) -> dict[str, float]:
        if self.initialized:
            return self.get_outputs()

        initial: dict[str, Any] = {
            "u_load_torque_pu": 1.0,
            "u_speed_pu": 1.0,
            "u_cooling_flow_pu": 1.0,
            **_OPTIONAL_INPUT_DEFAULTS,
        }
        if inputs:
            initial.update(inputs)

        self.fmu.instantiate()
        self.fmu.setupExperiment(startTime=0.0, stopTime=self.stop_time)
        self.fmu.enterInitializationMode()
        self.set_inputs(initial)
        self.fmu.exitInitializationMode()
        self.initialized = True
        self.current_time = 0.0
        return self.get_outputs()

    def set_inputs(self, inputs: dict[str, Any]) -> None:
        """Set inputs using the FMI primitive matching their declared type."""
        unknown = sorted(
            set(inputs) - set(INPUTS) - set(OPTIONAL_INPUTS)
        )
        if unknown:
            raise KeyError(f"Unknown FMU inputs: {unknown}")

        unsupported = {
            name: value
            for name, value in inputs.items()
            if name in OPTIONAL_INPUTS
            and name not in self.in_var
            and value != _OPTIONAL_INPUT_DEFAULTS[name]
        }
        if unsupported:
            raise ValueError(
                "Active plant inputs are unsupported by this FMU: "
                f"{unsupported}"
            )

        real_vr: list[int] = []
        real_val: list[float] = []
        int_vr: list[int] = []
        int_val: list[int] = []
        bool_vr: list[int] = []
        bool_val: list[int] = []

        for name, value in inputs.items():
            if name not in self.in_var:
                continue
            kind = self._kind(self.in_var[name])
            vr = self.in_vr[name]

            if kind == "real":
                real_vr.append(vr)
                real_val.append(float(value))
            elif kind in {"integer", "enumeration"}:
                int_vr.append(vr)
                int_val.append(int(value))
            elif kind == "boolean":
                bool_vr.append(vr)
                # Cast explicitly to integer 1/0 for FMI C-ABI safety
                bool_val.append(1 if value else 0)
            else:
                raise TypeError(f"Unsupported FMU input type for {name}: {kind}")

        if real_vr:
            self.fmu.setReal(real_vr, real_val)
        if int_vr:
            self.fmu.setInteger(int_vr, int_val)
        if bool_vr:
            self.fmu.setBoolean(bool_vr, bool_val)

    def get_outputs(self) -> dict[str, float]:
        """Read outputs using the primitive required by each FMU variable type."""
        real_names, real_vr = [], []
        int_names, int_vr = [], []
        bool_names, bool_vr = [], []

        for name in OUTPUTS + OPTIONAL_OUTPUTS:
            if name not in self.out_var:
                continue
            kind = self._kind(self.out_var[name])
            vr = self.out_vr[name]
            if kind == "real":
                real_names.append(name)
                real_vr.append(vr)
            elif kind in {"integer", "enumeration"}:
                int_names.append(name)
                int_vr.append(vr)
            elif kind == "boolean":
                bool_names.append(name)
                bool_vr.append(vr)
            else:
                raise TypeError(f"Unsupported FMU output type for {name}: {kind}")

        result: dict[str, float] = {}

        if real_vr:
            vals = self.fmu.getReal(real_vr)
            for name, val in zip(real_names, vals):
                result[name] = float(val)

        if int_vr:
            vals = self.fmu.getInteger(int_vr)
            for name, val in zip(int_names, vals):
                result[name] = float(val)

        if bool_vr:
            vals = self.fmu.getBoolean(bool_vr)
            for name, val in zip(bool_names, vals):
                result[name] = float(1.0 if val else 0.0)

        return result

    def supports_input(self, name: str) -> bool:
        """Whether this FMU declares an optional or required input."""
        return name in self.in_var

    def step(
        self,
        step_size: float,
        inputs: dict[str, Any] | None = None,
    ) -> tuple[dict[str, float], float]:
        """Apply inputs, perform one FMU communication step, then read outputs."""
        if not self.initialized:
            raise RuntimeError("FMU must be initialized before stepping.")
        if step_size <= 0.0:
            raise ValueError("step_size must be > 0")

        if inputs:
            self.set_inputs(inputs)

        t0 = time.perf_counter()
        end_time = self.current_time + step_size
        max_step_size = (
            _INDUCTION_MAX_COMMUNICATION_STEP_S
            if self.plant_profile == "induction"
            else step_size
        )
        while self.current_time < end_time - 1e-12:
            communication_step = min(
                max_step_size,
                end_time - self.current_time,
            )
            status = self.fmu.doStep(
                currentCommunicationPoint=self.current_time,
                communicationStepSize=communication_step,
            )
            if status not in (None, 0):
                raise RuntimeError(
                    "FMU doStep returned non-success status "
                    f"{status} at t={self.current_time:g}s "
                    f"for {communication_step:g}s step."
                )
            self.current_time += communication_step
        elapsed = time.perf_counter() - t0

        return self.get_outputs(), elapsed

    def close(self) -> None:
        """Safely clean up temporary unzipped files without triggering OpenModelica C-heap crashes."""
        if not self.initialized:
            return

        self.initialized = False

        # NOTE: Calling self.fmu.freeInstance() or self.fmu.terminate() on OpenModelica CVODE 
        # FMUs on Windows causes a STATUS_HEAP_CORRUPTION (0xc0000374) crash during exception handling.
        # OS-level process termination handles the DLL memory safely on exit.
        try:
            shutil.rmtree(self.unzip_dir, ignore_errors=True)
        except Exception:
            pass

    def __enter__(self) -> FMURuntime:
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()