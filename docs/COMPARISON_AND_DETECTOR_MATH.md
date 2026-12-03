# Empirical Comparison Against Existing Methods and Physics Math of the Detector

> **Scope & Backend Note:** Because the compiled Modelica FMU (`models/InductionMotorDigitalTwin18kW.fmu`) and OpenModelica (`omc`) are not present in this local environment, all executed benchmarks below ran against the calibrated Python ODE plant surrogate (`plant/surrogate.py`, matching the 18.5 kW parameters and 2-node thermal equations of `models/InductionMotorDigitalTwin18kW.mo`) coupled to the production `TwinPipeline`, `CyberPhysicalDetector` (**PG-EAR**), `CommandSecurityPolicy`, `StateSecurityPolicy`, and metric evaluators (`cybersecurity/metrics.py`, `analysis/cybersecurity_metrics.py`). Passing `--fmu <path>` to `experiments/run_baseline_comparison.py` executes the identical benchmark on the Modelica FMU.

---

## Part 1: Empirical Comparison Against Existing Methods

### 1.1 Methods Compared (`cybersecurity/baselines.py`)

All detectors evaluate the exact same observable `twin_measurement`, `ThermalStateEstimator` output (`StateEstimate`), previous `ControlCommand`, and `network_command_score` at every control step:

1. **`network_only` (`NetworkOnlyDetector`)** — Rule-based command boundary check (trusted source allowlist, finite values, `[0, 1]` bounds). No physical twin or telemetry inspection.
2. **`static_residual` (`StaticResidualDetector`)** — Single-cycle normalized twin residual thresholding (`max(speed_score, sensor_score, frame_score, physics_score, network_score) >= 0.70`, 2-cycle persistence). No CUSUM accumulation, no replay/freeze timestamp disambiguation, no ramp gate, and no physical attribution guard.
3. **`single_channel_cusum` (`SingleChannelCUSUMDetector`)** — Classical one-sided sequential CUSUM ($S_t = \min(S_{\max}, \max(0, S_{t-1} + r_t - \kappa))$ with $\kappa = 0.20, H = 1.0, S_{\max} = 10.0$) on normalized twin + network residuals (cf. Pasqualetti / Chamanbaz / Das), without PG-EAR's tight upper clamp, fast post-attack drain, physical-fault suppression, or ramp gate.
4. **`parity_space` (`ParitySpaceDetector`)** — Sliding-window ($W = 6$) $L_2$ parity residual across speed, thermal observer, and power-balance equations plus duplicate-frame detection without timestamp-advancement disambiguation (cf. Zhao et al., 2023).
5. **`kl_divergence_twin` (`KLDivergenceTwinDetector`)** — Information-theoretic multivariate Gaussian KL-divergence shift $D_{\mathrm{KL}}(\mathcal{N}(\mu_t, \Sigma_t) \parallel \mathcal{N}(\mu_0, \Sigma_0))$ over a sliding window ($W = 8$) of `[speed_residual_pu, temperature_residual_C, physics_residual_pu]` relative to a nominal warmup baseline $(\mu_0, \Sigma_0)$ (cf. Kreso et al., 2026).
6. **`pg_ear` (Ours — `CyberPhysicalDetector`)** — Physics-Grounded Evidence, Attribution and Response: command-boundary verification + timestamped replay-vs-freeze attestation + thermal observer + first-law power-balance + thermal-inertia step gate + current-gated sustained-ramp channel + bounded/drainable attribution-aware CUSUM + safe-state dwell.

---

### 1.2 Aggregate Detection Proof Across 18 Matched Scenarios

