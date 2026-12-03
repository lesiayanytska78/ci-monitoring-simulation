# Reproducing the papers

Every figure and headline number in the papers is reproducible from the files in
the repository.

## Paper 1: Detection limits

The 4,356 raw simulation runs are released in
[`data/`](https://github.com/lesiayanytska78/ci-monitoring-simulation/tree/main/data)
(CC BY 4.0). To regenerate the seven figures:

```bash
git clone https://github.com/lesiayanytska78/ci-monitoring-simulation.git
cd ci-monitoring-simulation
pip install -r requirements.txt
python plot_paper_figs.py          # seven PNGs in figures/, under a minute
```

`plot_paper_figs.py` reads only the CSVs in `data/`. `make install`, `make figures`
and `make test` are shortcuts.

| Paper claim | Section | CSV |
|---|---|---|
| Detection rate vs severity, three durations | §4.1, Fig. 1 | `sweep1_latency.csv` + `sweep8_boundary.csv` |
| 80 %-detection threshold ≈ 47 % of baseline (1.6 kW) | §4.1 | `sweep8_boundary.csv` |
| Detection rate at four meter cadences | §4.2, Fig. 2 | `sweep2_sampling.csv` |
| Threshold-tightness ROC | §4.3, Fig. 3 | `sweep3_roc.csv` |
| Four-archetype comparison | §4.4, Fig. 4 | `sweep4_archetypes.csv` |
| Threshold-family ROC (abs / rel / stat) | §4.5, Fig. 5 | `sweep5_threshold_types.csv` |
| Attribution accuracy by channel | §4.6, Fig. 6 | `sweep6_attribution.csv` |
| Inertia trade-off sigmoid (200 seeds) | §4.7, Fig. 7 | `sweep9_ramp_transition_200seed.csv` |
| Coarse multi-severity inertia behaviour | §4.7 | `sweep7_ramp_time.csv` |

The simulation modules are in `simulation/`; the sweep functions that produced
`data/` are in `simulation/sensitivity.py`.

## Paper 2: Beyond the detection limit

The event-anchored detector, its evaluation and the robustness experiments of the
revision are in
[`paper2_anchored_detector/`](https://github.com/lesiayanytska78/ci-monitoring-simulation/tree/main/paper2_anchored_detector),
with its own README. That folder is kept exactly as used for the paper; the
installable package `cimonitoring` contains the same detector with the same
defaults (a test checks that the package matches the paper code).

The real-data check uses measured spindle power from the Brillinger et al. (2025)
CNC dataset (Mendeley Data,
[doi:10.17632/gtvvwmz7r7.2](https://doi.org/10.17632/gtvvwmz7r7.2), CC BY 4.0),
which is not redistributed in the repository. Download it, then run
`paper2_anchored_detector/extract_brillinger_profiles.py` as described there.

## Parameters

Every numeric parameter carries a provenance tag (`[ANCHORED]` to the Brillinger
data, `[LITERATURE]`, or `[ASSUMPTION]` exercised in the sensitivity analysis):
see [Parameter provenance](parameter_provenance.md).

## Architecture

An interactive diagram of the simulation modules:
[architecture.html](https://lesiayanytska78.github.io/ci-monitoring-simulation/architecture.html).

## Tests

```bash
pip install -r requirements.txt pytest pyyaml
pytest -q
```

The suite runs on Python 3.9, 3.11 and 3.12 on every push. It includes a
regression test for the papers' headline result (the event-anchored detector fires
on a slow ramp the conventional detector misses) and checks that the shared
simulation modules do not drift between `simulation/` and
`paper2_anchored_detector/`.
