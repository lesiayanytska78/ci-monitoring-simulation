"""cimonitoring.examples -- a synthetic plant week in the plant-data CSV format.

Generates one week (Monday-Sunday, two shifts on weekdays, weekend off) for two
machines from the package's own simulator, with known injected faults, and
writes it as the four CSV files described in ``docs/input-format.md``, plus a
``faults.csv`` ground-truth file. The tutorial, the tests and the public demo
all use this data, so anyone can check that the tool finds what was injected.

    >>> from cimonitoring.examples import write_example_week
    >>> paths = write_example_week("example_data")       # doctest: +SKIP

The data are SYNTHETIC: they come from the calibrated simulator of the papers,
not from a real plant.

Faults injected
  CNC-07  slow compressed-air leak: ramps from 0 to +1.2 kW over six hours on
          Wednesday from 08:00, stays at +1.2 kW while the machine runs on
          Thursday, fixed by maintenance before the Friday shift
          (maintenance_done event). This is the slow-onset case that the
          conventional rolling-baseline detector absorbs into its baseline and
          the event-anchored detector is designed to catch.
  CNC-12  coolant pump stuck on: a +1.5 kW step on the auxiliary channel on
          Tuesday 10:00-13:00. Both detectors should catch it.
"""
from __future__ import annotations

import pathlib
from typing import Dict, Optional, Sequence, Union

import numpy as np
import pandas as pd

from .anomaly_model import AnomalyConfig, AnomalySpec, inject_anomalies
from .energy_substrate import Config, build_schedule, simulate_work_center

__all__ = ["make_example_week", "write_example_week", "EXAMPLE_START"]

EXAMPLE_START = pd.Timestamp("2026-03-02T00:00:00+01:00")   # a Monday, CET
_WORKDAYS = 5
_DAYS = 7
_COUNT_EVERY_MIN = 5


def _machine_faults(machine: str, day: int):
    """AnomalySpecs (hour-of-day based) for one machine on one day."""
    if machine == "CNC-07":
        if day == 2:   # Wednesday: ramp 08:00 -> full at 14:00, until shift end
            return [AnomalySpec(onset_hour=8.0, duration_minutes=14 * 60.0, magnitude_kw=1.2,
                                onset_profile="ramp", onset_ramp_seconds=6 * 3600.0,
                                affects="machine", label="compressed-air leak")]
        if day == 3:   # Thursday: still leaking while running
            return [AnomalySpec(onset_hour=6.0, duration_minutes=16 * 60.0, magnitude_kw=1.2,
                                affects="machine", label="compressed-air leak")]
    if machine == "CNC-12" and day == 1:   # Tuesday
        return [AnomalySpec(onset_hour=10.0, duration_minutes=180.0, magnitude_kw=1.5,
                            affects="machine", label="coolant pump stuck on")]
    return []


_FAULTS = [
    dict(machine_id="CNC-07", fault="compressed-air leak (slow ramp)",
         start="2026-03-04T08:00:00+01:00", end="2026-03-06T05:45:00+01:00",
         magnitude_kw=1.2, profile="ramp 0 to 1.2 kW over 6 h, then constant",
         note="excess present only while the machine runs; repaired before the Friday shift"),
    dict(machine_id="CNC-12", fault="coolant pump stuck on (step)",
         start="2026-03-03T10:00:00+01:00", end="2026-03-03T13:00:00+01:00",
         magnitude_kw=1.5, profile="step", note="auxiliary channel"),
]