Scenario matrix (`experiments/run_baseline_comparison.py`):
- 1 normal baseline (`normal`)
- 6 cyberattacks (`unauthorized_command`, `command_tampering`, `sensor_spoofing`, `replay`, `false_data_injection`, `gradual_manipulation`)
- 8 physical-fault negative controls (`cooling_failure`, `sensor_bias`, `sensor_freeze`, `sudden_overload`, `overload`, `mechanical_friction`, `supply_degradation`, `rth_degradation`)
- 3 combined attack + physical-fault cases (`false_data_injection`, `gradual_manipulation`, and `sensor_spoofing` paired with `cooling_failure`)

#### Run A: Standard Campaign (`stop = 120 s`, `dt = 0.5 s`, `onset = 30 s`, `attack = 60 s`, `fault_duration = 600 s`, `noise = 0`)
Artifact: `results/benchmarks/20261203T092816Z/summary_by_method.csv`

| Method | Cyber Recall | Cyber Precision | Cyber F1 | Cyber FPR | ROC AUC | PR AUC | Mean Latency (s) | Missed Attacks | Post-Attack False Alarms | Physical Fault FPR |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `network_only` | 0.2204 | 0.2204 | 0.2204 | 0.0019 | 0.6093 | 0.6100 | 0.5000 | 7 | 2 | 0.0000 |
| `static_residual` | 0.7879 | 0.8870 | 0.8249 | 0.0019 | 0.9471 | 0.9408 | 6.8750 | 1 | 2 | 0.0000 |
| `single_channel_cusum` | 0.8264 | 0.6201 | 0.7072 | 0.3611 | 0.9300 | 0.9277 | 4.2500 | 1 | 390 | 0.0000 |
| `parity_space` | 0.9045 | 0.9915 | 0.9387 | 0.0074 | 0.9937 | 0.9935 | 5.7778 | 0 | 8 | 0.0000 |
| `kl_divergence_twin` | 0.8228 | 0.8463 | 0.8318 | 0.0407 | 0.9118 | 0.8924 | 4.5000 | 1 | 44 | 0.0000 |
| **`pg_ear` (Ours)** | **0.9743** | **0.9981** | **0.9859** | **0.0019** | **0.9971** | **0.9968** | **1.5556** | **0** | **2** | **0.0000** |

#### Run B: Stress Campaign with Full-Magnitude Physical Faults & Measurement Noise (`stop = 180 s`, `fault_duration = 60 s`, `noise = 0.001`)
Artifact: `results/benchmarks/20261203T092958Z/summary_by_method.csv`

| Method | Cyber Recall | Cyber Precision | Cyber F1 | Cyber FPR | ROC AUC | PR AUC | Mean Latency (s) | Missed Attacks | Post-Attack False Alarms | Physical-Fault Misclassification Rate |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `network_only` | 0.2204 | 0.2204 | 0.2204 | 0.0009 | 0.6097 | 0.4806 | 0.5000 | 7 | 2 | 0.0000 |
| `static_residual` | 0.7897 | 0.8870 | 0.8264 | 0.0009 | 0.9407 | 0.9386 | 6.7500 | 1 | 2 | 0.0747 |
| `single_channel_cusum` | 0.8264 | 0.6015 | 0.6948 | 0.2004 | 0.9311 | 0.9248 | 4.2500 | 1 | 431 | 0.0986 |
| `parity_space` | 0.9027 | 0.9915 | 0.9373 | 0.0037 | 0.9953 | 0.9923 | 5.8889 | 0 | 8 | 0.0698 |
| `kl_divergence_twin` | 0.8228 | 0.8463 | 0.8318 | 0.0205 | 0.9327 | 0.8789 | 4.5000 | 1 | 44 | 0.1247 |
| **`pg_ear` (Ours)** | **0.9412** | **0.9981** | **0.9666** | **0.0009** | **0.9970** | **0.9953** | **3.5556** | **0** | **2** | **0.0000** |

#### Run C: Multi-Seed Statistical Robustness (5 Seeds, `stop = 180 s`, `fault_duration = 60 s`, `noise = 0.002`, Mean ± 95% CI)
Artifact: `results/benchmarks/20261203T093853Z/multi_seed_summary.csv`

