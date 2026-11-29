# Learning Cyber-Range end to end

This is a study guide for the repository as it exists today. It is not a
feature spec. The goal is simple: after working through it you should be able to
trace **one simulation tick** from the FMU to a scored result, explain why every
number exists, and predict what a code change will do to the metrics.

---

## 1. The whole project in one sentence

> A simulated motor (FMU) is driven by a controller through a security boundary;
> a physics-informed twin watches the telemetry, decides "is this cyber or
> physical?", and optionally replaces the command with a safe state; the
> experiment runner repeats that under three security modes so the difference can
> be measured.

Everything else is detail hanging off that sentence.

---

## 2. The six layers (learn them in this order)

| # | Layer | The question it answers | Start here |
|---|---|---|---|
| 0 | **Physics** | What is the motor doing right now? | `simulation/fmu_runtime.py`, `plant/simulated/fmu_plant.py`, `models/` |
| 1 | **Twin** | What can't we measure, and what happens in 30–60 s? | `twin/state_estimator.py`, `twin/predictor.py`, `twin/fault_detector.py`, `twin/fault_severity.py` |
| 2 | **Control** | What command should we send? | `control/constrained_adaptive_controller.py` |
| 3 | **Cyber** | Is the gap between command and physics explainable? | `cybersecurity/digital_twin_detector.py` |
| 4 | **Trust + response** | Do we accept this command/frame, and what do we do if not? | `communication/security.py`, `communication/audit.py` |
| 5 | **Orchestration + scoring** | How do we run it fairly and turn it into numbers? | `server/twin_pipeline.py`, `experiments/experiment_runner.py`, `analysis/cybersecurity_metrics.py` |

Do not start with `server/live_server.py` or `ui/app.py`. They are plumbing
around the loop; read them last.

---

## 3. The golden path: one tick, in order

Follow this with a debugger or print statements. File and symbol names are real.

1. **`FMUPlant.read_state()`** — `plant/simulated/fmu_plant.py`
   Pulls typed outputs out of the FMU and wraps them as a `PlantState`.
   `.as_measurement()` gives the observable dict the twin is allowed to see.
2. **Attack injection** — `experiments/experiment_runner.py` (~line 278)
   `attack_measurement(...)` may alter the observable frame. The FMU's hidden
   truth is *not* modified.
3. **Telemetry policy** — `communication/security.py::StateSecurityPolicy.validate`
   In prevention mode, a rejected frame is replaced by `last_accepted_measurement`
   and audited. In the other modes the attacked frame passes through.
4. **`TwinPipeline.tick(...)`** — `server/twin_pipeline.py`
   a. `adapt_measurement` / `twin_measurement` — unit and channel adaptation.
   b. `StateEstimator.update` — estimated winding temperature and thermal state.
   c. `FaultDetector.detect` → `estimate_fault_severity` — physical diagnosis
      (bias, freeze, cooling degradation), updated **before** the cyber detector
      so physical evidence can be subtracted.
   d. `CyberPhysicalDetector.evaluate` — residuals, replay fingerprint, sensor
      jump, ramp evidence, power-balance physics score, attribution-aware CUSUM.
   e. `Predictor.predict` — 30 s / 60 s temperature forecast.
   f. Controller `update`/`compute` — candidate command.
   g. Command is stamped (`command_id`, `timestamp_s`, `source`) and signed.
5. **Command attack** — `experiment_runner.py` (~line 351)
   `attack_command(...)` may tamper the candidate command.
6. **Command policy** — `CommandSecurityPolicy.validate`
   Checks source allowlist, finite values, setpoint bounds, freshness,
   replay IDs, HMAC. A failure applies a signed safe-state command, sets the
   dwell timer, and audits the rejection.
7. **Cyber response** — if `result.cyber.alert` with diagnosis `cyber`, the
   command is **modified** to safe state (prevention mode only).
8. **`plant.step(...)`** — the (possibly replaced) command re-enters the FMU.
9. **Row logging** — measurement, estimate, evidence, command, decisions are
   written to the run CSV.
10. **Scoring** — `analysis/cybersecurity_metrics.py` ranks samples and computes
    precision, recall, F1, FPR, latency, attack-success and prevention rates.

**Checkpoint:** draw that loop from memory on paper, including where the three
security modes diverge. If you can, you understand the architecture.

---

## 4. The five-pass method (use it on every layer)

### Pass 1 — Map (10 min)
Open the file and write down only: inputs, outputs, one-line responsibility.
Ignore the math. If you cannot name the inputs and outputs, you are not ready to
read the body.

