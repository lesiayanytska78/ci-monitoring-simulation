"""cimonitoring.io -- read plant data exported from an MES or historian.

Turns up to four CSV files (or pandas DataFrames) into the per-machine
observation frames the detectors in this package already consume, so the
conventional rolling-baseline detector (``monitoring.detect``) and the
event-anchored CUSUM detector (``monitoring_anchored.detect_anchored``) run on
real data unchanged. The file format is specified in ``docs/input-format.md``.

    >>> import cimonitoring as ci
    >>> plant = ci.load_plant_data("power.csv", events="events.csv",
    ...                            production="production.csv")
    >>> m = plant.machines["CNC-07"]
    >>> obs = ci.detect_anchored(m.obs.copy(), ci.anchored_config(m))

Design rules (docs/input-format.md, decisions D1-D6):
  * detection runs on ENERGY intensity -- kWh per unit, or average kW while
    producing when no unit counts are given -- never on carbon, so a cleaner or
    dirtier grid cannot look like a machine fault; carbon is computed alongside
    for reporting only;
  * everything is resampled to a 60 s grid, the cadence the detectors were
    calibrated on; coarser data (up to 15 min) is accepted with a warning;
  * errors (problems that make the result meaningless) are collected and raised
    together as one InputError; warnings are returned with the data.
"""
from __future__ import annotations

import math
import pathlib
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Union

import numpy as np
import pandas as pd

from .monitoring import MonitorConfig
from .monitoring_anchored import AnchoredMonitorConfig

__all__ = [
    "InputError", "Issue", "MachineData", "PlantData", "load_plant_data",
    "anchored_config", "conventional_config", "PROFILES",
    "STATE_EVENTS", "ANCHOR_EVENTS", "EVENT_TYPES",
]

GRID_S = 60                        # analysis cadence [s]
MAX_INTERVAL_S = 15 * 60           # coarser native sampling is rejected
GAP_S = 5 * 60                     # holes longer than this are real gaps
MIN_BASELINE_MIN = 20.0            # production needed after the first anchor
DEFAULT_EF_G_PER_KWH = 230.0       # papers' static grid factor

STATE_EVENTS = {"job_start": "PRODUCTION", "job_end": "IDLE", "changeover": "IDLE",
                "idle": "IDLE", "off": "OFFLINE"}
ANCHOR_EVENTS = {"shift_start": True, "maintenance_done": False}   # name -> gated
EVENT_TYPES = tuple(STATE_EVENTS) + tuple(ANCHOR_EVENTS)

# Operating points (decision D3). "real": k = 0.10 with the domain-robust
# warning interval h = 2.0 from the real-data transfer diagnostic; the critical
# tier (h = 4.0) is provisional until confirmed on partner data. "paper": the
# synthetic-substrate operating point of the published papers.
PROFILES = {
    "real":  dict(cusum_k_frac=0.10, cusum_h_warn=2.0, cusum_h_crit=4.0),
    "paper": dict(cusum_k_frac=0.10, cusum_h_warn=1.0, cusum_h_crit=2.0),
}