| Method | Cyber Recall (Mean ± 95% CI) | Cyber F1 (Mean ± 95% CI) | Cyber FPR | ROC AUC (Mean ± 95% CI) | Mean Latency (s) | Physical-Fault Misclassification Rate |
|---|---:|---:|---:|---:|---:|---:|
| `network_only` | 0.2204 ± 0.0000 | 0.2204 ± 0.0000 | 0.0009 | 0.6097 ± 0.0000 | 0.5000 ± 0.0000 | 0.0000 ± 0.0000 |
| `static_residual` | 0.7883 ± 0.0031 | 0.8252 ± 0.0025 | 0.0009 | 0.9281 ± 0.0276 | 6.7500 ± 0.0775 | 0.0746 ± 0.0003 |
| `single_channel_cusum` | 0.8275 ± 0.0009 | 0.6868 ± 0.0013 | 0.2137 | 0.9188 ± 0.0275 | 4.1750 ± 0.0600 | 0.0983 ± 0.0009 |
| `parity_space` | 0.9041 ± 0.0007 | 0.9384 ± 0.0005 | 0.0037 | 0.9919 ± 0.0021 | 5.6445 ± 0.1445 | 0.0700 ± 0.0001 |
| `kl_divergence_twin` | 0.8198 ± 0.0021 | 0.8299 ± 0.0014 | 0.0205 | 0.9629 ± 0.0165 | 4.7000 ± 0.1470 | 0.1212 ± 0.0018 |
| **`pg_ear` (Ours)** | **0.9339 ± 0.0020** | **0.9618 ± 0.0013** | **0.0009** | **0.9933 ± 0.0016** | **4.0000 ± 0.1193** | **0.0000 ± 0.0000** |

---

### 1.3 Scenario-Level Proof: Why Existing Methods Fail Where PG-EAR Succeeds

From `results/benchmarks/20261203T092816Z/detection_comparison.csv` and `results/benchmarks/20261203T092958Z/detection_comparison.csv`:

1. **Stealthy `gradual_manipulation` (Run A: +250 rpm telemetry ramp over 60 s):**
   - `network_only`: Recall **0.0000** (command stays within `[0, 1]` from trusted `"controller"`).
   - `static_residual`: Recall **0.5785**, Latency **25.5 s** (waits until absolute speed error crosses 10% tolerance).
   - `parity_space`: Recall **0.6198**, Latency **23.0 s**.
   - `kl_divergence_twin`: Recall **0.7355**, Latency **16.0 s**, **7** post-attack false alarms.
   - `single_channel_cusum`: Recall **0.7769**, Latency **13.5 s**, **45** post-attack false alarms (`FPR = 0.3750`).
   - **`pg_ear` (Ours)**: Recall **0.9256**, Latency **4.5 s** ($5.7\times$ faster than static residual), **0** post-attack false alarms (`FPR = 0.0000`).

2. **Telemetry `replay` (Run A):**
   - `network_only`, `static_residual`, `single_channel_cusum`, `kl_divergence_twin`: Recall **0.0000** (replayed healthy frames remain inside physical residual and Gaussian baseline bounds).
   - **`pg_ear` (Ours)**: Recall **0.9835**, F1 **0.9917**, Latency **1.0 s**, FPR **0.0000**.

