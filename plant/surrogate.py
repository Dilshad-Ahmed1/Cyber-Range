from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Callable

from plant.interface import ControlCommand, PlantInterface, PlantState


InputModifier = Callable[[float, dict[str, Any]], dict[str, Any]]


@dataclass(frozen=True)
class SurrogateEvaluation:
    """Simulation-only ground truth matching FMUPlant.read_simulation_evaluation()."""

    time_s: float
    outputs: dict[str, float]


class PythonMotorPlant(PlantInterface):
    """Calibrated Python ODE surrogate of InductionMotorDigitalTwin18kW.mo.

    Used when the compiled Modelica FMU is unavailable in the local
    environment. Implements the same 18.5 kW nominal ratings, 2-node thermal
    network, load-torque slew dynamics, and 9 physical-fault channels while
    enforcing the same separation between observable ``PlantState`` and
    evaluation-only winding temperature truth.
    """

    def __init__(
        self,
        *,
        stop_time_s: float = 120.0,
        input_modifier: InputModifier | None = None,
        noise_std_pu: float = 0.0,
        seed: int = 0,
    ) -> None:
        self.stop_time_s = float(stop_time_s)
        self.input_modifier = input_modifier
        self.noise_std_pu = max(0.0, float(noise_std_pu))
        self._seed = int(seed)

        # Nominal ratings matching config/twin_config.yaml & InductionMotorDigitalTwin18kW.mo
        self.p_nom_W = 18500.0
        self.v_nom_V = 400.0
        self.i_nom_A = 32.85
        self.eff_nom = 0.9049
        self.pf_nom = 0.898
        self.f_nom_Hz = 50.0
        self.pole_pairs = 2
        self.n_sync_nom_rpm = 1500.0
        self.n_nom_rpm = 1462.5
        self.slip_nom = (self.n_sync_nom_rpm - self.n_nom_rpm) / self.n_sync_nom_rpm
        self.omega_nom = 2.0 * math.pi * self.n_nom_rpm / 60.0
        self.t_shaft_nom_Nm = self.p_nom_W / self.omega_nom

        self.t_amb_C = 20.0
        self.c_w = 15000.0
        self.c_f = 35000.0
        self.r_wf = 0.010
        self.r_fa_nom = 0.0296652
        self.g_fa_nom = 1.0 / self.r_fa_nom
        self.w_loss_frac = 0.644
        self.p_loss_nom_W = self.p_nom_W * (1.0 / self.eff_nom - 1.0)
        self.t_critical_C = 120.0

        self.current_time_s = 0.0
        self._tw_C = 90.0
        self._tf_C = 77.4827
        self._load_torque_pu = 1.0
        self._speed_rpm = self.n_nom_rpm
        self._command = ControlCommand()
        self._frozen_temp_C: float | None = None
        self._prev_freeze = False
        self._fault_values: dict[str, Any] = self._default_faults()
        self._rng = self._make_rng(self._seed)

    @staticmethod
    def _make_rng(seed: int):
        import random

        return random.Random(seed)

    @staticmethod
    def _default_faults() -> dict[str, Any]:
        return {
            "f_sensor_bias_C": 0.0,
            "f_sensor_freeze": False,
            "f_cooling_eff": 1.0,
            "f_rth_degradation": 1.0,
            "f_load_overload_pu": 0.0,
            "f_mechanical_friction_factor": 1.0,
            "f_voltage_unbalance_pu": 0.0,
            "f_supply_voltage_degradation_pu": 0.0,
            "f_supply_frequency_deviation_pu": 0.0,
        }

    def __enter__(self) -> "PythonMotorPlant":
        self.start()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.stop()

    def start(self) -> PlantState:
        self.reset()
        return self.read_state()

    def stop(self) -> None:
        return None

    def reset(self) -> None:
        self.current_time_s = 0.0
        self._tw_C = 90.0
        self._tf_C = 77.4827
        self._load_torque_pu = 1.0
        self._speed_rpm = self.n_nom_rpm
        self._command = ControlCommand()
        self._frozen_temp_C = None
        self._prev_freeze = False
        self._fault_values = self._default_faults()
        self._rng = self._make_rng(self._seed)

    def send_command(self, command: ControlCommand) -> None:
        self._command = command

    def _effective_inputs(self, time_s: float) -> dict[str, Any]:
        base = {**self._command.as_inputs(), **self._default_faults()}
        if self.input_modifier is not None:
            return self.input_modifier(time_s, base)
        return base

    def _compute_outputs(self, inputs: dict[str, Any]) -> dict[str, float]:
        u_speed = min(1.1, max(0.5, float(inputs.get("u_speed_pu", 1.0))))
        u_cool = min(1.0, max(0.0, float(inputs.get("u_cooling_flow_pu", 1.0))))
        f_cool = min(1.0, max(0.05, float(inputs.get("f_cooling_eff", 1.0))))
        f_rth = min(5.0, max(1.0, float(inputs.get("f_rth_degradation", 1.0))))
        f_fric = max(1.0, float(inputs.get("f_mechanical_friction_factor", 1.0)))
        f_v_deg = min(0.2, max(0.0, float(inputs.get("f_supply_voltage_degradation_pu", 0.0))))
        f_unbal = min(0.1, max(0.0, float(inputs.get("f_voltage_unbalance_pu", 0.0))))
        f_freq = min(0.1, max(-0.1, float(inputs.get("f_supply_frequency_deviation_pu", 0.0))))
        f_bias = float(inputs.get("f_sensor_bias_C", 0.0))
        f_freeze = bool(inputs.get("f_sensor_freeze", False))

        if f_freeze and not self._prev_freeze:
            self._frozen_temp_C = self._tw_C
        elif not f_freeze:
            self._frozen_temp_C = None
        self._prev_freeze = f_freeze

        sensor_base = (
            self._frozen_temp_C
            if f_freeze and self._frozen_temp_C is not None
            else self._tw_C
        )
        t_sensor_C = sensor_base + f_bias

        omega = max(1.0, 2.0 * math.pi * self._speed_rpm / 60.0)
        torque_load_Nm = self._load_torque_pu * self.t_shaft_nom_Nm
        extra_fric_Nm = max(0.0, f_fric - 1.0) * (180.0 / self.omega_nom)
        extra_fric_loss_W = extra_fric_Nm * omega
        p_shaft_W = torque_load_Nm * omega

        v_pu = u_speed * (1.0 - f_v_deg)
        v_line_V = self.v_nom_V * v_pu * (1.0 + f_unbal)
        freq_Hz = self.f_nom_Hz * u_speed * (1.0 + f_freq)

        # Induction machine current scales with shaft+friction load torque and magnetizing flux.
        torque_pu = max(0.05, (torque_load_Nm + extra_fric_Nm) / self.t_shaft_nom_Nm)
        flux_ratio = max(0.5, (1.0 - f_v_deg) / max(0.5, 1.0 + f_freq))
        i_pu = math.sqrt(0.32 ** 2 + (0.947 * torque_pu / flux_ratio) ** 2)
        i_rms_A = self.i_nom_A * i_pu

        p_w_loss = self.w_loss_frac * self.p_loss_nom_W * (i_pu ** 2)
        p_f_loss = (
            (1.0 - self.w_loss_frac)
            * self.p_loss_nom_W
            * ((self._speed_rpm / self.n_nom_rpm) ** 2)
            * (v_pu ** 2)
        )
        p_elec_W = p_shaft_W + p_w_loss + p_f_loss + extra_fric_loss_W
        c_eff = min(1.0, max(0.05, u_cool * f_cool / f_rth))

        if self.noise_std_pu > 0.0:
            self._speed_rpm = max(
                0.0, self._speed_rpm * (1.0 + self._rng.gauss(0.0, self.noise_std_pu))
            )
            t_sensor_C += self._rng.gauss(0.0, self.noise_std_pu * 25.0)
            i_rms_A = max(0.0, i_rms_A * (1.0 + self._rng.gauss(0.0, self.noise_std_pu)))

        return {
            "T_winding_C": self._tw_C,
            "T_frame_C": self._tf_C,
            "T_sensor_C": t_sensor_C,
            "T_ambient_C": self.t_amb_C,
            "speed_rpm": self._speed_rpm,
            "I_rms_A": i_rms_A,
            "current_pu": i_rms_A / self.i_nom_A,
            "line_voltage_rms_V": v_line_V,
            "supply_frequency_Hz": freq_Hz,
            "voltage_unbalance_percent": f_unbal * 200.0,
            "P_electrical_W": p_elec_W,
            "P_shaft_W": p_shaft_W,
            "P_winding_losses_W": p_w_loss,
            "P_fixed_losses_W": p_f_loss + extra_fric_loss_W,
            "torque_load_Nm": torque_load_Nm,
            "torque_motor_Nm": torque_load_Nm + extra_fric_Nm,
            "load_torque_pu": self._load_torque_pu,
            "cooling_effectiveness": c_eff,
            "thermal_margin_to_critical_K": self.t_critical_C - self._tw_C,
            "power_factor": self.pf_nom,
        }

    def read_state(self) -> PlantState:
        inputs = self._effective_inputs(self.current_time_s)
        self._fault_values = inputs
        out = self._compute_outputs(inputs)
        if self._tw_C >= self.t_critical_C:
            status = "critical"
        elif self._tw_C >= 100.0:
            status = "warning"
        else:
            status = "nominal"
        return PlantState(
            timestamp_s=self.current_time_s,
            speed_rpm=out["speed_rpm"],
            temperature_C=out["T_sensor_C"],
            current_A=out["I_rms_A"],
            voltage_V=out["line_voltage_rms_V"],
            electrical_power_W=out["P_electrical_W"],
            load_torque_Nm=out["torque_load_Nm"],
            frame_temperature_C=out["T_frame_C"],
            shaft_power_W=out["P_shaft_W"],
            motor_torque_Nm=out["torque_motor_Nm"],
            motor_status=status,
            ambient_temperature_C=out["T_ambient_C"],
            supply_frequency_Hz=out["supply_frequency_Hz"],
            power_factor=out["power_factor"],
            voltage_unbalance_percent=out["voltage_unbalance_percent"],
            current_pu=out["current_pu"],
            load_torque_pu=out["load_torque_pu"],
        )

    def read_simulation_evaluation(self) -> SurrogateEvaluation:
        return SurrogateEvaluation(
            time_s=self.current_time_s,
            outputs={
                "T_winding_C": self._tw_C,
                "T_frame_C": self._tf_C,
                "thermal_margin_to_critical_K": self.t_critical_C - self._tw_C,
            },
        )

    def step(self, step_s: float) -> PlantState:
        if step_s <= 0.0:
            raise ValueError("step_s must be positive")
        substeps = max(1, math.ceil(step_s / 0.05))
        dt = step_s / substeps
        for _ in range(substeps):
            inputs = self._effective_inputs(self.current_time_s)
            u_speed = min(1.1, max(0.5, float(inputs.get("u_speed_pu", 1.0))))
            u_load = min(1.5, max(0.0, float(inputs.get("u_load_torque_pu", 1.0))))
            u_cool = min(1.0, max(0.0, float(inputs.get("u_cooling_flow_pu", 1.0))))
            f_over = min(0.5, max(0.0, float(inputs.get("f_load_overload_pu", 0.0))))
            f_cool = min(1.0, max(0.05, float(inputs.get("f_cooling_eff", 1.0))))
            f_rth = min(5.0, max(1.0, float(inputs.get("f_rth_degradation", 1.0))))
            f_fric = max(1.0, float(inputs.get("f_mechanical_friction_factor", 1.0)))
            f_v_deg = min(0.2, max(0.0, float(inputs.get("f_supply_voltage_degradation_pu", 0.0))))
            f_freq = min(0.1, max(-0.1, float(inputs.get("f_supply_frequency_deviation_pu", 0.0))))

            target_load = min(1.5, max(0.0, u_load * (1.0 + f_over)))
            # Torque actuator slew rate matches Modelica load_torque_ramp_rate_pu_s = 0.2
            d_load = 0.2 * math.tanh((target_load - self._load_torque_pu) / 0.01)
            self._load_torque_pu = min(1.5, max(0.0, self._load_torque_pu + d_load * dt))

            # Induction motor slip & speed equilibrium (V/f scaled)
            sync_rpm = self.n_sync_nom_rpm * u_speed * (1.0 + f_freq)
            v_ratio = max(0.5, (1.0 - f_v_deg) / max(0.5, 1.0 + f_freq))
            extra_fric_pu = max(0.0, f_fric - 1.0) * (180.0 / self.p_nom_W)
            total_torque_pu = self._load_torque_pu + extra_fric_pu
            slip = min(0.25, max(0.001, self.slip_nom * total_torque_pu / (v_ratio ** 2)))
            target_speed_rpm = sync_rpm * (1.0 - slip)
            # First-order mechanical rotor lag (tau_mech ~ 0.15 s)
            self._speed_rpm += ((target_speed_rpm - self._speed_rpm) / 0.15) * dt

            # Thermal derivatives matching InductionMotorDigitalTwin18kW.mo
            out = self._compute_outputs(inputs)
            p_w = out["P_winding_losses_W"]
            p_f = out["P_fixed_losses_W"]
            c_eff = min(1.0, max(0.05, u_cool * f_cool / f_rth))
            g_fa = self.g_fa_nom * c_eff

            q_wf = (self._tw_C - self._tf_C) / self.r_wf
            q_fa = (self._tf_C - self.t_amb_C) / self.r_fa_nom * c_eff
            del g_fa
            d_tw = (p_w - q_wf) / self.c_w
            d_tf = (p_f + q_wf - q_fa) / self.c_f
            self._tw_C += d_tw * dt
            self._tf_C += d_tf * dt
            self.current_time_s += dt

        return self.read_state()
