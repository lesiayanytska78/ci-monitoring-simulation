"""cimonitoring.analysis -- run both detectors on plant data and summarise.

``analyse_plant`` runs the conventional rolling-baseline detector and the
event-anchored residual-CUSUM detector on every machine read by
``cimonitoring.io.load_plant_data``, groups their alarms into anomalies, estimates
the excess energy and carbon of each, and states the detection limits that apply
to each machine's own data (design decision D4 in docs/input-format.md).

    >>> import cimonitoring as ci
    >>> plant = ci.load_plant_data("power.csv", events="events.csv")  # doctest: +SKIP
    >>> result = ci.analyse_plant(plant)                              # doctest: +SKIP
    >>> result.anomalies_frame()                                      # doctest: +SKIP
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional

import numpy as np
import pandas as pd

from .io import GRID_S, MachineData, PlantData, anchored_config, conventional_config
from .monitoring import detect
from .monitoring_anchored import detect_anchored

__all__ = ["Anomaly", "DetectionLimits", "MachineResult", "PlantResult", "analyse_plant",
           "analyse_machine", "MERGE_PRODUCTION_MIN"]

# Alarm episodes separated by less than this much alarm-free PRODUCTION time are
# one anomaly. The anchored CUSUM restarts after every idle gap, so a single
# persistent fault otherwise shows up as one episode per production run.
MERGE_PRODUCTION_MIN = 90.0
_REF_PRODUCTION_MIN = 120.0     # production before an anomaly used as reference


@dataclass
class Anomaly:
    machine_id: str
    start: pd.Timestamp                 # first alarm of either detector
    end: pd.Timestamp                   # last alarm of either detector
    anchored_first: Optional[pd.Timestamp]
    conventional_first: Optional[pd.Timestamp]
    anchored_peak: int                  # 0 none, 1 warning, 2 critical
    conventional_peak: int
    excess_pct: float                   # median excess over the held baseline, %
    excess_kw: float                    # median excess power while producing, kW
    excess_kwh: float                   # estimated excess energy while alarmed
    excess_kg_co2e: float               # the same, as carbon (grid factor)
    production_min: float               # production minutes inside the anomaly
    channel: str = ""                   # sub-meter with the largest rise, if any
    channel_delta_kw: float = float("nan")

    @property
    def detected_by(self) -> str:
        a, c = self.anchored_first is not None, self.conventional_first is not None
        return "both" if a and c else "event-anchored only" if a else "conventional only"

    @property
    def peak(self) -> int:
        return max(self.anchored_peak, self.conventional_peak)


@dataclass
class DetectionLimits:
    """The floors of the two detectors on this machine's own data."""
    intensity_unit: str
    baseline: float                     # median held baseline, in intensity_unit
    production_kw: float                # median power while producing
    k_frac: float                       # CUSUM slack
    anchored_floor: float               # k x baseline, in intensity_unit
    anchored_floor_kw: float            # ~ k x production power
    conv_threshold_pct: float           # conventional relative threshold
    conv_floor_kw: float                # ~ threshold x production power
    conv_persistence_min: float
    conv_window_min: float


@dataclass
class MachineResult:
    machine: MachineData
    conventional: pd.DataFrame          # obs frame with the conventional detector output
    anchored: pd.DataFrame              # obs frame with the event-anchored output
    anomalies: List[Anomaly]
    limits: DetectionLimits
    profile: str


@dataclass
class PlantResult:
    plant: PlantData
    machines: Dict[str, MachineResult]
    profile: str
    emission_note: str = ""
    anomalies: List[Anomaly] = field(default_factory=list)

    def anomalies_frame(self, tz=None) -> pd.DataFrame:
        """One row per anomaly, times in ``tz`` (default: the input's time zone)."""
        tz = tz or self.plant.display_tz
        rows = []
        for a in self.anomalies:
            def loc(t):
                return None if t is None else t.tz_convert(tz).isoformat()
            rows.append(dict(
                machine_id=a.machine_id, start=loc(a.start), end=loc(a.end),
                detected_by=a.detected_by, peak_level=_LEVEL[a.peak],
                event_anchored_first_alarm=loc(a.anchored_first),
                conventional_first_alarm=loc(a.conventional_first),
                excess_pct=round(a.excess_pct, 1), excess_kw=round(a.excess_kw, 3),
                excess_kwh=round(a.excess_kwh, 2), excess_kg_co2e=round(a.excess_kg_co2e, 2),
                production_min=round(a.production_min), channel=a.channel,
                channel_delta_kw=round(a.channel_delta_kw, 3)
                if np.isfinite(a.channel_delta_kw) else None))
        cols = ["machine_id", "start", "end", "detected_by", "peak_level",
                "event_anchored_first_alarm", "conventional_first_alarm", "excess_pct",
                "excess_kw", "excess_kwh", "excess_kg_co2e", "production_min", "channel",
                "channel_delta_kw"]
        return pd.DataFrame(rows, columns=cols)


_LEVEL = {0: "", 1: "warning", 2: "critical"}


# ----------------------------------------------------------------------
def analyse_plant(plant: PlantData, profile: str = "real") -> PlantResult:
    """Run both detectors on every machine and collect the anomalies."""
    res = {m: analyse_machine(md, profile) for m, md in plant.machines.items()}
    allan = sorted((a for r in res.values() for a in r.anomalies), key=lambda a: a.start)
    return PlantResult(plant=plant, machines=res, profile=profile, anomalies=allan)


