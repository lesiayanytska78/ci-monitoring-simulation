# Python API

Everything the command line does is available from Python:

```python
import cimonitoring as ci

plant = ci.load_plant_data("power.csv", events="events.csv",
                           production="production.csv")
result = ci.analyse_plant(plant)          # both detectors, every machine
ci.write_report(result, "report.html")
result.anomalies_frame()                  # pandas DataFrame
```

Lower level: run one detector on one machine.

```python
m = plant.machines["CNC-07"]
anchored = ci.detect_anchored(m.obs.copy(), ci.anchored_config(m))
conventional = ci.detect(m.obs.copy(), ci.conventional_config(m))
```

## Plant data

::: cimonitoring.io.load_plant_data

::: cimonitoring.io.PlantData

::: cimonitoring.io.MachineData

::: cimonitoring.io.Issue

::: cimonitoring.io.InputError

::: cimonitoring.io.anchored_config

::: cimonitoring.io.conventional_config

## Analysis and report

::: cimonitoring.analysis.analyse_plant

::: cimonitoring.analysis.PlantResult

::: cimonitoring.analysis.Anomaly

::: cimonitoring.analysis.DetectionLimits

::: cimonitoring.report.write_report

## Detectors

::: cimonitoring.monitoring.MonitorConfig

::: cimonitoring.monitoring.detect

::: cimonitoring.monitoring_anchored.AnchoredMonitorConfig

::: cimonitoring.monitoring_anchored.detect_anchored

## Live data

::: cimonitoring.connectors.config.load_config

::: cimonitoring.connectors.load_recorded

## Example data

::: cimonitoring.examples.make_example_week

::: cimonitoring.examples.write_example_week

::: cimonitoring.brillinger.load_profiles

## Simulation (the papers' model)

The simulation modules behind the papers: an energy substrate, a carbon layer, an
anomaly model, the two detectors and a sensitivity harness. See
[Reproducing the papers](reproduce.md).

::: cimonitoring.energy_substrate.Config

::: cimonitoring.energy_substrate.simulate_work_center

::: cimonitoring.anomaly_model.AnomalySpec

::: cimonitoring.anomaly_model.inject_anomalies

::: cimonitoring.monitoring.run_monitoring

::: cimonitoring.monitoring_anchored.run_monitoring_anchored
