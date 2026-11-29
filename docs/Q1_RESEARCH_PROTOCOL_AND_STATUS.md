# Q1 research direction: literature synthesis, proposed protocol, and live status

**Date:** 2026-11-29  
**Status:** iteration 2 complete (gradual-manipulation ramp channel + safe-state dwell); Q1 evidence still incomplete  
**Repository:** `Cyber-Range` (local induction-motor digital twin + cyber campaign)  
**Purpose:** Turn the already-measured improvements into a defensible Q1-style research contribution, with an explicit record of what is done and the numbered work still in progress.

> Scope note: this is a simulation/testbed study of a 18 kW induction-motor digital twin. It does **not** claim hardware validation or deployment on real PLCs/VFDs. Ground truth is used only in offline scoring; it is not exposed by `/health` or the WebSocket state.

---

## 1. What is done right now

### 1.1 Measured baseline (before protocol changes)

Baseline captured in `results/cybersecurity/20261128T191739Z/baseline_before_changes.txt`:

| Scenario (detection-only) | Recall | False-positive rate | False-positive samples | Detection latency |
|---|---:|---:|---:|---:|
| Normal | 0.000 | 0.000 | 0 | — |
| Command tampering | 0.983 | 0.496 | 60 | 2 ticks |
| Sensor spoofing | **0.000** | 0.496 | 60 | — |
| False-data injection | 0.992 | 0.496 | 60 | 1 tick |
| Gradual manipulation | 0.783 | 0.496 | 60 | 26 ticks |
| Replay | 0.983 | 0.496 | 60 | 2 ticks |

Physical-fault-only runs produced 5 cyber-labelled samples each; a slow residual drift could override a physical explanation. In the prevention arm, a correctly rejected command was scored as a detector miss because no plant effect remained to detect.

### 1.2 Implemented and validated improvements

All **94** tests pass (`python -m pytest -q -p no:cacheprovider`). Full matched campaign: 81 runs = 27 scenarios × 3 modes, saved in `results/cybersecurity/20261128T191739Z/`. A focused ramp/dwell ablation is saved in `results/cybersecurity/20261128T192115Z_ramp_ablation/`.

Key final numbers (`comparison.csv`):

| Scenario | Det. recall | Det. FPR | Det. post-attack | Det. latency | Prev. recall | Prev. mitigation | Prev. latency |
|---|---:|---:|---:|---:|---:|---:|---:|
| Unauthorized command | 0.983 | 0.008 | 1 | 1.0 s | **1.000** | **1.000** | 0.0 s |
| Command tampering | 0.983 | 0.008 | 1 | 1.0 s | **1.000** | **1.000** | 0.0 s |
| Sensor spoofing | **0.992** | **0.000** | 0 | 0.5 s | 0.992 | 0.992 | 0.5 s |
| Replay | 0.983 | 0.000 | 0 | 1.0 s | **1.000** | **1.000** | 0.0 s |
| False-data injection | 0.992 | 0.000 | 0 | 0.5 s | 0.992 | 0.992 | 0.5 s |
| **Gradual manipulation** | **0.933** | **0.000** | **0** | **4.0 s** | **0.825** | **0.933** | **4.0 s** |

Detection-only ROC/PR AUC is ≥ 0.991 for every scenario; gradual manipulation is 0.995/0.995. Aggregate detection-only recall is 0.978 (was 0.947 before iteration 2), with mean FPR unchanged at 0.0028.

Negative controls: **45 attack-free runs (normal + all 14 physical-fault scenarios × 3 modes) have FPR 0 and `physical_fault_misclassification_rate` 0.** In the 18 combined attack+physical-fault runs, two detection-only runs show 0.008 (one boundary sample each); prevention mode is 0.000 everywhere. See §1.3 and the campaign report for the explanation.

Code/config changed: `cybersecurity/digital_twin_detector.py`, `cybersecurity/metrics.py`, `analysis/cybersecurity_metrics.py`, `experiments/experiment_runner.py`, `experiments/run_cyber_campaign.py`, `experiments/run_ramp_ablation.py`, `server/twin_pipeline.py`, `server/live_server.py`, `config/twin_config.yaml`, tests, and `docs/threat-model.md`. The generated FMU is gitignored; the user's `README.md` and `scripts/` work were not overwritten.

### 1.3 Iteration 2: the gradual-manipulation fix