def analyse_machine(machine: MachineData, profile: str = "real") -> MachineResult:
    acfg = anchored_config(machine, profile)
    ccfg = conventional_config(machine)
    anch = detect_anchored(machine.obs.copy(), acfg)
    conv = detect(machine.obs.copy(), ccfg)
    anomalies = _anomalies(machine, anch, conv)
    return MachineResult(machine=machine, conventional=conv, anchored=anch,
                         anomalies=anomalies, limits=_limits(machine, anch, acfg, ccfg),
                         profile=profile)


# ----------------------------------------------------------------------
def _limits(machine, anch, acfg, ccfg) -> DetectionLimits:
    prod = anch["state"].values == "PRODUCTION"
    B = anch["baseline_kg_per_piece"].values
    base = float(np.nanmedian(B[prod])) if np.isfinite(B[prod]).any() else float("nan")
    pkw = float(np.nanmedian(anch["total_kw_obs"].values[prod])) if prod.any() else float("nan")
    k = float(acfg.cusum_k_frac)
    thr = float(ccfg.rel_threshold_pct)
    return DetectionLimits(
        intensity_unit=machine.intensity_unit, baseline=base, production_kw=pkw, k_frac=k,
        anchored_floor=k * base, anchored_floor_kw=k * pkw, conv_threshold_pct=thr,
        conv_floor_kw=thr / 100.0 * pkw,
        conv_persistence_min=ccfg.warning_persistence_samples * GRID_S / 60.0,
        conv_window_min=float(ccfg.baseline_window_minutes))


def _episodes(alarm: np.ndarray, in_prod: np.ndarray, merge_min: float) -> list:
    """(first, last) index pairs of alarm runs, merging runs that are separated
    by fewer than ``merge_min`` minutes of alarm-free production."""
    idx = np.flatnonzero(alarm)
    if not len(idx):
        return []
    prod_cum = np.cumsum(in_prod & ~alarm)
    limit = merge_min * 60.0 / GRID_S
    out = [[idx[0], idx[0]]]
    for i in idx[1:]:
        last = out[-1][1]
        if prod_cum[i] - prod_cum[last] < limit:
            out[-1][1] = i
        else:
            out.append([i, i])
    return [tuple(x) for x in out]


def _anomalies(machine: MachineData, anch: pd.DataFrame, conv: pd.DataFrame) -> List[Anomaly]:
    la = anch["alert_level"].values
    lc = conv["alert_level"].values
    state = anch["state"].values
    in_prod = state == "PRODUCTION"
    time = anch["time"]
    ci = anch["ci_per_piece_kg_obs"].values
    B = anch["baseline_kg_per_piece"].values
    energy = anch["energy_kwh_window"].values
    ef = anch["ef_kg_per_kwh"].values if "ef_kg_per_kwh" in anch else np.zeros(len(anch))
    kw = anch["total_kw_obs"].values
    alarm = (la >= 1) | (lc >= 1)
    out = []
    for i0, i1 in _episodes(alarm, in_prod, MERGE_PRODUCTION_MIN):
        sl = slice(i0, i1 + 1)
        a_hits = np.flatnonzero(la[sl] >= 1)
        c_hits = np.flatnonzero(lc[sl] >= 1)
        ok = in_prod[sl] & np.isfinite(ci[sl]) & np.isfinite(B[sl]) & (B[sl] > 0)
        if ok.any():
            frac = (ci[sl][ok] - B[sl][ok]) / B[sl][ok]
            share = np.clip(1.0 - B[sl][ok] / ci[sl][ok], 0.0, None)
            ex_pct = float(np.median(frac) * 100.0)
            ex_kw = float(np.median(np.nan_to_num(kw[sl][ok]) * share))
            ex_kwh = float(np.sum(energy[sl][ok] * share))
            ex_kg = float(np.sum(energy[sl][ok] * share * ef[sl][ok]))
        else:
            ex_pct = ex_kw = ex_kwh = ex_kg = float("nan")
        ch, dk = _channel_attribution(machine, anch, i0, i1, alarm)
        out.append(Anomaly(
            machine_id=machine.machine_id, start=time.iloc[i0], end=time.iloc[i1],
            anchored_first=time.iloc[i0 + a_hits[0]] if len(a_hits) else None,
            conventional_first=time.iloc[i0 + c_hits[0]] if len(c_hits) else None,
            anchored_peak=int(la[sl].max()), conventional_peak=int(lc[sl].max()),
            excess_pct=ex_pct, excess_kw=ex_kw, excess_kwh=ex_kwh, excess_kg_co2e=ex_kg,
            production_min=float(in_prod[sl].sum() * GRID_S / 60.0),
            channel=ch, channel_delta_kw=dk))
    return out


def _channel_attribution(machine, obs, i0, i1, alarm):
    """Sub-meter whose production power rose most versus the production time
    just before the anomaly. Indicative only."""
    if len(machine.channels) < 2:
        return "", float("nan")
    in_prod = obs["state"].values == "PRODUCTION"
    before = np.flatnonzero(in_prod[:i0] & ~alarm[:i0])
    need = int(_REF_PRODUCTION_MIN * 60 / GRID_S)
    ref = before[-need:]
    during = np.flatnonzero(in_prod[i0:i1 + 1]) + i0
    if len(ref) < need // 4 or not len(during):
        return "", float("nan")
    deltas = {ch: float(np.nanmean(obs[f"kw__{ch}"].values[during])
                        - np.nanmean(obs[f"kw__{ch}"].values[ref]))
              for ch in machine.channels}
    ch = max(deltas, key=lambda c: deltas[c])
    return (ch, deltas[ch]) if deltas[ch] > 0 else ("", float("nan"))
