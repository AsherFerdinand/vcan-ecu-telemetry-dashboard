# Intelligent diagnostics — v0.5.0

This review release adds **candidate anomaly detection**, not vehicle fault
confirmation, DTC decoding, a safety monitor or automated root-cause diagnosis.
The original CAN simulator, codec, replay, workbook quality dimensions and
engineering calculations are preserved. Existing teaching fault experiments
remain available. The new `can_lab.intelligence` modules have no Streamlit imports.

## Data flow and implementation

```mermaid
flowchart LR
  C[CAN data] --> D[Existing cantools decoding]
  D --> A[Sparse signal adapter]
  W[Decoded telemetry / workbook] --> A
  A --> F[Causal feature extraction]
  F --> M[Rules / statistics / Isolation Forest]
  M --> E[Diagnostic events]
  E --> V[Event evaluation]
  L[Separate synthetic labels] --> V
  E --> O[Dashboard and reports]
  V --> O
  N[Selected nominal partition] --> T[Training and imputation]
  T --> M
```

| Module under `src/can_lab/intelligence/` | Responsibility |
| --- | --- |
| `models.py` | Aligned `SignalSeries`, original-reference `Frame`, versioned `DiagnosticEvent` |
| `adapters.py` | Existing canonical samples, Recording and actual DBC signals; no resampling |
| `communication.py` | Arrival-order timing, explicit period references and declared ECU associations |
| `signals.py` | Causal features, engineering/statistical/frozen and aligned-extrema rules |
| `ml.py` | Deterministic nominal-only imputation, Isolation Forest, score threshold and metadata |
| `scenarios.py` | Original simulator equation / existing virtual transport and separate fault labels |
| `evaluation.py` | Sample confusion matrices, interval matching and synthetic reference-slot evaluation |
| `investigation.py` | Shared headless orchestration; detectors execute before evaluation |
| `reporting.py` | Strict JSON and flat event CSV, uncertainty and provenance |
| `__main__.py` | File analysis and reproducible synthetic experiment CLI |

`diagnostics_dashboard.py` supplies the additional Diagnostics workspace in the
existing application. It runs analysis and serialises exports only on **Run**;
chart/method/event selections reuse retained results. No disk model cache or
background inference service is added. The optional `diagnostics` package extra
adds NumPy, pandas and scikit-learn; the full reproducibility lock includes them.
Base schema and old CLI imports do not require this extra.

## CAN communication timing

Analyse each **(channel, standard arbitration ID)** in original arrival order.
Clock reversals are reported, not sorted away. For resolvable positive intervals
`dt = t[i] - t[i-1]`, report population mean/std/min/max. Observed frequency is
`(n-1)/(last-first)` only for a strictly increasing, finite, resolved clock.
Jitter is RMS deviation `sqrt(mean((dt - expected_period)**2))`. It is not CAN
bit timing, physical arbitration delay, error-frame rate or bus utilisation.

Period precedence is DBC `cycle_time_ms`, explicit `periods_s`, then an explicitly
supplied `nominal_periods_s`. `estimate_periods` computes median positive spacing
from **caller-selected nominal data**; it is never silently fitted to the faulty
recording. Reference origin appears in every timing finding. The default gap
candidate exceeds `2.5 * period + resolution`; a burst candidate falls below
`0.5 * period - resolution`. Jitter tolerance defaults to 0.02 s plus resolution.
All are research settings, not automotive standards. Configure them for the
acquisition clock and actual schedule. Periods below declared timestamp resolution
produce insufficient-data status. Duplicate candidates require an equal payload
and an unresolved/equal timestamp; an unchanged periodic payload alone is normal.

DLC changes, DBC length mismatches, unresolved/negative/nonfinite timestamps and
unknown identifiers relative to a **selected DBC** retain original frame indices,
channel, prior timestamp/reference and detection time. Without a DBC, unknown-ID
status cannot be asserted. Leading/trailing silence is not inferred without an
acquisition horizon; no frame received after a terminal dropout means this
implementation cannot detect that final gap. Missing candidates may also reflect
logger loss, sessions, buffering or resolution: they do not prove ECU failure.

ECU names come only from DBC transmitters or explicit mappings. Overview rows
contain associated message rates, timing, missing/event counts and last seen.
Normal/Warning/Insufficient data describe this evidence. There is no arbitrary
health score, invented hardware identity or claim of confirmed Abnormal hardware.
A message with insufficient timing evidence remains qualified even when it has
other warnings. Events are retained findings for the analysis interval, not an
online active/cleared fault-state machine.