def _real_spindle_day(cfg: Config, profiles: Sequence[np.ndarray]) -> pd.DataFrame:
    """One day with MEASURED spindle power tiled into each production run.

    Same construction as paper2_anchored_detector/energy_substrate_real.py: the
    schedule, auxiliary load and unit rate are modelled; the spindle channel is a
    real job trace (cimonitoring.brillinger), with no synthetic noise added.
    """
    rng = np.random.default_rng(cfg.seed)
    schedule = build_schedule(cfg, rng)
    n = int(round(cfg.duration_hours * 3600.0 / cfg.dt_seconds))
    t = np.arange(n) * cfg.dt_seconds
    state = np.empty(n, dtype=object)
    machine = np.zeros(n)
    spindle = np.zeros(n)
    pieces = np.zeros(n)
    drift = 1.0 + cfg.aux_base_drift * np.sin(2 * np.pi * t / (3600.0 * 3.0))
    for _, seg in schedule.iterrows():
        i0 = int(round(seg.start_s / cfg.dt_seconds))
        i1 = min(int(round(seg.end_s / cfg.dt_seconds)), n)
        if i1 <= i0:
            continue
        state[i0:i1] = seg.state
        if seg.state == "OFFLINE":
            machine[i0:i1] = cfg.offline_standby_kw
        else:
            machine[i0:i1] = cfg.aux_base_kw * drift[i0:i1]
        if seg.state == "PRODUCTION":
            prof = profiles[rng.integers(len(profiles))]
            L = i1 - i0
            tiled = np.tile(prof, int(np.ceil((L + len(prof)) / len(prof))))
            off = int(rng.integers(0, len(prof)))
            spindle[i0:i1] = tiled[off:off + L]
            pieces[i0:i1] = (cfg.pieces_per_hour / 3600.0) * cfg.dt_seconds
    machine = np.clip(machine * (1.0 + cfg.noise_frac * rng.standard_normal(n)), 0.0, None)
    return pd.DataFrame({"t_s": t, "state": state, "machine_kw": machine, "spindle_kw": spindle,
                         "total_kw": machine + spindle, "pieces_rate": pieces})


