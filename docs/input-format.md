# Plant data input format

This page describes the CSV files `cimonitoring` reads from a plant, so the two
detectors of the papers can run on real MES or historian exports:

- the **conventional rolling-baseline detector** (`cimonitoring.detect`), and
- the **event-anchored residual-CUSUM detector** (`cimonitoring.detect_anchored`).

Only open, vendor-neutral formats are used: CSV, ISO 8601 time and SI units.

```python
import cimonitoring as ci

plant = ci.load_plant_data("power.csv", events="events.csv",
                           production="production.csv", grid="grid.csv")
for issue in plant.issues:          # warnings about the data, if any
    print(issue)

m = plant.machines["CNC-07"]
anchored = ci.detect_anchored(m.obs.copy(), ci.anchored_config(m))
conventional = ci.detect(m.obs.copy(), ci.conventional_config(m))
print(anchored.loc[anchored.alert_level >= 1, ["time", "alert_level"]])
```

A ready-made example week for two machines, with known injected faults, is in
[`examples/plant_data/`](https://github.com/lesiayanytska78/ci-monitoring-simulation/tree/main/examples/plant_data).

## Command line

```bash
cimonitor run --power power.csv --events events.csv --production production.csv \
              --grid grid.csv --report report.html --anomalies-csv anomalies.csv
```

| Option | Python equivalent | Meaning |
|---|---|---|
| `--power`, `--events`, `--production`, `--grid` | positional / keyword file arguments | the four files below; only `--power` is required |
| `--report HTML` | `ci.write_report(result, path)` | HTML report (default `report.html`) |
| `--anomalies-csv CSV` | `result.anomalies_frame()` | the anomaly list as CSV |
| `--timezone TZ` | `timezone=` | time zone for timestamps without a UTC offset |
| `--power-unit W` | `power_unit="W"` | the power column is in watts |
| `--power-column energy_kwh --cumulative` | `cumulative_energy=True` | read a cumulative kWh meter counter |
| `--cumulative-units` | `cumulative_units=True` | unit counts are a running counter |
| `--map power_kw=Leistung_kW` (repeatable) | `column_map={"power_kw": "Leistung_kW"}` | use differently named columns |
| `--emission-factor 230` | `emission_factor_g_per_kwh=230` | constant grid factor when there is no grid file |
| `--profile real` / `paper` | `ci.analyse_plant(plant, profile=…)` | detector operating point (decision D3) |

Exit status: 0 on success, 2 when the input cannot be analysed (every problem is printed).

Files recorded with `cimonitor record` (one folder per day, see [`connectors.md`](connectors.md))
are read with `--data FOLDER`; files given with `--events` etc. as well are added to them, for
example maintenance events typed in by hand.

## The files

| File | Required? | What it carries |
|---|---|---|
| `power.csv` | **yes** | the power signal the detectors read |
| `events.csv` | strongly recommended | production state and the healthy reference points (anchors) |
| `production.csv` | optional | units produced, for energy **per unit** |
| `grid.csv` | optional | grid carbon intensity, for carbon reporting |

Two rules apply to every file:

- **`timestamp`**: ISO 8601. Either with a UTC offset (`2026-03-04T06:00:00+01:00`,
  or `Z` for UTC), or without one plus a time zone
  (`load_plant_data(..., timezone="Europe/Berlin")`). Mixing the two styles in one
  file is an error.
- **`machine_id`**: any text that identifies a machine or work centre (`CNC-07`,
  `line2/mill3`). Each machine is analysed on its own.

Columns with other names can be mapped without editing the files:
`column_map={"power_kw": "Leistung_kW", "machine_id": "Asset"}`.

### 1. `power.csv` (required)

| Column | Type | Required | Notes |
|---|---|---|---|
| `timestamp` | ISO 8601 | yes | sample time |
| `machine_id` | text | yes | |
| `power_kw` | number | yes | **total** active power of the machine, in kW. Use `power_unit="W"` if the file is in watts. |
| `channel` | text | no | sub-meters of one machine (e.g. `spindle`, `auxiliary`). All channels of a machine are summed into its total; each channel is also kept as a column `kw__<channel>`. |

```csv
timestamp,machine_id,power_kw
2026-03-04T06:00:00+01:00,CNC-07,3.42
2026-03-04T06:01:00+01:00,CNC-07,5.10
2026-03-04T06:02:00+01:00,CNC-07,5.06
```

**Sampling.** One value every **60 s or faster** is ideal; it is the cadence the
detectors were calibrated at. Faster data is averaged into 60 s blocks. Coarser
data, up to 15 min, is accepted with a warning that detection latency and the
detection floor are worse than the published figures. Coarser than 15 min is
rejected.

**Meter counters.** Cumulative energy readings (kWh) are accepted in an
`energy_kwh` column with `cumulative_energy=True`; they are differenced into
average power. A counter that goes backwards (meter reset) is skipped for that
interval, with a warning.

**Gaps.** Holes of up to 5 min are interpolated. Longer holes are marked as
`NODATA`; the detectors treat them as non-production, so the CUSUM resets across
them.

### 2. `events.csv` (strongly recommended)

| Column | Type | Required | Notes |
|---|---|---|---|
| `timestamp` | ISO 8601 | yes | |
| `machine_id` | text | yes | must match a machine in `power.csv` |
| `event` | one of the list below | yes | |
| `note` | text | no | free text |

| `event` | Meaning | Effect |
|---|---|---|
| `job_start` | production starts | state → PRODUCTION |
| `job_end` | production stops | state → IDLE |
| `changeover` | setup or changeover begins | state → IDLE until the next `job_start` |
| `idle` | machine on, not producing | state → IDLE |
| `off` | machine switched off | state → OFFLINE |
| `shift_start` | shift begins | **anchor candidate**, health-gated |
| `maintenance_done` | maintenance or tool change finished, machine known healthy | **anchor**, always accepted |

**Anchors** are the healthy reference points the event-anchored detector holds its
baseline against. Each anchor takes effect at the first production sample at or
after its time; the baseline is the median energy intensity over the following
20 min of production. A `shift_start` anchor is only accepted if that new baseline
is not more than 15 % above the standing one (the health gate), so a fault that
is already present at the start of a shift is not adopted as the new normal. A
`maintenance_done` anchor is always accepted, because someone has confirmed the
machine is healthy.

**Without `events.csv`**, production periods are inferred from the power signal
(a threshold between idle and producing estimated from the data itself) and the
event-anchored detector anchors once, at the first production period. Both
inferences are weaker than real events, and a warning says so.

### 3. `production.csv` (optional)

| Column | Type | Required | Notes |
|---|---|---|---|
| `timestamp` | ISO 8601 | yes | **end** of the counting interval |
| `machine_id` | text | yes | |
| `units` | number ≥ 0 | yes | units completed **in that interval**; use `cumulative_units=True` for running counters |

With it, detection runs on **energy per unit** (kWh/unit), as in the papers. Each
count is spread over the production minutes of its interval. When counts arrive
less often than every 7.5 min, the rolling estimation window is widened from
15 min to twice the counting interval, with a warning.

Without it, detection runs on **energy per production hour**, i.e. the average
power while producing (kW), and results are labelled that way. Both cases use
the same detectors; only the denominator changes.

### 4. `grid.csv` (optional)

| Column | Type | Required | Notes |
|---|---|---|---|
| `timestamp` | ISO 8601 | yes | start of the interval |
| `g_co2e_per_kwh` | number ≥ 0 | yes | grid carbon intensity |
| `region` | text | no | informational |

Used **only for carbon reporting** (column `emissions_kg_window`). Without it, a
constant factor is used (`emission_factor_g_per_kwh`, default 230 g/kWh, the
value used in the papers).

## Design decisions

**D1. No production counts → energy per production hour.** Plants without unit
counters can still use the detectors; results are labelled accordingly.

**D2. Detect on energy, report carbon.** If detection ran on carbon per unit with
a time-varying grid factor, a cleaner or dirtier grid would look like a machine
fault. Detection therefore always runs on energy intensity, which does not depend
on the grid, and carbon is computed alongside for reporting. In the observation
frame the detectors read the column `ci_per_piece_kg_obs` (the name used in the
simulation code); for plant data it holds energy intensity, which is also in
`intensity_obs`.

**D3. Operating point for real data.** `anchored_config(machine)` uses the
`"real"` profile: CUSUM slack k = 0.10 (fractional excess below 10 % of the
baseline is ignored), warning at h = 2.0, the operating point that held up in the
real-data transfer diagnostic of the companion paper, and critical at h = 4.0
(provisional, to be confirmed on plant data). `anchored_config(machine, "paper")`
gives the synthetic operating point of the papers (h = 1.0 / 2.0), which raises
more false alarms on real data.

**D4. Detection limits.** Sustained excess below k × baseline is, by
construction, not detected by the event-anchored detector, and the conventional
detector does not reliably detect slow-onset faults that its rolling baseline
absorbs. Reports built on this reader state these limits per machine, in the
wording of the papers.

**D5. Sampling.** 60 s or faster is ideal; up to 15 min is accepted with a
warning; coarser data is rejected.

**D6. Units.** kW by default; W with `power_unit="W"`. Values that look like watts
(median above 500 while the unit is kW) raise a warning.

## Validation

Every problem names the file, and where possible the row and a fix. **Errors**
stop the run and are raised together as one `cimonitoring.InputError`, whose
`issues` attribute lists them all. **Warnings** are returned in `plant.issues`.

| Check | Level | Example message |
|---|---|---|
| Required column missing | error | `power.csv: missing column "power_kw". Found: time, machine, kW. Rename the columns or use --map power_kw=<your column>.` |
| Unreadable timestamp | error | `power.csv: row 1842: cannot read timestamp "04/03/2026 6:00". Use ISO 8601, e.g. 2026-03-04T06:00:00+01:00.` |
| Missing or mixed time zone | error | `power.csv: timestamps have no UTC offset. Add offsets (e.g. 2026-03-04T06:00:00+01:00) or pass --timezone Europe/Berlin.` |
| Duplicate rows per machine, channel and time | error | `power.csv: 37 duplicate rows for the same machine and time (first: CNC-07 at …).` |
| Value is not a number | error | `power.csv: row 77: "power_kw" is not a number ("n/a").` |
| Unknown `event` value | error | `events.csv: row 9: unknown event "start". Allowed: job_start, job_end, …` |
| Sampling coarser than 15 min | error | `power.csv: CNC-07: median interval 30 min is coarser than 15 min; …` |
| No machine with enough data | error | `no machine has enough usable data to analyse.` |
| Events or counts for a machine without power data | warning | `events.csv: machine "CNC-09" has events but no power data; ignored.` |
| Power looks like watts | warning | `power.csv: median power 4120 for CNC-07 — values look like watts. Pass --power-unit W if so.` |
| Negative power (regenerative braking) | warning | `power.csv: CNC-07: 2.1% of samples are negative (regenerative braking); clipped to 0 for detection (see paper §4.13).` |
| Gaps longer than 5 min | warning | `power.csv: CNC-07: 6 gap(s) longer than 5 min (longest 2 h 10 min, from …). The detector resets across gaps.` |
| Sampling coarser than 60 s | warning | `power.csv: CNC-07: median interval 5.0 min. Detection latency and floor are worse than the published figures (calibrated at 1 min).` |
| Repeated hour at a daylight-saving change | warning | `power.csv: 60 rows fall in the repeated hour of a daylight-saving change and were dropped. Use UTC offsets to keep them.` |
| No events, or no anchor events | warning | `CNC-07: no production events; production periods are inferred from power. …` |
| Less than 20 min of production after the first anchor | warning | `power.csv: CNC-07: only 12 min of usable production after the first anchor; at least 20 min are needed to set a baseline. Machine skipped.` |

A machine without enough history is skipped with a warning, so one short-lived
machine does not stop the analysis of the others; the run only fails if no
machine remains.

## What the reader produces

`load_plant_data` returns a `PlantData` with `machines` (a dict of `MachineData`)
and `issues`. Each `MachineData` has:

- `obs`: a frame on a regular 60 s grid with the columns the detectors use:
  `time` (UTC), `t_s`, `state` (PRODUCTION / IDLE / OFFLINE / NODATA),
  `total_kw_obs`, `pieces_in_window`, `energy_kwh_window`, `emissions_kg_window`,
  `ci_per_piece_kg_obs` (energy intensity, see D2), plus `kw__<channel>` per
  sub-meter;
- `anchor_times_s` and `anchor_gated`: the anchors from `events.csv`;
- `intensity_unit`: `"kWh/unit"` or `"kW while producing"`;
- `native_interval_s`, `estimation_window_min`, `state_source`
  (`"events"`, `"inferred"` or `"events+inferred"`), `channels`, `start`.

`anchored_config(machine, profile="real")` and `conventional_config(machine)`
return detector configurations that match the frame.