## Signal mathematics and assumptions

Units remain those explicitly supplied by the existing adapters. Unknown units
stay unknown. Workbook raw numeric values may be screened in their **source
scale**, with a warning; no min/max/rate configuration verifies their unit or
meaning. Timestamp interpretation and metadata quality remain independent of
physical measurement quality. Original observations and raw timestamps are unchanged.

Engineering rules check configurable min/max, absolute backward rate
`abs((x[i]-x[i-1])/dt)`, nonfinite/missing values and timestamp gaps. A stale/gap
finding means no newer selected-signal observation within the configured gap;
it does not infer hardware failure. No last-sample timeout is invented. Rate is
undefined across nonpositive/nonfinite intervals or gaps above `gap_s`.
`ordered_extrema` checks a specifically supplied min/max pair only when units,
timestamps and original source references align exactly. The workbook UI applies
this to declared same-row cell minima/maxima. It never assumes a speed/RPM ratio,
current sign, cell count or vehicle-specific limit.

Frozen candidates require **`variation_expected=True`** and an explicit duration.
A run must stay within tolerance of its anchor, not merely change by tiny increments
between neighbours. Missing values, clock reversals and large gaps reset the run.
Legitimate steady-state signals do not generate frozen warnings by default.

For history `H[i] = x[max(session_start,i-window):i]`, excluding the current point:

- Mean and population standard deviation describe prior valid measurements.
- `z = (x - mean(H)) / max(std(H), scale_floor)`.
- `MAD = median(abs(H - median(H)))`; robust score is
  `abs(x - median(H)) / max(1.4826 * MAD, scale_floor)`.
- IQR bounds are `Q1 - factor*max(Q3-Q1, scale_floor)` and
  `Q3 + factor*max(Q3-Q1, scale_floor)`.

Five valid prior values are required. The configurable floor is in the selected
signal's unit/source scale and prevents zero-variance division; it is not a known
sensor resolution. History resets at invalid/reversed/duplicate times and large
gaps. MAD uses bounded temporary chunks and the **same window median** for all
its absolute deviations. No future samples enter a row's features. The combined
statistical baseline ORs z, MAD and IQR alarms; it can flag smooth legitimate
transitions and adapt to sustained faults. Rolling statistics alone do not prove
physical implausibility.

Canonical telemetry is sparse: optional absent signals are excluded by default,
retaining original indices. Use `include_missing=True` / CLI `--dense` only when
blanks are known to represent missing measurements of a dense selected signal.
Workbook cells remain dense rows; raw CAN selects only the chosen actual decoded
signal. Separate frames are never forward-filled, joined or turned into invented
raw traffic. Unknown/unverified time uses an explicitly labelled row-index scatter;
partly invalid timestamps are omitted from time-axis plots and retained in evidence.
Plots split sessions before thinning and show at most 5,000 selected points;
full-resolution masks and exports are unaffected.

## Isolation Forest experiment

A forest isolates unusual feature rows through random feature/split selection;
shorter isolation paths imply less similarity to the selected nominal behaviour.
It does **not** estimate probability of a physical vehicle fault.

Available selectable features are magnitude, backward rate, causal rolling std
and positive interarrival seconds. Only selected features are included. A fully
missing training feature fails explicitly. Missing feature values use median
imputation fitted **only on nominal training rows**. Training excludes invalid
magnitude/time and rolling warm-up. Fixed seed 42, 100 trees, at most 10,000
selected training rows, at most 256 samples/tree and `n_jobs=1` keep this CPU-only
experiment bounded. Inference uses bounded 50,000-row chunks.

Training data must be explicitly declared nominal and have a source ID. Known
synthetically modified data is rejected as training. For one source, temporal and
original-reference overlap is rejected. Split **before** independently extracting
features so no rolling window spans training/evaluation. Separate synthetic
sources reuse the original nominal model at different phase offsets; this is
controlled software validation, not an independently collected vehicle dataset.
Caller-supplied source identities/nominal declarations are auditable inputs, not
independently verified evidence of real-world normality.