def _simulate_machine(machine: str, seed: int, profiles=None):
    """Per-minute frame for a week: time, state, aux_kw, spindle_kw, pieces."""
    days = []
    for d in range(_DAYS):
        if d < _WORKDAYS:
            cfg = Config(seed=seed + 101 * d)
            sub = _real_spindle_day(cfg, profiles) if profiles else simulate_work_center(cfg)
            specs = _machine_faults(machine, d)
            if specs:
                sub = inject_anomalies(sub, AnomalyConfig(anomalies=specs))
        else:   # weekend: machine off, standby draw only
            cfg = Config(seed=seed + 101 * d)
            n = int(cfg.duration_hours * 3600 / cfg.dt_seconds)
            rng = np.random.default_rng(cfg.seed)
            sub = pd.DataFrame({
                "t_s": np.arange(n) * cfg.dt_seconds, "state": "OFFLINE",
                "machine_kw": cfg.offline_standby_kw * (1 + cfg.noise_frac * rng.standard_normal(n)),
                "spindle_kw": 0.0, "pieces_rate": 0.0})
        g = (sub["t_s"].values // 60).astype(int)
        per_min = pd.DataFrame({
            "minute": d * 1440 + np.unique(g),
            "state": sub["state"].groupby(g).agg(lambda s: s.mode().iat[0]).values,
            "aux_kw": sub["machine_kw"].groupby(g).mean().values,
            "spindle_kw": sub["spindle_kw"].groupby(g).mean().values,
            "pieces": sub["pieces_rate"].groupby(g).sum().values,
        })
        days.append(per_min)
    w = pd.concat(days, ignore_index=True)
    w["time"] = EXAMPLE_START + pd.to_timedelta(w["minute"], unit="min")
    return w


def _iso(ts: pd.Series) -> pd.Series:
    """ISO 8601 with offset in local plant time (CET, +01:00)."""
    return ts.dt.tz_convert("Europe/Berlin").map(lambda t: t.isoformat())


def _events(machine: str, w: pd.DataFrame) -> pd.DataFrame:
    rows = [(w["time"].iat[0], "off", "")]
    prev = "OFFLINE"
    for t, s in zip(w["time"], w["state"]):
        if s != prev:
            if prev == "OFFLINE" and s != "OFFLINE":
                rows.append((t, "shift_start", ""))
            if s == "PRODUCTION":
                rows.append((t, "job_start", ""))
            elif s == "IDLE":
                rows.append((t, "job_end", ""))
            elif s == "OFFLINE":
                if prev == "PRODUCTION":
                    rows.append((t, "job_end", ""))
                rows.append((t, "off", ""))
            prev = s
    if machine == "CNC-07":   # leak repaired before Friday's shift
        rows.append((pd.Timestamp("2026-03-06T05:45:00+01:00"), "maintenance_done",
                     "compressed-air fitting replaced"))
    ev = pd.DataFrame(rows, columns=["t", "event", "note"]).sort_values("t", kind="stable")
    return pd.DataFrame({"timestamp": _iso(ev["t"]), "machine_id": machine,
                         "event": ev["event"].values, "note": ev["note"].values})


def make_example_week(seed: int = 42, profiles=None) -> Dict[str, pd.DataFrame]:
    """Return {"power", "events", "production", "grid", "faults"} DataFrames.

    ``profiles``: optional measured spindle-power traces (kW at 1 s), e.g. from
    ``cimonitoring.brillinger.load_profiles``, used instead of the synthetic
    spindle model. A dict is accepted (its values are used).
    """
    if isinstance(profiles, dict):
        profiles = list(profiles.values())
    if profiles is not None:
        profiles = [np.asarray(p, float) for p in profiles if len(p) > 5]
        if not profiles:
            raise ValueError("profiles: need at least one trace longer than 5 s")
    power, events, prod = [], [], []
    for k, machine in enumerate(("CNC-07", "CNC-12")):
        w = _simulate_machine(machine, seed + 1000 * k, profiles)
        ts = _iso(w["time"])
        if machine == "CNC-07":   # one total meter
            power.append(pd.DataFrame({"timestamp": ts, "machine_id": machine,
                                       "power_kw": (w["aux_kw"] + w["spindle_kw"]).round(3)}))
        else:                     # two sub-meters
            for ch, col in (("spindle", "spindle_kw"), ("auxiliary", "aux_kw")):
                power.append(pd.DataFrame({"timestamp": ts, "machine_id": machine,
                                           "channel": ch, "power_kw": w[col].round(3)}))
        events.append(_events(machine, w))
        # MES unit counts every 5 min (units completed in the interval)
        counter = np.floor(np.cumsum(w["pieces"].values) + 1e-9)
        idx = np.arange(_COUNT_EVERY_MIN - 1, len(w), _COUNT_EVERY_MIN)
        units = np.diff(np.concatenate([[0.0], counter[idx]]))
        end = w["time"].iloc[idx] + pd.Timedelta(minutes=1)
        prod.append(pd.DataFrame({"timestamp": _iso(end), "machine_id": machine,
                                  "units": units.astype(int)}))
    p = pd.concat(power, ignore_index=True)
    if "channel" in p:
        p["channel"] = p["channel"].fillna("")
        p = p[["timestamp", "machine_id", "channel", "power_kw"]]
    # hourly grid intensity: a smooth day/night cycle around the papers' 230 g/kWh
    hours = pd.date_range(EXAMPLE_START, periods=_DAYS * 24, freq="h")
    h = hours.tz_convert("Europe/Berlin").hour.values
    g = 230.0 + 60.0 * np.cos(2 * np.pi * (h - 19) / 24.0)
    grid = pd.DataFrame({"timestamp": _iso(pd.Series(hours)), "g_co2e_per_kwh": g.round(1),
                         "region": "synthetic"})
    return {"power": p, "events": pd.concat(events, ignore_index=True),
            "production": pd.concat(prod, ignore_index=True), "grid": grid,
            "faults": pd.DataFrame(_FAULTS)}


def write_example_week(out_dir: Union[str, pathlib.Path], seed: int = 42,
                       profiles=None) -> Dict[str, pathlib.Path]:
    """Write the example week as CSV files into ``out_dir``; return their paths."""
    out = pathlib.Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    paths = {}
    for name, df in make_example_week(seed, profiles).items():
        paths[name] = out / f"{name}.csv"
        df.to_csv(paths[name], index=False)
    return paths
