# Energy anomaly detection for manufacturing

**ci-monitoring-simulation** (Python package `cimonitoring`, command `cimonitor`)
finds energy anomalies in machine power data from an MES, a historian, OPC UA or
MQTT, and tells you which faults it can and cannot see on your own data.

```bash
pip install ci-monitoring-simulation
cimonitor example demo
cimonitor run --power demo/power.csv --events demo/events.csv \
              --production demo/production.csv --report report.html
```

[Try the demo in your browser](https://ci-monitoring.streamlit.app){ .md-button .md-button--primary }
[Five-minute quickstart](quickstart.md){ .md-button }
[Use your plant data](input-format.md){ .md-button }

## Why

A machine that starts using more energy than it should (a compressed-air leak, a
coolant pump stuck on, a worn tool) costs money and emissions every hour until
someone notices. Monitoring systems usually compare energy use with a **rolling
baseline**, its own recent past. That works for sudden faults, but a fault that
builds up **slowly** is absorbed into the baseline as it grows, and may never be
flagged.

The two papers behind this package quantify that limit and propose a fix:

- **Detection limits.** A calibrated simulation study (4,356 runs) of a
  conventional MES-embedded rolling-baseline detector: which faults it detects,
  how fast, and where it fails.
  [doi:10.1007/s00170-026-18713-2](https://doi.org/10.1007/s00170-026-18713-2)
- **Beyond the detection limit.** An **event-anchored** detector that holds a
  fixed healthy reference, set after events such as a shift start or finished
  maintenance, and accumulates the excess above it with a CUSUM, so slow-onset
  faults are not absorbed.
  [doi:10.1007/s00170-026-19464-w](https://doi.org/10.1007/s00170-026-19464-w)

## What you get

<div class="grid cards" markdown>

-   **Both detectors, side by side**

    Every anomaly says whether the conventional rolling-baseline detector, the
    event-anchored detector, or both flagged it, and when.

-   **Detection limits for your data**

    Each report states, per machine, the smallest sustained excess each detector
    can see, computed from that machine's own data.

-   **Your data as it is**

    CSV exports in an open, vendor-neutral format, or live recording from
    OPC UA servers and MQTT brokers, read-only and secure by default.

-   **A report you can send**

    One self-contained HTML file: charts, anomalies, estimated excess energy and
    CO₂e. It works offline; nothing is sent anywhere.

</div>

## Status

This is research software accompanying peer-reviewed papers. The detectors have
been evaluated on simulated and semi-synthetic data (simulation calibrated to an
open CNC dataset, and measured spindle power from that dataset); they **have not
yet been validated in a production plant**. Treat alarms as decision support and
confirm them on the machine. Feedback from plants that try it is very welcome:
[open an issue](https://github.com/lesiayanytska78/ci-monitoring-simulation/issues).

Code: MIT licence. Data: CC BY 4.0. Every release is archived on Zenodo:
[doi:10.5281/zenodo.20634187](https://doi.org/10.5281/zenodo.20634187).