Anomaly score is scikit-learn `decision_function`; **lower is more anomalous**.
A configurable fixed threshold is supported. Default calibration takes the 1st
percentile of the selected nominal **training scores**, without consulting any
evaluation labels or scores. This in-sample calibration is not a guaranteed future
false-positive rate. Metadata records the fitted threshold, imputer medians,
feature list, training references, package version, seeds, counts and stage times.
An initial exploratory fixed-zero threshold had about 82% nominal false positives;
nominal-only calibration reduced this but also substantially reduced fault recall.
No model selection on evaluation labels or favourable accuracy claim is made.

## Scenarios and evaluation contract

The scalable signal fixture vectorises the **existing** simulator's integer
km/h sine equation at a declared 100 ms schedule. It contains no raw CAN frames.
`nominal_can()` separately reuses existing `workbench.network`, original codec
and actual python-can virtual transport (1,502 retained frames). Timing mutations
are offline observation experiments; they do not simulate wire bandwidth or arbitration.

`Fault` configures kind, target signal or CAN ID, start, duration, magnitude and
seed. `inject_signal` supports missing, frozen, spike, linear drift and seeded
Gaussian noise. `inject_frames` supports missing, delay and additional burst
arrivals within observed median release spacing. Multiple faults compose in
supplied order. Originals are unchanged; returned labels/configuration are separate.
No inference API accepts ground truth. The UI supports nominal and combined
signal faults, and distinct frame timing scenarios.

For the measured signal experiment: 10,000 evaluation rows; 10,000 independent
nominal training rows (phase 37); injected interval [400,500) s; 100 ms spacing;
spike/drift amplitude 80 km/h, noise sigma 15 km/h. Bound 0–110 km/h, rate 40
km/h/s, window 31, z 4, MAD 6, IQR factor 3, scale floor 0.1. These are authored
experiment parameters, **not vehicle limits**. All categories deliberately enable
an aggressive 1 s frozen rule. The quantised sine naturally contains plateaus,
violating that continuous-variation assumption and producing real false alarms.
The interactive workspace defaults frozen detection **off**. A separate legitimate
10 km/h step at 400 s uses frozen detection off and has no fault labels.

All three methods use the same finite-time evaluation universe after the initial
31-row exclusion: **9,969 rows**. Missing numeric measurements remain in the
universe; statistical and ML methods may miss them. Labels use half-open intervals;
overlapping labels for the same target are unioned for sample truth and merged
into one fault episode for event evaluation. Sample masks are ORs within a method.
A sample is TP/FP/TN/FN according to its prediction and union truth. Precision is
TP/(TP+FP), recall TP/(TP+FN), F1 2TP/(2TP+FP+FN), FPR FP/(FP+TN).
Undefined ratios are null, never a fabricated perfect score.

Consecutive alarm samples form events, split at clock/session boundaries. An alarm
interval overlaps a truth episode when alarm_start < truth_end and alarm_end >=
truth_start. Chronological matching gives one alarm at most one as-yet-unmatched
episode; repeated alarms on a matched episode count as duplicates, not extra TP.
Unmatched alarms are FP events, unmatched episodes FN. Event TN/FPR are undefined
because there is no natural universe of negative events. Latency is the first
matching detection time minus episode start, clipped at zero. Full confusion
counts, duplicates and latency lists are retained in the measurement JSON.

Synthetic CAN timing has a **different** per-channel/ID universe: the original
nominal release slots. Gap candidates mark intervening nominal slots; burst or
duplicate candidates map to the nearest slot. Additional frames have no independent
TN slots. Detection latency uses the later actual arrival, not retrospective gap
start. This explicit slot metric is shown separately, never mixed with signal
accuracy or applied to unlabelled real recordings. Terminal silence remains a blind spot.

## Actual measured results

Executed 18 November 2026, Python 3.12/Linux container, scikit-learn 1.9.1.
[Machine-readable measurements and complete confusion matrices](evidence/diagnostics-v050.json).
This is one deterministic synthetic experiment, with no confidence intervals,
real-fleet accuracy, Windows performance or safety validation implied.

| Fault | Engineering F1 / recall | Statistics F1 / recall | Isolation Forest F1 / recall |
| --- | --- | --- | --- |
| Spike | 0.697 / 0.961 | 0.125 / 0.128 | 0.025 / 0.014 |
| Drift | 0.383 / 0.425 | 0.000 / 0.000 | 0.015 / 0.008 |
| Noise | 0.638 / 0.842 | 0.012 / 0.012 | 0.000 / 0.000 |
| Frozen | 0.713 / 0.996 | 0.000 / 0.000 | 0.000 / 0.000 |
| Missing | 0.715 / 1.000 | 0.000 / 0.000 | 0.000 / 0.000 |