_ISO = re.compile(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?$")
_OFFSET = re.compile(r"(?:Z|[+-]\d{2}:?\d{2})$")

Source = Union[str, pathlib.Path, pd.DataFrame]


# ----------------------------------------------------------------------
# Results
# ----------------------------------------------------------------------
class InputError(ValueError):
    """The input files cannot be analysed. ``issues`` lists every problem found."""

    def __init__(self, issues: Sequence["Issue"]):
        self.issues = list(issues)
        super().__init__("\n".join(str(i) for i in self.issues))


@dataclass
class Issue:
    level: str          # "error" | "warning"
    file: str           # "power.csv", "events.csv", ... or "" for general
    message: str
    machine_id: Optional[str] = None

    def __str__(self) -> str:
        where = f"{self.file}: " if self.file else ""
        return f"{self.level.upper()}  {where}{self.message}"


@dataclass
class MachineData:
    machine_id: str
    obs: pd.DataFrame                 # 60 s observation frame (detector input)
    anchor_times_s: tuple             # anchor times, seconds from obs start
    anchor_gated: tuple               # health-gate flag per anchor
    intensity_unit: str               # "kWh/unit" or "kW while producing"
    native_interval_s: float          # median sampling interval of the raw data
    estimation_window_min: float      # window for the rolling intensity estimate
    state_source: str                 # "events" | "inferred" | "events+inferred"
    channels: tuple = ()              # sub-meter channel names, if any
    start: Optional[pd.Timestamp] = None

    @property
    def per_unit(self) -> bool:
        return self.intensity_unit == "kWh/unit"


@dataclass
class PlantData:
    machines: Dict[str, MachineData]
    issues: List[Issue] = field(default_factory=list)
    display_tz: object = "UTC"        # time zone of the input, for display

    @property
    def warnings(self) -> List[Issue]:
        return [i for i in self.issues if i.level == "warning"]


# ----------------------------------------------------------------------
# Public entry points
# ----------------------------------------------------------------------
def load_plant_data(power: Source, events: Optional[Source] = None,
                    production: Optional[Source] = None, grid: Optional[Source] = None,
                    *, timezone: Optional[str] = None, power_unit: str = "kW",
                    column_map: Optional[Dict[str, str]] = None,
                    cumulative_energy: bool = False, cumulative_units: bool = False,
                    emission_factor_g_per_kwh: float = DEFAULT_EF_G_PER_KWH,
                    ci_estimation_window_min: float = 15.0) -> PlantData:
    """Read, validate and align plant data; see ``docs/input-format.md``.

    ``column_map`` renames columns without editing files, e.g.
    ``{"power_kw": "Leistung_kW", "machine_id": "Asset"}``.
    ``cumulative_energy`` reads an ``energy_kwh`` meter-counter column instead of
    ``power_kw``; ``cumulative_units`` reads ``units`` as a running counter.
    Raises ``InputError`` listing every error; warnings are on the result.
    """
    if power_unit not in ("kW", "W"):
        raise ValueError('power_unit must be "kW" or "W"')
    rep = _Report()
    cmap = dict(column_map or {})

    pw = _read_power(power, rep, cmap, timezone, power_unit, cumulative_energy)
    ev = _read_events(events, rep, cmap, timezone) if events is not None else None
    pr = _read_production(production, rep, cmap, timezone, cumulative_units) \
        if production is not None else None
    gr = _read_grid(grid, rep, cmap, timezone) if grid is not None else None
    rep.raise_if_errors()

    machines = {}
    known = set(pw["machine_id"].unique())
    for frame, name, fname in ((ev, "events", "events.csv"), (pr, "units", "production.csv")):
        if frame is not None:
            for m in sorted(set(frame["machine_id"].unique()) - known):
                rep.warn(fname, f'machine "{m}" has {name} but no power data; ignored.', m)

    for m in sorted(known):
        md = _build_machine(m, pw[pw["machine_id"] == m], ev, pr, gr, rep,
                            emission_factor_g_per_kwh, ci_estimation_window_min)
        if md is not None:
            machines[m] = md
    if not machines:
        rep.error("", "no machine has enough usable data to analyse.")
    rep.raise_if_errors()
    return PlantData(machines=machines, issues=rep.issues,
                     display_tz=rep.display_tz if rep.display_tz is not None else "UTC")


def anchored_config(machine: MachineData, profile: str = "real",
                    **overrides) -> AnchoredMonitorConfig:
    """Event-anchored CUSUM configuration for one machine (operating point D3)."""
    if profile not in PROFILES:
        raise ValueError(f"unknown profile {profile!r}; choose from {sorted(PROFILES)}")
    kw = dict(detector="anchored_cusum", sampling_interval_seconds=float(GRID_S),
              ci_estimation_window_minutes=machine.estimation_window_min,
              anchor_mode="events", anchor_times_s=machine.anchor_times_s,
              anchor_gated=machine.anchor_gated, **PROFILES[profile])
    kw.update(overrides)
    return AnchoredMonitorConfig(**kw)


def conventional_config(machine: MachineData, **overrides) -> MonitorConfig:
    """Conventional rolling-baseline detector configuration for one machine."""
    kw = dict(sampling_interval_seconds=float(GRID_S),
              ci_estimation_window_minutes=machine.estimation_window_min)
    kw.update(overrides)
    return MonitorConfig(**kw)


# ----------------------------------------------------------------------
# Issue collection
# ----------------------------------------------------------------------
class _Report:
    def __init__(self):
        self.issues: List[Issue] = []
        self.display_tz = None

    def error(self, file, msg, machine=None):
        self.issues.append(Issue("error", file, msg, machine))

    def warn(self, file, msg, machine=None):
        self.issues.append(Issue("warning", file, msg, machine))

    def raise_if_errors(self):
        errs = [i for i in self.issues if i.level == "error"]
        if errs:
            raise InputError(errs)


# ----------------------------------------------------------------------
# Reading helpers
# ----------------------------------------------------------------------
def _load(src: Source, fname: str, rep: _Report) -> Optional[pd.DataFrame]:
    if isinstance(src, pd.DataFrame):
        return src.copy()
    path = pathlib.Path(src)
    if not path.exists():
        rep.error(fname, f"file not found: {path}")
        return None
    try:
        return pd.read_csv(path, dtype=str, keep_default_na=False, skipinitialspace=True)
    except Exception as exc:                                    # pragma: no cover
        rep.error(fname, f"cannot read the file as CSV ({exc}).")
        return None


def _columns(df, fname, required, optional, cmap, rep) -> Optional[pd.DataFrame]:
    """Apply --map renames, strip header whitespace, check required columns."""
    df = df.rename(columns={c: str(c).strip() for c in df.columns})
    inv = {v: k for k, v in cmap.items()}
    df = df.rename(columns={c: inv[c] for c in df.columns if c in inv})
    missing = [c for c in required if c not in df.columns]
    if missing:
        found = ", ".join(map(str, df.columns)) or "(no columns)"
        rep.error(fname, f'missing column{"s" if len(missing) > 1 else ""} '
                  f'{", ".join(chr(34) + c + chr(34) for c in missing)}. Found: {found}. '
                  f'Rename the columns or use --map {missing[0]}=<your column>.')
        return None
    keep = [c for c in list(required) + list(optional) if c in df.columns]
    return df[keep].copy()


def _rows(mask: pd.Series) -> str:
    """Human row numbers (header = row 1) for the first few True entries."""
    idx = [int(i) + 2 for i in np.flatnonzero(mask.values)[:3]]
    more = int(mask.sum()) - len(idx)
    return ", ".join(map(str, idx)) + (f" (+{more} more)" if more > 0 else "")


def _parse_time(s: pd.Series, fname: str, tz: Optional[str], rep: _Report) -> Optional[pd.Series]:
    s = s.astype(str).str.strip()
    bad = ~s.str.match(_ISO)
    if bad.any():
        first = s[bad].iloc[0]
        rep.error(fname, f'row {_rows(bad)}: cannot read timestamp "{first}". Use ISO 8601, '
                  f'e.g. 2026-03-04T06:00:00+01:00.')
        return None
    has_off = s.str.contains(_OFFSET)
    if has_off.any() and not has_off.all():
        rep.error(fname, "some timestamps have a UTC offset and some do not "
                  f"(e.g. row {_rows(~has_off)}). Use one style throughout.")
        return None
    if has_off.all():
        t = pd.to_datetime(s.str.replace("Z", "+00:00", regex=False), utc=True, errors="coerce")
        if rep.display_tz is None:
            first = pd.Timestamp(s.iloc[0].replace("Z", "+00:00"))
            rep.display_tz = first.tzinfo
    else:
        if not tz:
            rep.error(fname, "timestamps have no UTC offset. Add offsets "
                      "(e.g. 2026-03-04T06:00:00+01:00) or pass --timezone Europe/Berlin.")
            return None
        naive = pd.to_datetime(s, errors="coerce")
        try:
            local = naive.dt.tz_localize(tz, ambiguous="NaT", nonexistent="shift_forward")
        except Exception:
            rep.error(fname, f'unknown time zone "{tz}". Use an IANA name such as Europe/Berlin.')
            return None
        dst = local.isna() & naive.notna()
        if dst.any():
            rep.warn(fname, f"{int(dst.sum())} rows fall in the repeated hour of a daylight-"
                     "saving change and were dropped. Use UTC offsets to keep them.")
        t = local.dt.tz_convert("UTC")
        if rep.display_tz is None:
            rep.display_tz = tz
    if t.isna().all():
        rep.error(fname, "no timestamp could be read.")
        return None
    return t


def _parse_number(s: pd.Series, col: str, fname: str, rep: _Report) -> Optional[pd.Series]:
    x = pd.to_numeric(s.astype(str).str.strip().str.replace(",", ".", regex=False), errors="coerce")
    bad = x.isna()
    if bad.any():
        rep.error(fname, f'row {_rows(bad)}: "{col}" is not a number ("{s[bad].iloc[0]}").')
        return None
    return x


def _ids(df: pd.DataFrame, col: str = "machine_id") -> pd.Series:
    return df[col].astype(str).str.strip()


# ----------------------------------------------------------------------
# File readers
# ----------------------------------------------------------------------
def _read_power(src, rep, cmap, tz, unit, cumulative):
    fname = "power.csv"
    raw = _load(src, fname, rep)
    if raw is None:
        return None
    value = "energy_kwh" if cumulative else "power_kw"
    df = _columns(raw, fname, ["timestamp", "machine_id", value], ["channel"], cmap, rep)
    if df is None:
        return None
    t = _parse_time(df["timestamp"], fname, tz, rep)
    v = _parse_number(df[value], value, fname, rep)
    if t is None or v is None:
        return None
    out = pd.DataFrame({"t": t, "machine_id": _ids(df), "v": v.values})
    out["channel"] = _ids(df, "channel") if "channel" in df.columns else ""
    out = out[out["t"].notna()]
    dup = out.duplicated(["machine_id", "channel", "t"], keep="first")
    if dup.any():
        first = out[dup].iloc[0]
        rep.error(fname, f'{int(dup.sum())} duplicate rows for the same machine and time '
                  f'(first: {first.machine_id} at {first.t.isoformat()}).')
        return None
    out = out.sort_values(["machine_id", "channel", "t"])
    if cumulative:
        out = _counter_to_power(out, rep, fname)
    elif unit == "W":
        out["v"] = out["v"] / 1000.0
    out = out.rename(columns={"v": "kw"})
    for m, g in out.groupby("machine_id"):
        pos = g.loc[g["kw"] > 0, "kw"]
        if unit == "kW" and len(pos) and pos.median() > 500:
            rep.warn(fname, f"median power {pos.median():.0f} for {m} — values look like watts. "
                     "Pass --power-unit W if so.", m)
        neg = (g["kw"] < 0).mean()
        if neg > 0:
            rep.warn(fname, f"{m}: {neg:.1%} of samples are negative (regenerative braking); "
                     "clipped to 0 for detection (see paper §4.13).", m)
    out["kw"] = out["kw"].clip(lower=0.0)
    return out


def _counter_to_power(df, rep, fname):
    parts = []
    for (m, ch), g in df.groupby(["machine_id", "channel"], sort=False):
        dt_h = g["t"].diff().dt.total_seconds() / 3600.0
        dk = g["v"].diff()
        reset = dk < 0
        if reset.any():
            rep.warn(fname, f"{m}: energy counter went backwards {int(reset.sum())} time(s) "
                     "(meter reset); those intervals were skipped.", m)
        kw = (dk / dt_h).where(~reset & (dt_h > 0))
        parts.append(g.assign(v=kw).iloc[1:])
    return pd.concat(parts).dropna(subset=["v"])


def _read_events(src, rep, cmap, tz):
    fname = "events.csv"
    raw = _load(src, fname, rep)
    if raw is None:
        return None
    df = _columns(raw, fname, ["timestamp", "machine_id", "event"], ["note"], cmap, rep)
    if df is None:
        return None
    t = _parse_time(df["timestamp"], fname, tz, rep)
    if t is None:
        return None
    ev = df["event"].astype(str).str.strip().str.lower()
    bad = ~ev.isin(EVENT_TYPES)
    if bad.any():
        rep.error(fname, f'row {_rows(bad)}: unknown event "{df["event"][bad].iloc[0]}". '
                  f'Allowed: {", ".join(EVENT_TYPES)}.')
        return None
    note = df["note"].astype(str) if "note" in df.columns else ""
    out = pd.DataFrame({"t": t, "machine_id": _ids(df), "event": ev.values, "note": note})
    return out[out["t"].notna()].sort_values(["machine_id", "t"], kind="stable")


def _read_production(src, rep, cmap, tz, cumulative):
    fname = "production.csv"
    raw = _load(src, fname, rep)
    if raw is None:
        return None
    df = _columns(raw, fname, ["timestamp", "machine_id", "units"], [], cmap, rep)
    if df is None:
        return None
    t = _parse_time(df["timestamp"], fname, tz, rep)
    u = _parse_number(df["units"], "units", fname, rep)
    if t is None or u is None:
        return None
    out = pd.DataFrame({"t": t, "machine_id": _ids(df), "units": u.values})
    out = out[out["t"].notna()].sort_values(["machine_id", "t"])
    if cumulative:
        parts = []
        for m, g in out.groupby("machine_id"):
            d = g["units"].diff()
            if (d < 0).any():
                rep.warn(fname, f"{m}: unit counter went backwards {int((d < 0).sum())} "
                         "time(s) (counter reset); those intervals were skipped.", m)
            parts.append(g.assign(units=d).iloc[1:])
        out = pd.concat(parts)
        out = out[out["units"] >= 0]
    elif (out["units"] < 0).any():
        rep.error(fname, f"row {_rows(out['units'] < 0)}: units must be ≥ 0. "
                  "For running counters use --cumulative-units.")
        return None
    return out


def _read_grid(src, rep, cmap, tz):
    fname = "grid.csv"
    raw = _load(src, fname, rep)
    if raw is None:
        return None
    df = _columns(raw, fname, ["timestamp", "g_co2e_per_kwh"], ["region"], cmap, rep)
    if df is None:
        return None
    t = _parse_time(df["timestamp"], fname, tz, rep)
    g = _parse_number(df["g_co2e_per_kwh"], "g_co2e_per_kwh", fname, rep)
    if t is None or g is None:
        return None
    if (g < 0).any():
        rep.error(fname, f"row {_rows(g < 0)}: g_co2e_per_kwh must be ≥ 0.")
        return None
    out = pd.DataFrame({"t": t, "g": g.values})
    return out[out["t"].notna()].sort_values("t").drop_duplicates("t", keep="last")


# ----------------------------------------------------------------------
# Per-machine assembly
# ----------------------------------------------------------------------
def _resample_channel(g: pd.DataFrame, rep: _Report, m: str):
    """60 s mean series for one channel, plus its native interval [s]."""
    s = g.set_index("t")["kw"]
    native = float(s.index.to_series().diff().dt.total_seconds().median()) if len(s) > 1 else float(GRID_S)
    binned = s.resample(f"{GRID_S}s").mean()
    if native > GRID_S:
        # coarse data: a reading stands for its whole interval
        binned = binned.ffill(limit=max(1, int(math.ceil(native / GRID_S)) - 1))
    return binned, native


def _build_machine(m, pw, ev, pr, gr, rep, ef_default, est_win_min) -> Optional[MachineData]:
    fname = "power.csv"
    channels = tuple(sorted(c for c in pw["channel"].unique() if c))
    series, natives = {}, []
    for ch, g in pw.groupby("channel"):
        if len(g) < 2:
            continue
        series[ch], nat = _resample_channel(g, rep, m)
        natives.append(nat)
    if not series:
        rep.warn(fname, f"{m}: fewer than two power readings; skipped.", m)
        return None
    native = float(np.median(natives))
    if native > MAX_INTERVAL_S:
        rep.error(fname, f"{m}: median interval {native / 60:.0f} min is coarser than 15 min; "
                  "the detectors cannot work at that resolution.", m)
        return None
    if native > GRID_S * 1.5:
        rep.warn(fname, f"{m}: median interval {native / 60:.1f} min. Detection latency and "
                 "floor are worse than the published figures (calibrated at 1 min).", m)

    wide = pd.concat(series, axis=1)
    start, end = wide.index.min(), wide.index.max()
    grid = pd.date_range(start, end, freq=f"{GRID_S}s", tz="UTC")
    wide = wide.reindex(grid)
    # short holes (<= 5 min, or one native interval): interpolate; longer: real gaps
    hole_lim = max(GAP_S, native) // GRID_S
    filled = _fill_short_holes(wide, int(hole_lim))
    total = filled.sum(axis=1, min_count=len(series))
    nodata = total.isna().values
    if nodata.any():
        runs = _runs_bool(nodata)
        long_runs = [(a, b) for a, b in runs if (b - a) * GRID_S > GAP_S]
        if long_runs:
            a, b = max(long_runs, key=lambda r: r[1] - r[0])
            rep.warn(fname, f"{m}: {len(long_runs)} gap(s) longer than 5 min (longest "
                     f"{_fmt_dur((b - a) * GRID_S)}, from {grid[a].isoformat()}). "
                     "The detector resets across gaps.", m)

    n = len(grid)
    t_s = (np.arange(n) * GRID_S).astype(float)
    obs = pd.DataFrame({"time": grid, "t_s": t_s})
    obs["total_kw_obs"] = total.values
    for ch in channels:
        obs[f"kw__{ch}"] = filled[ch].values
    # the conventional detector's attribution step expects two channels
    obs["machine_kw_obs"] = obs["total_kw_obs"]
    obs["spindle_kw_obs"] = 0.0

    # --- state timeline ---
    state, source = _state_timeline(m, obs, ev, nodata, rep)
    obs["state"] = state

    # --- production counts and intensity ---
    units = np.zeros(n)
    per_unit = False
    if pr is not None:
        g = pr[pr["machine_id"] == m]
        if len(g):
            units = _spread_units(g, start, n, state == "PRODUCTION")
            if units[state == "PRODUCTION"].sum() > 0:
                per_unit = True
                cnt_int = g["t"].diff().dt.total_seconds().median()
                if np.isfinite(cnt_int) and cnt_int / 60.0 * 2 > est_win_min:
                    new = float(math.ceil(cnt_int / 60.0 * 2))
                    rep.warn("production.csv", f"{m}: counts arrive every "
                             f"{cnt_int / 60:.0f} min; intensity estimated over {new:.0f} min "
                             f"instead of {est_win_min:.0f} min.", m)
                    est_win_min = new
            else:
                rep.warn("production.csv", f"{m}: no units recorded while producing; using "
                         "energy per production hour instead.", m)
        else:
            rep.warn("production.csv", f"{m}: no production counts; using energy per "
                     "production hour instead.", m)
    obs["pieces_in_window"] = units

    dt_h = GRID_S / 3600.0
    energy = np.nan_to_num(obs["total_kw_obs"].values) * dt_h
    obs["energy_kwh_window"] = energy
    ef = _emission_factor(grid, gr, ef_default, rep)
    obs["ef_kg_per_kwh"] = ef
    obs["emissions_kg_window"] = energy * ef

    in_prod = state == "PRODUCTION"
    win = max(1, int(round(est_win_min * 60.0 / GRID_S)))
    e_roll = pd.Series(np.where(in_prod, energy, 0.0)).rolling(win, min_periods=1).sum().values
    p_roll = pd.Series(in_prod.astype(float)).rolling(win, min_periods=1).sum().values
    min_prod = max(1, win // 4)
    if per_unit:
        u_roll = pd.Series(np.where(in_prod, units, 0.0)).rolling(win, min_periods=1).sum().values
        inten = np.where((u_roll > 0) & (p_roll >= min_prod), e_roll / np.where(u_roll > 0, u_roll, 1), np.nan)
        unit = "kWh/unit"
    else:
        hours = p_roll * dt_h
        inten = np.where(p_roll >= min_prod, e_roll / np.where(hours > 0, hours, 1), np.nan)
        unit = "kW while producing"
    inten[~in_prod] = np.nan
    # the detectors read this column; by decision D2 it holds ENERGY intensity
    obs["intensity_obs"] = inten
    obs["ci_per_piece_kg_obs"] = inten
    obs["anomaly_active_truth"] = False

    # --- anchors ---
    a_t, a_g = [], []
    if ev is not None:
        e = ev[(ev["machine_id"] == m) & ev["event"].isin(list(ANCHOR_EVENTS))]
        for _, r in e.iterrows():
            ts = (r["t"] - start).total_seconds()
            if 0 <= ts <= t_s[-1]:
                a_t.append(float(ts))
                a_g.append(ANCHOR_EVENTS[r["event"]])
    if not a_t:
        rep.warn("events.csv" if ev is not None else "", f"{m}: no shift_start or "
                 "maintenance_done events; the event-anchored detector anchors once, at the "
                 "first production period. Real anchor events make it more reliable.", m)

    # --- enough healthy production after the first anchor? ---
    prod_idx = np.flatnonzero(in_prod & np.isfinite(inten))
    if a_t:
        first = np.searchsorted(t_s, min(a_t))
        prod_idx = prod_idx[prod_idx >= first]
    need = int(MIN_BASELINE_MIN * 60 / GRID_S)
    if len(prod_idx) < need:
        rep.warn(fname, f"{m}: only {len(prod_idx) * GRID_S / 60:.0f} min of usable production "
                 f"after the first anchor; at least {MIN_BASELINE_MIN:.0f} min are needed to set "
                 "a baseline. Machine skipped.", m)
        return None

    return MachineData(machine_id=m, obs=obs, anchor_times_s=tuple(a_t),
                       anchor_gated=tuple(a_g), intensity_unit=unit,
                       native_interval_s=native, estimation_window_min=float(est_win_min),
                       state_source=source, channels=channels, start=start)


def _spread_units(g: pd.DataFrame, start: pd.Timestamp, n: int, in_prod: np.ndarray) -> np.ndarray:
    """Spread each count over the production minutes of its counting interval.

    A row's timestamp ends its interval; the interval starts at the previous
    row (the first row's interval is the median spacing). Units were made while
    producing, so they are placed on the PRODUCTION minutes of that interval --
    otherwise a count stamped just after a job ends, or the first minutes of a
    job before its first count, would show up as spurious intensity spikes.
    """
    units = np.zeros(n)
    end = ((g["t"] - start).dt.total_seconds() / GRID_S).values
    spacing = np.diff(end)
    first = float(np.median(spacing)) if len(spacing) else 1.0
    beg = np.concatenate([[end[0] - first], end[:-1]])
    for b, e, u in zip(beg, end, g["units"].values):
        i0, i1 = max(int(math.ceil(b)), 0), min(int(math.ceil(e)), n)
        if i1 <= 0 or i0 >= n or u == 0:
            continue
        i0 = min(i0, i1 - 1)
        sel = np.flatnonzero(in_prod[i0:i1]) + i0
        if len(sel):
            units[sel] += u / len(sel)
        else:
            units[i1 - 1] += u
    return units


def _state_timeline(m, obs, ev, nodata, rep):
    n = len(obs)
    inferred = None
    state = np.full(n, "", dtype=object)
    source = "events"
    e = ev[(ev["machine_id"] == m) & ev["event"].isin(list(STATE_EVENTS))] if ev is not None else None
    if e is not None and len(e):
        times = obs["time"].dt.tz_convert(None).to_numpy()
        idx = np.searchsorted(times, e["t"].dt.tz_convert(None).to_numpy(), side="left")
        cur = ""
        marks = sorted(zip(idx, range(len(e)), e["event"].values))
        k = 0
        for i in range(n):
            while k < len(marks) and marks[k][0] <= i:
                cur = STATE_EVENTS[marks[k][2]]
                k += 1
            state[i] = cur
        lead = state == ""
        if lead.any():
            inferred = _infer_state(obs["total_kw_obs"].values, nodata)
            state[lead] = inferred[lead]
            if lead.mean() > 0.10:
                rep.warn("events.csv", f"{m}: {lead.mean():.0%} of the power data comes before "
                         "the first event; state there is inferred from power.", m)
            source = "events+inferred"
    else:
        inferred = _infer_state(obs["total_kw_obs"].values, nodata)
        state = inferred.astype(object)
        source = "inferred"
        rep.warn("events.csv" if ev is not None else "", f"{m}: no production events; "
                 "production periods are inferred from power. Real job_start/job_end events "
                 "are more reliable.", m)
    state = np.asarray(state, dtype=object)
    state[nodata] = "NODATA"
    return state, source


def _infer_state(kw: np.ndarray, nodata: np.ndarray) -> np.ndarray:
    """OFFLINE / IDLE / PRODUCTION from power alone (Otsu split, smoothed)."""
    x = np.where(nodata, np.nan, kw)
    finite = x[np.isfinite(x)]
    out = np.full(len(kw), "IDLE", dtype=object)
    if len(finite) == 0:
        return out
    p95 = np.percentile(finite, 95)
    off = np.isfinite(x) & (x < 0.05 * p95)
    on = finite[finite >= 0.05 * p95]
    thr = _otsu(on) if len(on) > 10 else 0.5 * p95
    prod = np.isfinite(x) & (x >= thr)
    # smooth flicker: keep production only where most of a 5-min window agrees
    prod = pd.Series(prod.astype(float)).rolling(5, center=True, min_periods=1).mean().values > 0.5
    out[prod] = "PRODUCTION"
    out[off] = "OFFLINE"
    return out


def _otsu(v: np.ndarray, bins: int = 128) -> float:
    hist, edges = np.histogram(v, bins=bins)
    mids = 0.5 * (edges[1:] + edges[:-1])
    w = hist.astype(float)
    best, thr = -1.0, float(np.median(v))
    for i in range(1, bins):
        w0, w1 = w[:i].sum(), w[i:].sum()
        if w0 == 0 or w1 == 0:
            continue
        mu0 = (w[:i] * mids[:i]).sum() / w0
        mu1 = (w[i:] * mids[i:]).sum() / w1
        between = w0 * w1 * (mu0 - mu1) ** 2
        if between > best:
            best, thr = between, float(edges[i])
    return thr


def _emission_factor(grid_index, gr, ef_default_g, rep) -> np.ndarray:
    if gr is None or not len(gr):
        return np.full(len(grid_index), ef_default_g / 1000.0)
    g = gr.set_index("t")["g"]
    ef = g.reindex(grid_index, method="ffill")
    if ef.isna().any() or grid_index[-1] > g.index[-1] + pd.Timedelta(hours=2):
        rep.warn("grid.csv", "grid data does not cover the whole power period; the nearest "
                 "available value is used at the edges.")
        ef = ef.bfill().ffill()
    return ef.values / 1000.0


def _fill_short_holes(wide: pd.DataFrame, limit: int) -> pd.DataFrame:
    """Linearly interpolate interior holes of at most ``limit`` samples; longer
    holes stay empty (pandas' ``limit`` would part-fill them)."""
    out = wide.interpolate(limit_area="inside")
    for c in wide.columns:
        for a, b in _runs_bool(wide[c].isna().values):
            if b - a > limit:
                out.iloc[a:b, out.columns.get_loc(c)] = np.nan
    return out


def _runs_bool(mask: np.ndarray):
    runs, start = [], None
    for i, v in enumerate(mask):
        if v and start is None:
            start = i
        elif not v and start is not None:
            runs.append((start, i)); start = None
    if start is not None:
        runs.append((start, len(mask)))
    return runs


def _fmt_dur(seconds: float) -> str:
    h, mnt = divmod(int(round(seconds / 60.0)), 60)
    return f"{h} h {mnt} min" if h else f"{mnt} min"