Iteration 1 left gradual manipulation as the weakest case (detection-only recall 0.750, latency 15 s, prevention mitigation 0.725). Two changes close most of that gap:

1. **Sustained-speed-ramp channel (Layer 3b).** A gradual false-data injection moves reported speed almost monotonically while measured current stays near its pre-attack value. A real load step moves both. The channel requires an 8-cycle residual increase ≥ 0.008 pu, ≥ 85 % positive differences, current change ≤ 0.02 pu, persistence for 3 windows, and no competing physical evidence. The current gate is what keeps `sudden_overload` on the physical channel.
2. **Safe-state minimum dwell (Layer 5).** The safe-state command changes the speed reference, which can briefly clear the detector and make the response chatter. An 8-cycle dwell holds the response through the intervention transient. It is a response timer, not a new detection.

Measured effect (matched ablation, `20261128T192115Z_ramp_ablation/ablation.csv`):

| Case | Full | No ramp | No dwell | No ramp + no dwell |
|---|---:|---:|---:|---:|
| Gradual, detection recall | **0.933** | 0.750 | — | — |
| Gradual, detection latency | **4.0 s** | 15.0 s | — | — |
| Gradual, prevention mitigation | **0.933** | 0.750 | 0.800 | 0.725 |
| Normal FPR | 0.000 | 0.000 | — | — |
| Sudden-overload FPR | 0.000 | 0.000 | — | — |

The no-ramp variant reproduces the iteration-1 gradual result exactly, which attributes the recall/latency gain to the ramp channel. The no-dwell variant keeps detection but loses mitigation, which attributes the response gain to the dwell.

Known boundary effect: the detector evaluates the command from the previous cycle, so the last malicious command is still under evaluation on the first cycle after a command-path attack window closes. That produces one conservative post-attack alarm in each command-only detection-only run, and one overlapping sample in two combined detection-only runs. It is reported rather than relabelled; prevention mode removes it.

### 1.4 Internet/search status

`websearch` returned **HTTP 402**, so the literature pass used direct `export.arxiv.org` API queries instead. Queries covered: CPS attack detection, digital-twin security, physics-informed anomaly detection, replay detection, false-data injection, systematic reviews, and game/resilience framing. The retrieved abstracts and metadata are summarized below. **Full PDFs are not yet read** — that is an explicit next step.

---

## 2. Literature shortlist and analysis