Nominal FPR: engineering **8.96%**, statistics **10.24%**, calibrated IF **0.96%**.
The engineering false alarms arise from the deliberately aggressive frozen setting.
For the legitimate step (frozen off), FPR is **0.01% / 10.24% / 1.51%**, respectively.
The engineering method detects the discontinuity but it is a **false positive**
against the declared legitimate-operation truth. IF improves neither fault recall
nor F1 on any tested category; it trades recall for fewer nominal alarms. These
results do not justify replacing conventional rules with this ML configuration.
Slow drift adaptation, quantisation, nominal selection and threshold calibration
are practical failure modes to investigate, not conceal.

### Performance

Fresh subprocess per size; full signal investigation including robust features,
all events, model fit and inference. Training uses 9,995 eligible rows. These are
**signal observations and feature rows**, not CAN frames (zero raw frames).
Peak process high-water RSS includes interpreter, imported libraries, inputs,
features, model and events; it is not incremental allocation. Export serialisation,
UI rendering and source-file ingestion are excluded. Cold imports contribute to
total pipeline time, so stages need not sum to total.

| Signal / feature rows | Pipeline (s) | Robust features (s) | ML features (s) | ML fit/calibration (s) | ML inference (s) | Peak RSS |
| --- | --- | --- | --- | --- | --- | --- |
| 10,000 | 0.98 | 0.03 | 0.003 | 0.15 | 0.03 | 177.77 MB |
| 100,000 | 1.35 | 0.19 | 0.028 | 0.15 | 0.19 | 201.21 MB |
| 1,000,000 | 5.36 | 1.82 | 0.073 | 0.13 | 1.84 | 425.09 MB |

At one million rows, rule execution/event creation took 0.004 s, statistics/event
creation 0.329 s **after shared feature extraction**. The benchmark disables the
optional Python frozen-run scan; comparison experiments enabling it have their own
measured stage costs in JSON. No claim is made about large raw-frame timing
analysis or Windows performance. Exact memory counts remain in the evidence JSON;
human displays consistently use decimal KB/MB/GB with two decimal places.

## Reproduction and use

On an existing checkout, select the review branch first:

```bash
git fetch origin
git switch feat/vcan-v0.5-intelligent-diagnostics
```

From the repository root, use Python 3.12. The lock installs the complete UI,
test and diagnostics environment; minimal headless users can install
`pip install -e '.[diagnostics]'` (plus `excel` for workbook import).

```bash
python -m pip install -r requirements-lock.txt
python -m pip install --no-build-isolation --no-deps -e .
python -m pytest -ra
python -m can_lab.intelligence experiment --count 10000 --kind spike --output-prefix outputs/diagnostic-spike
python tools/benchmark_diagnostics.py --output outputs/diagnostics-measurements.json
python -m can_lab.intelligence analyze tests/fixtures/synthetic.csv --format csv --signal speed_kmh --output-prefix outputs/diagnostic-table
python -m can_lab.intelligence analyze tests/fixtures/raw_can/example.log --format raw-can --dbc tests/fixtures/raw_can/example.dbc --frame-id 0x120 --signal VehicleSpeed --time-basis relative --output-prefix outputs/diagnostic-can
python -m streamlit run src/can_lab/dashboard.py
```

Output files are exclusive: choose a new prefix/path for each reproduction.
JSON preserves full configuration/provenance and evaluation; CSV contains event
rows with nested observed/expected/evidence objects encoded as JSON cells. Existing
HTML reporting does not exist, so no additional HTML framework was introduced.
Headless `analyze` supports canonical CSV/JSON (including an explicit columns/units
JSON `--profile`), original synthetic `candump`, rich `recording-json`,
`annotated-csv`, profiled `xlsx`, and configurable `raw-can` with explicit DBC,
ID, signal and timestamp basis. The raw importer retains its existing bounds
(default 10,000 frames). For larger/custom scopes use existing `CANConfig` and
pass the resulting Recording to the Python adapters. `--config` accepts
`SignalConfig` fields. No arbitrary vehicle-file aliases or unit inference is added.

The UI can analyse a workbook/raw CAN investigation already loaded under Vehicle
Data. Select the actual DBC ID/signal for raw input; workbook input stays decoded
telemetry. Imported-data ML is disabled unless a caller explicitly selects and
acknowledges a nominal prefix, leaving at least 50 evaluation rows. There are no
accuracy metrics without labels. The CLI file-analysis path runs transparent
engineering/statistical methods; use `fit_predict`/`investigate(nominal=...)` or
the UI for deliberately selected imported nominal training.

