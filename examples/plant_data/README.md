# Example plant week (synthetic)

One week (Monday 2 March to Sunday 8 March 2026; two shifts on weekdays, weekend
off) for two machines, in the plant-data format described in
[`docs/input-format.md`](../../docs/input-format.md).

**These data are synthetic.** They come from the calibrated simulator of the papers
(`cimonitoring.examples.write_example_week`, seed 42), not from a real plant. They
exist so that the tutorial, the tests and the demo all use the same files, and so
anyone can check that the detectors find what was injected.

| File | Contents |
|---|---|
| `power.csv` | 1-min power. `CNC-07` has one total meter; `CNC-12` has two sub-meters (`spindle`, `auxiliary`). |
| `events.csv` | `job_start` / `job_end`, `shift_start`, `off`, and one `maintenance_done`. |
| `production.csv` | units completed per 5-min interval, as an MES would report them. |
| `grid.csv` | hourly grid carbon intensity, a smooth day–night cycle around 230 g/kWh. |
| `faults.csv` | ground truth: the faults that were injected. |

Injected faults:

- **CNC-07, slow compressed-air leak.** Ramps from 0 to +1.2 kW over six hours from
  Wednesday 08:00, stays while the machine runs on Thursday, and is repaired
  before the Friday shift. This is the slow-onset case: the conventional
  rolling-baseline detector absorbs it into its baseline, while the
  event-anchored detector catches it.
- **CNC-12, coolant pump stuck on.** A +1.5 kW step on the auxiliary channel,
  Tuesday 10:00–13:00. Both detectors catch it.

Try it:

```python
import cimonitoring as ci

d = "examples/plant_data/"
plant = ci.load_plant_data(d + "power.csv", events=d + "events.csv",
                           production=d + "production.csv", grid=d + "grid.csv")
m = plant.machines["CNC-07"]
obs = ci.detect_anchored(m.obs.copy(), ci.anchored_config(m))
print(obs.loc[obs.alert_level >= 1, "time"].dt.tz_convert("Europe/Berlin").iloc[0])
```

To regenerate the files: `python -c "from cimonitoring.examples import write_example_week; write_example_week('examples/plant_data')"`.
