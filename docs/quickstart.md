# Quickstart

Five minutes from installation to a report, using synthetic example data with
known faults, so you can check that the tool finds what was put in.

## 1. Install

Python 3.9 or newer:

```bash
python3 -m venv venv && source venv/bin/activate     # Windows: venv\Scripts\activate
pip install ci-monitoring-simulation
cimonitor --version
```

## 2. Analyse the example week

```bash
cimonitor example demo
cimonitor run --power demo/power.csv --events demo/events.csv \
              --production demo/production.csv --grid demo/grid.csv \
              --report report.html
```

`cimonitor example` writes one synthetic week for two machines, plus `faults.csv`,
the list of faults that were injected:

| Machine | Injected fault | What to expect |
|---|---|---|
| CNC-07 | Compressed-air leak ramping from 0 to +1.2 kW over six hours, Wednesday from 08:00 | Caught by the **event-anchored** detector only; the conventional detector absorbs the slow ramp into its baseline |
| CNC-12 | Coolant pump stuck on, a +1.5 kW step, Tuesday 10:00–13:00 | Caught by **both** detectors |

Open `report.html` in a browser. [Reading the report](report.md) explains each part.

## 3. Try live recording (optional)

```bash
pip install "ci-monitoring-simulation[connectors]"
cimonitor record --demo
cimonitor run --data data --report report_live.html
```

`--demo` starts a local OPC UA server that replays two days of the example week
at high speed and records it the way `cimonitor record` would record a real plant.
See [Live data](connectors.md).

## 4. In the browser

```bash
pip install "ci-monitoring-simulation[app]"
cimonitor app
```

The same analysis as a web app on your computer: pick an example or upload files.
Or try the [public demo](app.md) without installing anything.

## 5. From Python

```python
import cimonitoring as ci

plant = ci.load_plant_data("demo/power.csv", events="demo/events.csv",
                           production="demo/production.csv")
result = ci.analyse_plant(plant)
print(result.anomalies_frame()[["machine_id", "start", "detected_by", "excess_kw"]])
ci.write_report(result, "report.html")
```

## Next

- Bring your own data: [Your plant data (CSV)](input-format.md)
- Connect to the plant: [Live data (OPC UA, MQTT)](connectors.md)
- Try it without installing: the
  [Colab notebook](https://colab.research.google.com/github/lesiayanytska78/ci-monitoring-simulation/blob/main/notebooks/quickstart.ipynb)
  reproduces the papers' headline result in the browser.