Windows PowerShell, without activation or WSL:

```powershell
py -3.12 -m venv .venv
& .\.venv\Scripts\python.exe -m pip install -r requirements-lock.txt
& .\.venv\Scripts\python.exe -m pip install --no-build-isolation --no-deps -e .
& .\.venv\Scripts\python.exe -m pytest -ra
& .\.venv\Scripts\python.exe -m can_lab.intelligence experiment --count 10000 --kind spike --output-prefix outputs/diagnostic-spike
& .\.venv\Scripts\python.exe -m streamlit run src/can_lab/dashboard.py
```

The algorithms use portable Python/NumPy/scikit-learn; native Windows execution
has not been measured on this host. SocketCAN remains Linux-only, while the
in-process python-can virtual demo requires no kernel interface.

## Event/report contract and future consumers

`vcan-diagnostic-event-1` fields: `method`, `kind`, optional `start_s`/`end_s`,
optional `frame_id`/`signal`, `severity`, `observed`, `expected`, `evidence`,
`schema_version`. Times retain the input recording basis, described in provenance;
null means unusable clock, never a fabricated timestamp. Evidence includes bounded
original source endpoints/counts or individual frame/prior references, thresholds,
period origin and candidate interpretation. Multi-sample events carry extrema and
reference endpoints rather than copying every raw sample. Full-resolution masks
remain in the Python result for exact evaluation. Different input sources/sessions
must not be joined on numeric time alone.

`vcan-diagnostics-report-1` wraps provenance, configuration, methods, signal
statistics, CAN/declared-ECU statistics if present, events, injections, ML fit
metadata, stage times, optional labelled evaluation and engineering limitations.
JSON forbids NaN/Infinity and encodes unavailable values as null. CSV carries the
same event schema. This contract can support future VEUS, VECTOR or battery-health
consumers without SocketCAN or Streamlit; no integration, downstream ML project,
model persistence, AI API or forecasting is implemented here.

## Genuine UI evidence

![Actual v0.5 diagnostic signal investigation](images/diagnostics-v050.jpg)

![Actual v0.5 diagnostic investigation and comparison](media/diagnostics-v050.gif)

`tools/record_diagnostics.py` records actual Chromium interactions: synthetic spike,
explicit engineering bounds, signal investigation, method comparison, event table.
The nine-second GIF samples the genuine browser video at 6 fps; the JPEG is an
actual viewport capture. [Capture hashes and settings](media/diagnostics-v050.json)
retain exact file lengths, video hash, frame count and timing. Raw video stays
external. Screenshot and GIF sizes are shown in the validation record.

To reproduce, start Streamlit, install optional Playwright/Chromium/FFmpeg recording
tools separately and select new output paths:

```bash
python tools/record_diagnostics.py --raw-dir /tmp/vcan-diagnostics-video --screenshot /tmp/diagnostics-review.jpg --gif /tmp/diagnostics-review.gif
```

`--chromium`, `--ffmpeg` and `--ffprobe` permit explicit installed binaries. This
host reused installed FFmpeg via an external `PLAYWRIGHT_BROWSERS_PATH` recorder
entry, as in the existing [portfolio workflow](portfolio_recording.md). No video,
browser binary or extra runtime rendering dependency is committed.

## Remaining engineering work

No real workbook or hash-pinned KUKSA input was available for this run; the
optional external test is skipped. Historical real-source findings remain in the
existing documentation and are not new v0.5 accuracy evidence. Required next inputs
are independently labelled sessions, documented nominal operating regimes,
source clock resolution/session markers, transmitter/cycle-time definitions,
verified signal units/specifications and independent physical references.

Next, evaluate regime-aware baselines and threshold calibration on separate
nominal validation recordings, then lock settings before a held-out vehicle
session test. Investigate frozen assumptions, slow-drift adaptation and nominal
model coverage. Add acquisition-horizon handling before claiming terminal-loss
coverage. Multi-channel same-ID nominal period estimation should be supplied per
acquisition context; the convenience estimator pools positive intervals by ID.
Raw-frame analysis and event serialisation need their own large-capture benchmarks.
Native Windows/browser/accessibility validation and hardware CAN references remain
open. None of the measured methods is ready for safety decisions or unattended
vehicle diagnosis.