| # | Paper | Venue/status | Core idea | What we take | Limitation for this project | Our adaptation |
|---:|---|---|---|---|---|---|
| 1 | Pasqualetti, Dörfler & Bullo, *Attack Detection and Identification in Cyber-Physical Systems — Parts I/II* ([arXiv:1202.6144](https://arxiv.org/abs/1202.6144), [arXiv:1202.6049](https://arxiv.org/abs/1202.6049)) | IEEE TAC, 2013 | Linear descriptor model; attacks as unknown inputs; detectable/identifiable attack conditions and monitor design | Formal separation of **attack vs fault**, monitor design, fundamental limitations | Assumes mostly LTI dynamics and an omniscient adversary; our FMU is nonlinear thermal/electromechanical | Keep the *separation principle* but instantiate it with a nonlinear FMU residual and a first-law invariant |
| 2 | Huang, Poskitt & Shar, *Security Modelling for CPS: A Systematic Literature Review* ([arXiv:2404.07527](https://arxiv.org/abs/2404.07527)) | ACM TCPS 10(2), Art. 20, 2026; DOI 10.1145/3776549 | Reviews 449 papers; finds models often too simplistic for dynamic, multi-layer, multi-path attacks | Need **multi-layer** evidence, not one detector | Review-level; does not prescribe our exact monitor | Motivates our layered protocol (command / timing / twin / physics / response) |
| 3 | Yoong et al., *Towards Systematically Deriving Defence Mechanisms from Functional Requirements of CPS* ([arXiv:2007.03651](https://arxiv.org/abs/2007.03651)) | ACM CPSS 2020; DOI 10.1145/3384941.3409589 | Derive invariants from design requirements before deployment; decision-tree checkers detected attacks with no FPs in a water testbed | **Invariants before data**, avoiding logs that miss possible behaviours | Abstract-level example; no actuator response or sequential drift handling | Derive a thermal power-balance invariant from the FMU equations and use it as one evidence channel, not the only one |
| 4 | Zhao et al., *Replay Attack Detection Based on Parity Space Method for CPS* ([arXiv:2306.02020](https://arxiv.org/abs/2306.02020)) | Preprint, 2023 | Parity-space residuals distinguish replay from faults; passive and active designs | Replay must be separated from physical faults; residual geometry matters | Needs model/parity-matrix design; our current replay signal is timestamp freshness | Add a parity-space comparator later; for now use timestamp attestation + twin residual and explicitly classify advancing-time identical frames as `frozen_telemetry`, not cyber replay |
| 5 | Das, Ghosh & Chatterjee, *Algorithmic detection of false data injection attacks in CPS* ([arXiv:2511.18588](https://arxiv.org/abs/2511.18588)) | Preprint, 2025 | AD-CPS: honest states concentrate near weighted empirical mean; non-asymptotic FP/FN guarantees; compared with optimal CUSUM | Keep CUSUM but make it **bounded and drainable** | Stochastic LTI assumption; intermittent 2-step honest attackers | Our clamp/decay/hysteresis CUSUM is the nonlinear analogue; next step is to benchmark against an optimal-CUSUM baseline |
| 6 | Chamanbaz, Dabbene & Bouffanais, *A Physics-Based Attack Detection Technique... MPC Co-Design* ([arXiv:1910.03162](https://arxiv.org/abs/1910.03162)) | IEEE ANZCC 2019; DOI 10.1109/ANZCC47194.2019.8945588 | MPC reference-trajectory residual + nonparametric CUSUM for FDI on input/measurement channels | **Command-conditioned expectation** is essential | Coupled-tank case; reference trajectory must be designed | Our physics expectation depends on the commanded safe state; we damp only the command-dependent part during intervention |
| 7 | Soni, Lange-Hegermann & Windmann, *Physics-Informed Diffusion Models for Unsupervised Anomaly Detection* ([arXiv:2508.11528](https://arxiv.org/abs/2508.11528)) | Preprint, 2025 | Weighted physics-informed loss improves diffusion-based anomaly detection F1 | Physics information improves ranking; use continuous scores (ROC/PR AUC) | Learned model needs training data; less interpretable than analytic invariants | We use analytic physics + twin residual and report ROC/PR AUC so calibration can be judged without relabelling |
| 8 | Kampourakis, Gkioulos & Katsikas, *Digital Twin Degradation: Detecting Cyber Physical Attacks via Temporal Inconsistencies* ([arXiv:2608.16159](https://arxiv.org/abs/2608.16159)) | Preprint, 2026 | Multi-horizon residual features + sequential change detection; up to 98% reliability, <2% FAR on ICS data | Treat **temporal inconsistency** as a signal, even when the twin view degrades | Needs trained density model; no command-boundary decision | Our timestamp/frozen-frame logic and persistent-risk CUSUM implement a lightweight version; add multi-horizon features later |
| 9 | Kreso et al., *Information-Theoretic Digital Twins for Stealthy Attack Detection in ICS* ([arXiv:2603.01621](https://arxiv.org/abs/2603.01621)) | Preprint, 2026 | N4SID + Kalman residual distribution shift via closed-form KL; 600× faster than transformer baseline | Analytical residual scoring is edge-feasible; use distribution shift, not only magnitude | SWaT/WADI; linear identification | Future comparator: replace our scalar residual with a KL residual channel and compare F1/latency |
| 10 | Kekatos et al., *RESILAGENT: Three-Pillar Architecture for Cyber-Physical Resilience* ([arXiv:2611.21480](https://arxiv.org/abs/2611.21480)) | IEEE CSR 2026 | Closed **Detect–Simulate–Decide–Sign** loop with tamper-evident evidence | Response and audit belong in the protocol, not outside it | Concept architecture, not a detector | Our signed command → policy → audit → safe-state path is the local instantiation; add tamper-evident hash chaining later |

Supporting application papers also consulted: *TwinPot* ([arXiv:2310.12880](https://arxiv.org/abs/2310.12880)), *Cyber-Twin* ([arXiv:2401.14005](https://arxiv.org/abs/2401.14005)), and *Digital Twin-Empowered Smart Attack Detection for 6G EoT* ([arXiv:2310.03554](https://arxiv.org/abs/2310.03554)). They support digital-twin-based detection generally but are network seaport/VANET/IoT settings, not our motor-control physics.

---

## 3. Concepts brought together

The literature converges on six ideas we can combine:

1. **Invariants from system structure, not only from logs** (Yoong; Pasqualetti). → first-law power balance + rate bounds from the FMU.
2. **Residual-based monitoring with sequential accumulation** (Pasqualetti; Chamanbaz; Das). → twin residual plus bounded CUSUM.
3. **Replay/fault disambiguation** (Zhao; Kampourakis). → timestamp freshness, duplicate detection, and frozen-telemetry separation.
4. **Physical information improves detection quality** (Soni; Kreso). → physics channel and continuous risk scoring for ROC/PR AUC.
5. **Detection must be coupled to response and evidence** (Kekatos; Huang). → command-boundary rejection, safe state, audit, and mitigation metrics.
6. **Temporal inconsistency can be more informative than a single-cycle residual** (Kampourakis; Das). → a sustained-ramp channel, but gated by a physical-excitation check so a real load step is not relabelled as cyber.

The research gap we can claim: *a single protocol that (a) uses command-conditioned nonlinear twin/physics invariants, (b) separates replay from frozen telemetry, (c) prevents CUSUM from relabelling physical faults, (d) scores prevention as detection at the command boundary, (e) uses current-gated sustained-ramp evidence for slow manipulation, and (f) evaluates with matched attack/fault negative controls and additive ranking/latency/mitigation metrics.* To our knowledge from this shortlist, no one paper combines all six.

---

## 4. Our proposed protocol: **PG-EAR**

**PG-EAR = Physics-Grounded Evidence, Attribution and Response.**

It is a local, deterministic, model-based layered protocol for safe simulation/testbed CPS. It does not require attack-labelled training data.

### Layer 0 — Command trust boundary

- Signed `ControlCommand` envelope.
- `CommandSecurityPolicy` validates speed/torque/sequence before the FMU sees the command.
- Rejection is an append-only audit event **and a detection event at the command boundary**.
- Ground truth never enters the live state API.

### Layer 1 — Temporal attestation

- Monotonic `timestamp_s`.
- Replay evidence only when the timestamp is non-advancing or out of order.
- Identical frames with advancing timestamps → `frozen_telemetry`, a physical symptom, **not** cyber replay.
- This is the explicit fix for the baseline replay/freeze confusion.

### Layer 2 — Twin residual

- FMU state estimate vs observed telemetry.
- Residual normalized by channel scale and converted to evidence.
- Produces the continuous `risk_score` used for ROC AUC / PR AUC.

### Layer 3 — Analytic physics invariant

- First-law check: `P_in − P_out − dE/dt ≈ 0`, plus thermal-rate and speed-consistency bounds.
- The expectation is **command-conditioned**: a safe-state command changes the expected power balance.
- Implausible one-step temperature jumps → cyber `sensor_step_injection`; slow bias/drift → physical.

### Layer 3b — Sustained-ramp evidence

A slow false-data injection can stay inside the instantaneous residual tolerance for many cycles. The ramp channel scores the *shape* of the residual instead:

```text
ramp_active =  Δresidual over W cycles ≥ δ
            AND fraction of positive differences ≥ ρ
            AND |Δcurrent| over W cycles ≤ γ
            AND physical_score < 0.5 · alert_threshold
ramp_score  = 1 if ramp_active persists for P cycles, else 0
```

with `W = 8`, `δ = 0.008 pu`, `ρ = 0.85`, `γ = 0.02 pu`, `P = 3`. The current gate `γ` is the physical-excitation test: a real load step changes speed *and* current, so it stays on the physical channel. A telemetry-only ramp changes speed while current stays put, so it is cyber.

### Layer 4 — Attribution-aware sequential change detection

Let `e_t` be raw cyber evidence from Layers 0–3 and `S_t` the accumulated score:

```text
S_t = clamp( max(0, S_{t-1} + e_t − κ), 0, S_max )
drain faster when e_t < 0.5 κ
alert ON when S_t ≥ H_on, OFF when S_t ≤ H_off
diagnosis = cyber only if (S_t ≥ H_on) AND at least one active cyber channel
```

- `κ`: drift allowance; `S_max`: cap; `H_on/H_off`: hysteresis.
- CUSUM is never fed by replayed/stale frames.
- Physical evidence suppresses a cyber label from CUSUM alone.

### Layer 5 — Safe-state response

- On confirmed cyber risk: reject command or apply `safety_controller` / `safe_state`.
- Hold the safe state for a minimum dwell (8 cycles) so the intervention transient cannot make the response chatter.
- Under safe state, damp **only the command-dependent physics expectation**.
- Do **not** damp speed/temperature mismatch evidence, otherwise the detector oscillates and the intervention keeps switching off.

### Layer 6 — Evaluation contract (additive metrics)

Keep old keys for compatibility. Add:

- `roc_auc`, `pr_auc` from continuous risk.
- `detection_latency_s` bounded by episode end.
- `post_attack_false_alarms`, `false_alarms_per_hour`.
- `attack_mitigation_rate` alongside `attack_success_rate`.
- `physical_fault_misclassification_rate` on attack-free controls only.
- `detection_precision_applicable` so precision/F1 are not read on label-free controls.

### 4.1 How PG-EAR explains the measured gains

| PG-EAR component | Baseline problem | Observed improvement |
|---|---|---|
| L1 temporal attestation | Replay/freeze confused; spoofing recall 0 | Spoofing recall 0 → 0.992; FPR 0.496 → 0 |
| L3 physics + attribution guard | Slow residual drift labelled physical faults as cyber | Physical misclassification 5/case → 0 |
| L4 clamped/drained CUSUM | 60 post-attack false alarms per case | 0–1 post-attack alarms |
| L0 command-boundary detection | Blocked command scored as detector miss | Command prevention recall 0 → 1.000 |
| L5 safe-state damping | Intervention oscillation risk | Mitigation 0.992 for FDI/spoofing |
| L3b current-gated ramp | Slow manipulation invisible per cycle | Gradual recall 0.750 → 0.933; latency 15 s → 4 s |
| L5 minimum dwell | Response chattered after the intervention | Gradual mitigation 0.800 → 0.933 |
| L6 metrics | Attack success alone hid prevention quality | ROC/PR AUC, latency, mitigation now visible |

---

## 5. Q1 positioning

### Research questions

- **RQ1:** Does PG-EAR reduce post-attack false alarms without reducing recall compared with a tuned single-channel CUSUM detector?
- **RQ2:** Can attribution-aware CUSUM keep physical-fault-only runs cyber-negative under model mismatch?
- **RQ3:** Does command-conditioned safe-state damping reduce unsafe-temperature duration while preserving detection continuity?
- **RQ4:** Does mitigation-aware scoring change protocol ranking compared with `attack_success_rate` alone?

### Hypotheses (current evidence)

- **H1:** FPR ≤ 0.01 and recall ≥ 0.98 for replay, spoofing and FDI/replay prevention — supported in detection-only; prevention recall is 0.992–1.000.
- **H2:** physical misclassification = 0 across all attack-free fault controls — supported (45/45 runs); two combined detection-only runs show one boundary sample each, explained in §1.3.
- **H3:** command/replay mitigation = 1.000 — supported.
- **H4:** gradual manipulation is no longer the dominant weakness (recall 0.933 detection-only, 0.825 prevention, latency 4 s), but prevention recall remains the lowest of the six scenarios and needs a stronger response policy.

### Claim we can defend today

> On a nonlinear FMU induction-motor testbed, a layered physics-grounded evidence and response protocol reduced attack-case false positive rate from 0.496 to 0.000–0.008, recovered spoofing detection from 0.000 to 0.992 recall, reduced post-attack false alarms from 60 per attack case to at most one boundary sample, kept every attack-free physical-fault run cyber-negative, improved gradual-manipulation detection from 0.750/15 s to 0.933/4 s with a matched ablation, and made successful prevention score as detection at the command boundary.

### Claim we **cannot** make yet

- No hardware/PLC validation.
- No confidence intervals, multi-seed sweep, or significance tests.
- No comparison against implemented parity-space, KL-divergence/IT-DT, or diffusion-model baselines.
- The ramp gate is calibrated on this FMU; cross-machine generalization is untested.
- Full papers not yet read; abstract-level synthesis only.

### Candidate venues (Q1 / strong)

- IEEE Transactions on Industrial Informatics — applied CPS security + digital twin.
- IEEE Transactions on Information Forensics and Security — attack detection/scoring.
- IEEE Transactions on Automatic Control / Automatica — theory-heavy; would need formal guarantees.
- ACM Transactions on Cyber-Physical Systems — modelling/validation fit.
- Reliability Engineering & System Safety — safety/response/metrics fit.

---

## 6. One-by-one status and next steps

| # | Step | Status | What is happening / next action |
|---:|---|---|---|
| 1 | Generate missing FMU locally and capture real baseline | **DONE** | `scripts/export_induction_fmu.py` via `/usr/bin/omc`; baseline saved in campaign folder |
| 2 | Fix detector: step score, replay separation, CUSUM drain/clamp, attribution guard | **DONE** | Implemented in `cybersecurity/digital_twin_detector.py`; config in `config/twin_config.yaml` |
| 3 | Add safe-state response with command-dependent damping only | **DONE** | Speed evidence preserved; no intervention oscillation in campaign |
| 4 | Add command-boundary detection and additive metrics | **DONE** | `attack_mitigation_rate`, ROC/PR AUC, latency, false alarms/hour, applicability flags |
| 5 | Run full 81-run matched campaign and write report | **DONE** | Iteration 2 campaign: `results/cybersecurity/20261128T191739Z/IMPROVEMENT_REPORT.md` |
| 6 | Run full test suite | **DONE** | 94 passed, 1 deprecation warning |
| 7 | Internet literature search despite websearch 402 | **DONE** | Direct arXiv API queries; shortlist above from abstracts |
| 8 | Write this living status/protocol document | **DONE (this file)** | `docs/Q1_RESEARCH_PROTOCOL_AND_STATUS.md` |
| 9 | Read full PDFs of shortlisted papers and verify venues/DOIs | **IN PROGRESS / NEXT** | Download/read 1–3, 2, 4, 5, 8, 9 first; build an exact comparison table |
| 10 | Implement baseline comparators | **NEXT** | (a) tuned single-channel CUSUM, (b) parity-space replay detector, (c) KL-residual IT-DT analogue |
| 11 | Leave-one-channel-out ablation of PG-EAR | **PARTIAL** | Ramp/dwell ablation done (`20261128T192115Z_ramp_ablation`); L0/L1/L3/L4 still to remove one at a time |
| 12 | Improve gradual manipulation | **DONE** | Ramp channel + dwell: detection 0.750 → 0.933, latency 15 s → 4 s, prevention mitigation 0.725 → 0.933 |
| 13 | Multi-seed/statistical evaluation | **NEXT** | Vary noise/load seeds; report mean ± CI, paired tests, sensitivity plot |
| 14 | Formal invariant derivation | **NEXT** | Derive power-balance and thermal-rate bounds from the FMU equations; state assumptions explicitly |
| 15 | Threats-to-validity and reproducibility package | **NEXT** | Freeze env, seeds, CLI commands, data dictionary, audit schema, README section |
| 16 | Draft paper | **NEXT** | Intro → related work → protocol → testbed → results/ablation → limitations → conclusion |
| 17 | Evidence-aligned labelling sensitivity analysis | **NEXT** | Quantify the one-cycle command-path boundary tail; report both conservative and evidence-aligned recall/latency; do not silently change the primary metric |
| 18 | Commit | **NOT STARTED — ask first** | Working tree contains user's uncommitted `README.md` and `scripts/` work |

### Immediate next action I am doing

Step 9: read the full shortlisted papers, confirm exact method details and venue metadata, then turn Section 2 from abstract-level notes into a verified related-work table. In parallel, Step 10/11 give the fairest Q1-style evidence: PG-EAR vs explicit baselines, plus leave-one-channel-out ablations showing which layer produces each gain.

---

## 7. Files and artifacts referenced

- Current campaign (iteration 2): `results/cybersecurity/20261128T191739Z/`
- Readable result summary: `results/cybersecurity/20261128T191739Z/IMPROVEMENT_REPORT.md`
- Measured baseline: `results/cybersecurity/20261128T191739Z/baseline_before_changes.txt`
- Machine comparison: `results/cybersecurity/20261128T191739Z/comparison.csv`
- Full campaign config/results: `results/cybersecurity/20261128T191739Z/campaign.json`
- Ramp/dwell ablation: `results/cybersecurity/20261128T192115Z_ramp_ablation/ablation.csv`
- Previous iteration (for before/after): `results/cybersecurity/20261128T182045Z/`
- Protocol implementation: `cybersecurity/digital_twin_detector.py`
- Metrics contract: `cybersecurity/metrics.py`, `analysis/cybersecurity_metrics.py`
- Detector knobs: `config/twin_config.yaml`
- Threat model: `docs/threat-model.md`