3. **Full-Magnitude Physical-Fault Negative Controls (Run B):**
   - **`physical_sensor_bias` (+10 °C gradual physical bias):**
     - `static_residual`: **59.72%** false cyber alarms (`FPR = 0.5972`)
     - `single_channel_cusum`: **72.22%** false cyber alarms (`FPR = 0.7222`)
     - `parity_space`: **55.83%** false cyber alarms (`FPR = 0.5583`)
     - `kl_divergence_twin`: **75.28%** false cyber alarms (`FPR = 0.7528`)
     - **`pg_ear` (Ours)**: **0.00%** false cyber alarms (`FPR = 0.0000`) — thermal-inertia jump gate keeps slow bias on the `physical` channel.
   - **`physical_sudden_overload` (+50% load step):**
     - `single_channel_cusum`: **6.67%** false cyber alarms (`FPR = 0.0667`)
     - `kl_divergence_twin`: **24.44%** false cyber alarms (`FPR = 0.2444`)
     - **`pg_ear` (Ours)**: **0.00%** false cyber alarms (`FPR = 0.0000`) — Layer 3b current gate rejects load-induced speed drops.

---

### 1.4 Closed-Loop Prevention & Layer Ablation Proof

From `results/benchmarks/20261203T092816Z/prevention_comparison.csv`:

| Scenario | Method | Attack Success Rate | Mitigation Rate | Unsafe-Command Prevention Rate | Latency (s) | Post-Attack False Alarms |
|---|---|---:|---:|---:|---:|---:|
| `cyber_command_tampering` | `no_security` | 1.0000 | 0.0000 | 0.0000 | — | 0 |
| `cyber_command_tampering` | `network_only` | 0.5041 | 0.4959 | 0.4959 | 0.5 | 1 |
| `cyber_command_tampering` | `single_channel_cusum` | 0.0248 | 0.9752 | 0.9752 | 1.5 | 60 |
| `cyber_command_tampering` | `parity_space` | 0.5041 | 0.4959 | 0.4959 | 0.5 | 1 |
| `cyber_command_tampering` | `kl_divergence_twin` | 0.6694 | 0.3306 | 0.3306 | 1.0 | 0 |
| `cyber_command_tampering` | **`pg_ear_prevention`** | **0.0000** | **1.0000** | **1.0000** | **0.0** | **0** |
| `cyber_replay` | `single_channel_cusum` / `kl_divergence_twin` | 1.0000 | 0.0000 | — | — | 0 |
| `cyber_replay` | **`pg_ear_prevention`** | **0.0000** | **1.0000** | — | **0.0** | **0** |
| `cyber_gradual_manipulation` | `parity_space` | 1.0000 | 0.6198 | — | 23.0 | 60 |
| `cyber_gradual_manipulation` | `kl_divergence_twin` | 1.0000 | 0.7355 | — | 16.0 | 60 |
| `cyber_gradual_manipulation` | **`pg_ear_prevention`** | **1.0000** | **0.9256** | — | **4.5** | **0** |

From `results/benchmarks/20261203T092816Z/ablation_layers.csv` (Leave-One-Layer-Out in closed-loop prevention):

| Variant | `cyber_sensor_spoofing` Recall / Mitigation | `cyber_gradual_manipulation` Recall / Mitigation / Latency |
|---|---:|---:|
| `pg_ear_full` | **0.9917** / **0.9917** | **0.8182** / **0.9256** / **4.5 s** |
| `no_l3_sensor_jump` | **0.0000** / **0.0000** (misattributed as physical bias) | 0.8182 / 0.9256 / 4.5 s |
| `no_l3b_ramp_gate` | 0.9917 / 0.9917 | **0.7438** / **0.7438** / **15.5 s** |
| `no_l4_cusum_accum` | 0.9917 / 0.9917 | **0.6612** / 0.9256 / 4.5 s |
| `no_l5_safe_state_dwell` | 0.9917 / 0.9917 | 0.8264 / **0.8264** / 4.5 s (intervention chatter) |

---

## Part 2: Physics Math Behind the Detector

Source files: `models/InductionMotorDigitalTwin18kW.mo`, `twin/state_estimator.py`, `server/twin_pipeline.py`, and `cybersecurity/digital_twin_detector.py`.

### 2.1 Two-Node Lumped Thermal Observer (`ThermalStateEstimator`)