### Pass 2 — Trace (30 min)
Put one `print`/breakpoint at the entry and exit of the layer. Run a single
short trial and watch the values change. Concrete command:

```bash
./scripts/campaign.sh --scenario cyberattack --stop 60 --step 0.5 --onset 20
```

Then open `results/cybersecurity/<latest>/` and match the CSV columns to the
objects you printed.

### Pass 3 — Mutate (30 min)
Change one constant and **predict the effect before running**.

| Mutation | Predict first | Then check |
|---|---|---|
| CUSUM threshold up 2× | Later detection, fewer false positives | Latency ↑, FPR ↓, recall ↓ |
| Attack magnitude down 50% | Harder to see | Recall ↓ especially on ramp |
| Disable telemetry policy | Spoofed frames reach the twin | Attack success ↑ |
| `safe_state_hold_cycles = 0` | Chattering on/off near threshold | Intervention oscillates |

This is the step that converts "I read it" into "I understand it".

### Pass 4 — Predict the metric (20 min)
Before running a campaign arm, write down the expected precision/recall/latency
for all three security modes. Being wrong is the useful part — the error tells
you which layer you still misunderstand.

### Pass 5 — Teach it back (20 min)
Explain the tick to someone (or to a blank page) in five sentences, no code
names. Any sentence you cannot finish is your next study target.

---

## 5. Exercises that force end-to-end understanding

1. **Break the signature.** In `communication/security.py`, make
   `sign_command` return a constant. Run prevention mode. Which metric moves
   first, and why does the run still finish?
2. **Hide the truth.** Add a print of the FMU's true winding temperature inside
   `TwinPipeline.tick`. Confirm it is not there, then explain why
   `read_simulation_evaluation()` is the only allowed path.
3. **Make cyber look physical.** Run the `cooling_failure` negative control and
   the sensor-bias attack. Compare `result.cyber.diagnosis` streams. Where does
   the attribution logic separate them?
4. **Tune one knob.** Change one detector threshold in `config/twin_config.yaml`
   and run the `core` campaign. Produce a before/after table.
5. **Trace a single sample.** Pick one attacked row from a CSV. Walk backwards:
   which attack function produced it, which policy saw it, which evidence fired.
6. **Rebuild the metric.** Recompute recall for one run by hand from the CSV and
   compare with `metrics.json`. They must agree.

---

## 6. Concepts you must be able to define without notes

- **Residual** vs **invariant**: a residual is "model says X, sensor says Y"; an
  invariant is a law that must hold (e.g. electrical power balance) regardless of
  the model's calibration.
- **CUSUM**: a sequential test that accumulates small persistent deviations; it
  is why slow ramps are caught even when no single sample is alarming.
- **Attribution**: deciding whether evidence is explained by a physical fault
  (cooling loss, sensor drift) before calling it cyber.
- **Safe state**: a bounded experimental fallback command, not an emergency stop.
- **Additive metric contract**: every arm reports the same metrics, with
  not-applicable denominators as zero, so modes are comparable.
- **Detection latency**: time from attack onset to the first genuine alert.

---

## 7. Suggested schedule

| Day | Focus | Deliverable |
|---|---|---|
| 1 | Threat model + architecture + one campaign run | Hand-drawn loop diagram |
| 2 | Layers 0–1 (FMU, estimator, predictor) | Printed values for one tick |
| 3 | Layer 2 control + Layer 3 detector | Explain CUSUM and residuals aloud |
| 4 | Layer 4 policy/audit + prevention path | Mutation exercise #1 |
| 5 | Layer 5 runner + metrics | Recompute one metric by hand |
| 6 | Full campaign, all scenarios | Before/after table from exercise #4 |
| 7 | Teach-back | Five-sentence explanation + list of gaps |

---

## 8. Common traps

- Reading `live_server.py` first. It is I/O glue; the loop is in `TwinPipeline`.
- Confusing the twin's *estimate* with the FMU's *truth*. Only the evaluation
  channel may see truth.
- Assuming detection-only and prevention differ only in the response. The
  telemetry policy also changes what the twin sees.
- Treating a physical fault as a cyber false positive. The negative controls
  exist precisely to catch that mistake.
- Trusting one campaign run. Seeded repeats and matched parameters are part of
  the method.

---

## 9. Where to look when stuck

- `docs/architecture.md` — component map and data separation.
- `docs/threat-model.md` — assets, controls, residual risk, scoring protocol.
- `docs/Q1_RESEARCH_PROTOCOL_AND_STATUS.md` — PG-EAR layers and measured gains.
- `INDUCTION_MOTOR_REFERENCE.md` — model provenance and assumptions.
- `tests/` — executable specifications; read the test name, then the assertion.
