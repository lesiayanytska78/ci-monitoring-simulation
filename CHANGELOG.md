# Changelog

All notable changes to this project. Every release is archived on Zenodo under the
concept DOI [10.5281/zenodo.20634187](https://doi.org/10.5281/zenodo.20634187), which
always resolves to the latest version; each version also has its own DOI.

## [3.4.0] — 2026-12-03

Web app and public demo: https://ci-monitoring.streamlit.app
Zenodo version DOI: [10.5281/zenodo.24765868](https://doi.org/10.5281/zenodo.24765868).

### Added
- `cimonitor app` (`cimonitoring.app`, extra `[app]`): a Streamlit web app. Pick an example
  or upload power, events, production and grid CSV files (with options for time zone,
  watts and column names), and see the report with both detectors, the anomalies, the
  detection limits per machine, and download the report and the anomaly list.
- Public demo on Streamlit Community Cloud (`app/streamlit_app.py`, pinned in
  `app/requirements.txt`), preloaded with the synthetic example week and a week built
  from measured spindle power; for the examples, each anomaly is marked as matching an
  injected fault or as a false alarm.
- `cimonitoring/data/brillinger_profiles.npz`: five spindle-power traces derived from the
  Brillinger (2025) CNC machining dataset (Mendeley Data, doi:10.17632/gtvvwmz7r7.2),
  redistributed under its CC BY 4.0 licence with attribution;
  `cimonitoring.brillinger.bundled_profiles()` and `cimonitor example DIR --brillinger bundled`.
  The dataset is listed in `CITATION.cff`.
- `tests/test_app.py`.
- Documentation website (MkDocs, Material theme) at
  https://lesiayanytska78.github.io/ci-monitoring-simulation/ — quickstart, plant-data and
  live-data guides, how to read the report, Python API reference, reproducing the papers,
  citing. Built and published by `.github/workflows/docs.yml`.

## [3.3.0] — 2026-12-02

Record live plant data over OPC UA and MQTT.
Zenodo version DOI: [10.5281/zenodo.24764629](https://doi.org/10.5281/zenodo.24764629).

### Added
- `cimonitor record` (`cimonitoring.connectors`): reads OPC UA servers and MQTT brokers,
  read-only, and writes the plant-data CSV files (one folder per day), so `cimonitor run`
  analyses them with the same validation and detectors. Configuration in YAML: power
  (with sub-meters), production state from a boolean or a mode tag, part counters,
  maintenance events, and a shift schedule for anchors. Guide: `docs/connectors.md`;
  example: `examples/plant.yaml`.
- Secure by default: OPC UA Basic256Sha256 with signing and encryption (a client
  certificate is created on first use), MQTT over TLS; credentials only from environment
  variables; insecure settings must be explicit and print a warning.
- Unchanged values are held at 1-min intervals while connected; lost connections and
  bad-quality values become gaps; automatic reconnection with back-off; polling fallback
  for OPC UA servers without subscriptions.
- `cimonitor record --check` reads every tag once; `cimonitor record --demo` replays the
  synthetic example week over a local OPC UA server.
- `cimonitor run --data FOLDER` reads recorded daily files.
- Optional extras: `[opcua]` (asyncua), `[mqtt]` (paho-mqtt), `[connectors]` (both).
- `tests/test_connectors.py`, including a check that the recorder never writes or publishes.

## [3.2.0] — 2026-12-02

Run the detectors on real plant data: CSV input, a `cimonitor` command and an HTML report.
Zenodo version DOI: [10.5281/zenodo.24763414](https://doi.org/10.5281/zenodo.24763414).

### Added
- `cimonitor` command (`cimonitoring/cli.py`, also `python -m cimonitoring`):
  `cimonitor run --power … --events … --production … --grid … --report report.html`
  analyses plant CSV files; `cimonitor example DIR` writes the example week.
- `cimonitoring.analysis`: runs the conventional rolling-baseline detector and the
  event-anchored CUSUM detector on every machine, groups alarms into anomalies, estimates
  excess energy and CO₂e, and computes each machine's detection limits.
- `cimonitoring.report`: self-contained HTML report (no external resources; light and dark;
  charts with both baselines and the alarm periods; per-machine detection limits).
- `cimonitoring.brillinger`: reads the open Brillinger et al. (2025) CNC dataset (not
  redistributed); `cimonitor example DIR --brillinger PATH` builds a semi-synthetic week
  with measured spindle power.
- `cimonitoring.io`: reads plant data exported from an MES or historian as CSV
  (power, events, production counts, grid intensity), validates it with
  file-, row- and fix-specific messages, and builds per-machine observation frames
  on which both detectors run unchanged (`load_plant_data`, `anchored_config`,
  `conventional_config`). Format: `docs/input-format.md`.
- Event anchors: `AnchoredMonitorConfig(anchor_mode="events")` anchors at explicit
  plant-event times; `shift_start` anchors are health-gated, `maintenance_done`
  anchors are always accepted.
- `cimonitoring.examples` and `examples/plant_data/`: a synthetic one-week, two-machine
  plant dataset with known injected faults and a ground-truth file.
- `tests/test_io.py`, `tests/test_cli_report.py`.

### Changed
- `cimonitoring/monitoring_anchored.py` brought in line with
  `paper2_anchored_detector/monitoring_anchored.py` (two-sided CUSUM option, gap
  strategy), so the installed package has the same detector options as the paper
  code. Defaults are unchanged.

## [3.1.0] — 2026-12-02

Release accompanying the published companion method paper
(*Beyond the detection limit*, https://doi.org/10.1007/s00170-026-19464-w).
Zenodo version DOI: [10.5281/zenodo.24761083](https://doi.org/10.5281/zenodo.24761083).

### Added
- `paper2_anchored_detector/`: the robustness experiments from the paper's revision —
  two-sided CUSUM, production interruptions (reset / hold / decay), regenerative-braking
  treatments, sensor faults, legitimate regime changes, contaminated anchors, six fault
  morphologies plus randomised trajectories, the cadence × health-gate decomposition,
  detection-floor scaling, the operating-point transfer diagnostic and calibration
  independence — with a shared harness (`revision_common.py`).
- Binomial (Wilson, Clopper–Pearson) detection intervals and exact Poisson false-alarm
  intervals (`recompute_intervals.py`), and figures redrawn with them.
- `redraw_fig7.py` and `redraw_fault_forms.py`: regenerate the cadence × gate and
  fault-morphology figures from the committed result CSVs.
- Detector options in `monitoring_anchored.py`, off by default (headline results
  unchanged): a two-sided CUSUM and a gap strategy for non-production periods.
- Fault morphologies in `anomaly_model.py`: step-ramp, intermittent, oscillatory,
  partial-recovery.
- `paper3_agentic_governance/notebooks/`: governance demo notebook.
- `CHANGELOG.md`.

### Changed
- The baseline detector is described as the *conventional rolling-baseline detector*
  (previously "deployed"), so it is not read as a plant deployment. Code identifiers
  and figure legends that reproduce the published figures are unchanged.
- Citations point to the published articles: https://doi.org/10.1007/s00170-026-18713-2
  and https://doi.org/10.1007/s00170-026-19464-w.
- One Zenodo concept DOI is used throughout (README badge, `CITATION.cff`, `pyproject.toml`).
- The Brillinger et al. (2025) dataset licence is stated as CC BY 4.0, as on its Mendeley
  Data page (earlier versions and the published papers listed CC BY-NC).
- `requirements.txt` adds `scipy` (used by the revision analysis scripts).

### Fixed
- `simulation/anomaly_model.py` re-synced with `paper2_anchored_detector/anomaly_model.py`
  (shared-module integrity test).
- The cadence × gate and fault-morphology figures now match their result data.

## [3.0.0] — 2026-07-13

- Added `paper3_agentic_governance/`: measurement-bounded autonomy proof-of-concept
  (epistemic contract, ISA-95 authority composition, multi-agent demonstration),
  REUSE-compliant licence notices and its own test suite.
- Zenodo version DOI: [10.5281/zenodo.21343047](https://doi.org/10.5281/zenodo.21343047).

## [2.2.6] — 2026-07-08

- Installable package published on PyPI as `ci-monitoring-simulation` (import name
  `cimonitoring`).
- Zenodo version DOI: [10.5281/zenodo.21268863](https://doi.org/10.5281/zenodo.21268863).

## [2.2.5]

- Snapshot cited by the published characterisation paper
  (https://doi.org/10.1007/s00170-026-18713-2).
- Zenodo version DOI: [10.5281/zenodo.21118495](https://doi.org/10.5281/zenodo.21118495).