Let $T_w$ be the lumped winding temperature ($C_w = 15{,}000\;\text{J/K}$), $T_f$ the frame temperature ($C_f = 35{,}000\;\text{J/K}$), $R_{wf} = 0.010\;\text{K/W}$ the winding-to-frame thermal resistance, and $R_{fa} = 0.0296652\;\text{K/W}$ the nominal frame-to-ambient thermal resistance.

At control cycle $k$ with step $\Delta t$, total observed power dissipation is partitioned using nominal copper-loss fraction $f_w = 0.644$:

$$P_{\text{loss,obs}}^{(k)} = \max\!\left(0,\; P_{\text{elec}}^{(k)} - P_{\text{shaft}}^{(k)}\right)$$

$$P_w^{(k)} = f_w\, P_{\text{loss,obs}}^{(k)}, \qquad P_f^{(k)} = (1 - f_w)\, P_{\text{loss,obs}}^{(k)}$$

Effective frame-to-ambient thermal resistance depends on commanded cooling flow $u_{\text{cool}} \in [0, 1]$ and estimated cooling effectiveness $\hat{\eta}_{\text{cool}} \in [0.05, 1]$:

$$R_{fa,\text{act}}^{(k)} = \frac{R_{fa}}{\max\!\left(0.05,\; c_0 + c_1\, u_{\text{cool}}^{(k-1)}\right)\,\hat{\eta}_{\text{cool}}^{(k-1)}}$$

Conductive/convective heat transfers are:

$$q_{wf}^{(k)} = \frac{\hat{T}_w^{(k-1)} - \hat{T}_f^{(k-1)}}{R_{wf}}, \qquad q_{fa}^{(k)} = \frac{\hat{T}_f^{(k-1)} - T_{\text{amb}}^{(k)}}{R_{fa,\text{act}}^{(k)}}$$

Forward Euler prediction and observable-only frame innovation/correction (correction gain $K_f = 0.35$):

$$\tilde{T}_w^{(k)} = \hat{T}_w^{(k-1)} + \frac{P_w^{(k)} - q_{wf}^{(k)}}{C_w}\,\Delta t, \qquad \tilde{T}_f^{(k)} = \hat{T}_f^{(k-1)} + \frac{P_f^{(k)} + q_{wf}^{(k)} - q_{fa}^{(k)}}{C_f}\,\Delta t$$

$$r_{\text{frame}}^{(k)} = T_{f,\text{meas}}^{(k)} - \tilde{T}_f^{(k)}, \qquad \hat{T}_f^{(k)} = \tilde{T}_f^{(k)} + K_f\, r_{\text{frame}}^{(k)}, \qquad \hat{T}_w^{(k)} = \tilde{T}_w^{(k)}$$

The winding estimate $\hat{T}_w^{(k)}$ is deliberately **open-loop with respect to $T_{\text{sensor}}^{(k)}$** so temperature-sensor spoofing cannot poison the observer state.

### 2.2 Physics-Informed Residual Channels (`CyberPhysicalDetector`)

Define $\mathrm{clip}(x) = \min(1, \max(0, x))$ and alert threshold $\theta_{\text{alert}} = 0.70$. Using previous command $u^{(k-1)} = (u_\omega, u_\tau, u_{\text{cool}})$ and motor ratings ($P_{\text{rated}} = 18{,}500\;\text{W}$, $\eta_{\text{rated}} = 0.9049$, $I_{\text{rated}} = 32.85\;\text{A}$, $n_{\text{rated}} = 1462.5\;\text{rpm}$):

1. **Speed–Command Consistency** ($\tau_\omega = 0.10\;\text{pu}$):
   $$r_\omega^{(k)} = \frac{\left|n_{\text{meas}}^{(k)} - n_{\text{rated}}\,u_\omega^{(k-1)}\right|}{n_{\text{rated}}}, \qquad s_\omega^{(k)} = \mathrm{clip}\!\left(\frac{r_\omega^{(k)}}{\tau_\omega}\right)$$

