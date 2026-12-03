# Web app and public demo

The web app does what `cimonitor run` does, in the browser: choose an example or
upload your CSV files, and see the report, the anomalies and the detection limits
that apply to your data, then download the report.

## Public demo

**[Open the public demo](https://ci-monitoring.streamlit.app)**, nothing to install.
It starts with two ready-made datasets, each with known injected faults so you can
see what the detectors catch and what they miss:

- **Synthetic week.** Two machines from the papers' calibrated simulator.
- **Measured spindle power.** The same week built from measured spindle power of
  real CNC jobs from the open Brillinger (2025) CNC machining dataset on Mendeley Data
  ([doi:10.17632/gtvvwmz7r7.2](https://doi.org/10.17632/gtvvwmz7r7.2), CC BY 4.0);
  the shift schedule, auxiliary load, unit counts and faults are modelled.

For each example, the *Anomalies* tab marks which alarms match an injected fault
and which are false alarms.

!!! note "Uploading files to the public demo"
    Files you upload to the public demo are sent to the server that runs it
    (Streamlit Community Cloud), analysed in memory and not saved by the app. For
    real plant data, run the app on your own computer instead (below): then the
    files never leave it.

The demo may take about 30 seconds to wake up if nobody has used it for a while.

## On your own computer

```bash
pip install "ci-monitoring-simulation[app]"
cimonitor app
```

The app opens in your browser at `http://localhost:8501`. It runs only on your
computer; uploaded files stay there.

## Using it

1. **Data** (sidebar): one of the examples, or *Upload your own CSV files* in the
   [plant-data format](input-format.md). Only `power.csv` is required;
   `events.csv` makes the event-anchored detector much more reliable.
   *Reading options* covers timestamps without a UTC offset, power in watts, and
   column names that differ from the standard ones. *Download example files* gives
   the synthetic week as a template.
2. **Settings**: the detector operating point (`real`, recommended for real data,
   or `paper`, the papers' more sensitive point) and the grid factor used for CO₂e
   when there is no `grid.csv`.
3. **Results**: the *Report* tab shows each machine's energy per unit with both
   baselines and the alarm periods; *Anomalies* lists them;
   *Detection limits* gives the floors for each machine. See
   [Reading the report](report.md). The report and the anomaly list can be
   downloaded.