2. **Thermal Observer & Frame Residuals** ($\tau_T = 10.0\;^\circ\text{C}$, $\tau_f = 5.0\;^\circ\text{C}$):
   $$r_T^{(k)} = \left|T_{\text{sensor}}^{(k)} - \hat{T}_w^{(k)}\right|, \qquad s_T^{(k)} = \mathrm{clip}\!\left(\frac{r_T^{(k)}}{\tau_T}\right), \qquad s_f^{(k)} = \mathrm{clip}\!\left(\frac{\left|r_{\text{frame}}^{(k)}\right|}{\tau_f}\right)$$

3. **First-Law Power-Balance Invariant** ($\tau_P = 0.50\;\text{pu}$):  
   Model-expected losses combine $I^2 R$ copper losses and speed-dependent core/friction losses:
   $$\hat{P}_{\text{loss}}^{(k)} = P_{\text{rated}}\!\left(\frac{1}{\eta_{\text{rated}}} - 1\right)\!\left[f_w\!\left(\frac{I_{\text{rms}}^{(k)}}{I_{\text{rated}}}\right)^2 + (1 - f_w)\!\left(\frac{|n_{\text{meas}}^{(k)}|}{n_{\text{rated}}}\right)^2\right]$$
   $$r_P^{(k)} = \frac{\left|P_{\text{loss,obs}}^{(k)} - \hat{P}_{\text{loss}}^{(k)}\right|}{\hat{P}_{\text{loss}}^{(k)}}, \qquad s_P^{(k)} = \lambda_{\text{safe}}\;\mathrm{clip}\!\left(\frac{r_P^{(k)}}{\tau_P}\right)$$
   where $\lambda_{\text{safe}} = 0.2$ during a `safe_state` intervention (damping only the command-dependent power expectation while preserving $s_\omega^{(k)}$).

4. **Thermal-Inertia Sensor-Jump Gate** ($\dot{T}_{\max} = 2.0\;^\circ\text{C/s}$):  
   Winding heat capacity $C_w$ bounds physical $\frac{dT_w}{dt}$. An unphysical instantaneous jump satisfies:
   $$\Delta_{\text{unexp}}^{(k)} = \left|\left(T_{\text{sensor}}^{(k)} - T_{\text{sensor}}^{(k-1)}\right) - \left(\hat{T}_w^{(k)} - \hat{T}_w^{(k-1)}\right)\right|, \qquad s_{\text{jump}}^{(k)} = \mathrm{clip}\!\left(\frac{\Delta_{\text{unexp}}^{(k)}}{\dot{T}_{\max}\,\Delta t}\right)$$
   When $s_{\text{jump}}^{(k)} \ge \theta_{\text{alert}}$, the step score latches at $1.0$ until $r_T^{(k)} < 0.5\tau_T$.

5. **Current-Gated Sustained-Ramp Evidence** ($W = 8$, $\delta = 0.008\;\text{pu}$, $\rho = 0.85$, $\gamma = 0.02\;\text{pu}$, $P_{\text{ramp}} = 3$):  
   Over window $W$ with $i_{\text{pu}}^{(k)} = I_{\text{rms}}^{(k)} / I_{\text{rated}}$ and $s_{\text{phys}}^{(k)} = \max(s_T^{(k)}, s_f^{(k)})$:
   $$\Delta r_\omega = r_\omega^{(k)} - r_\omega^{(k-W)}, \qquad \rho_+ = \frac{1}{W}\sum_{j=k-W+1}^{k}\mathbb{I}\!\left(r_\omega^{(j)} > r_\omega^{(j-1)}\right), \qquad \Delta i = \left|i_{\text{pu}}^{(k)} - i_{\text{pu}}^{(k-W)}\right|$$
   $$\text{ramp\_active}^{(k)} = \left(\Delta r_\omega \ge \delta\right) \land \left(\rho_+ \ge \rho\right) \land \left(\Delta i \le \gamma\right) \land \left(s_{\text{phys}}^{(k)} < 0.5\theta_{\text{alert}}\right)$$
   $s_{\text{ramp}}^{(k)} = 1$ after $P_{\text{ramp}}$ consecutive active windows (history frozen during `safe_state`). Requiring $\Delta i \le \gamma$ ensures real mechanical load steps (where current shifts with speed) stay attributed to physical overload.

6. **Temporal Attestation (Replay vs. Frozen Telemetry)**:  
   Let $\phi^{(k)}$ be the 6-decimal rounded tuple of observable channels and $t^{(k)}$ the telemetry timestamp. Cyber replay fires (`s_replay = 1`) only if $\phi^{(k)} = \phi^{(j)}$ for a prior frame $j$ and either $t^{(k)} \le t^{(j)} + 10^{-9}$ or the repeat is non-consecutive. Advancing timestamps with identical frames ($t^{(k)} > t^{(k-1)}$) are isolated as physical `frozen_telemetry`.

### 2.3 Bounded, Drainable & Attribution-Aware CUSUM

With instantaneous combined evidence $e^{(k)} = \max(s_\omega^{(k)}, s_T^{(k)}, s_f^{(k)}, s_P^{(k)}, s_{\text{net}}^{(k)}, s_{\text{replay}}^{(k)}, s_{\text{ramp}}^{(k)})$, drift $\kappa = 0.20$, and cap $S_{\max} = 1.0$:

$$S^{(k)} = \begin{cases}
\max\!\left(0,\; S^{(k-1)} - \kappa\right) & \text{if replay or frozen telemetry} \\[4pt]
\max\!\left(0,\; S^{(k-1)} - \max(\kappa,\, 0.5 S_{\max})\right) & \text{if } e^{(k)} < 0.5\theta_{\text{alert}} \\[4pt]
\min\!\left(S_{\max},\; \max\!\left(0,\; S^{(k-1)} + e^{(k)} - \kappa\right)\right) & \text{otherwise}
\end{cases}$$

$$s_{\text{cusum}}^{(k)} = \frac{S^{(k)}}{S_{\max}}, \qquad \text{risk}^{(k)} = \mathrm{clip}\!\left(\max\!\left(e^{(k)}, s_{\text{cusum}}^{(k)}\right) + 0.10\,\mathbb{I}(\text{persistent\_alert}^{(k)})\right)$$

Final cyber-versus-physical attribution prevents accumulated drift from mislabelling physical faults:

$$s_{\text{cyber,sig}}^{(k)} = \max\!\left(s_{\text{net}}^{(k)},\; s_{\text{replay}}^{(k)},\; s_P^{(k)},\; s_{\text{jump}}^{(k)},\; s_{\text{ramp}}^{(k)},\; \mathbb{I}\!\left(s_T^{(k)} < 0.5\right) s_\omega^{(k)}\right)$$

$$s_{\text{cyber,eff}}^{(k)} = \max\!\left(s_{\text{cyber,sig}}^{(k)},\; \mathbb{I}\!\left(s_{\text{phys}}^{(k)} < 0.5\theta_{\text{alert}}\right) s_{\text{cusum}}^{(k)}\right)$$

$$\text{diagnosis}^{(k)} = \begin{cases}
\texttt{"cyber"} & \text{if } s_{\text{cyber,eff}}^{(k)} \ge \theta_{\text{alert}} \land s_{\text{cyber,eff}}^{(k)} \ge s_{\text{phys}}^{(k)} \\
\texttt{"physical"} & \text{else if } s_{\text{phys}}^{(k)} \ge \theta_{\text{alert}} \\
\texttt{"suspect"} & \text{else if } e^{(k)} \ge 0.5\theta_{\text{alert}} \\
\texttt{"none"} & \text{otherwise}
\end{cases}$$
