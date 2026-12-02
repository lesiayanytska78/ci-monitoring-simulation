"""cimonitoring.report -- a self-contained HTML report of a plant analysis.

    >>> import cimonitoring as ci
    >>> result = ci.analyse_plant(ci.load_plant_data("power.csv"))   # doctest: +SKIP
    >>> ci.write_report(result, "report.html")                       # doctest: +SKIP

The page has no external dependencies (no web fonts, scripts or images), so it
can be e-mailed, archived or opened offline. Charts are inline SVG drawn by a
small script from data embedded in the page; tables carry every number shown.
"""
from __future__ import annotations

import datetime as _dt
import html
import json
import math
import pathlib
from typing import Optional, Sequence

import numpy as np
import pandas as pd

from .analysis import Anomaly, MachineResult, PlantResult, MERGE_PRODUCTION_MIN

__all__ = ["render_report", "write_report"]

_PAPER1 = ("Yanytska, L. (2026). Detection limits of MES-embedded carbon-intensity "
           "monitoring for energy anomalies. Int. J. Adv. Manuf. Technol.",
           "https://doi.org/10.1007/s00170-026-18713-2")
_PAPER2 = ("Yanytska, L. (2026). Beyond the detection limit: an event-anchored, "
           "fixed-reference detector for slow-onset energy faults in MES-embedded "
           "carbon-intensity monitoring. Int. J. Adv. Manuf. Technol.",
           "https://doi.org/10.1007/s00170-026-19464-w")
_SOFTWARE = "https://doi.org/10.5281/zenodo.20634187"


def write_report(result: PlantResult, path, *, title: str = "Energy anomaly report",
                 inputs: Optional[Sequence[str]] = None) -> pathlib.Path:
    path = pathlib.Path(path)
    path.write_text(render_report(result, title=title, inputs=inputs), encoding="utf-8")
    return path


# ----------------------------------------------------------------------
# formatting helpers
# ----------------------------------------------------------------------
def _e(x) -> str:
    return html.escape(str(x), quote=True)


def _num(x, nd=2, unit="") -> str:
    if x is None or (isinstance(x, float) and not math.isfinite(x)):
        return "–"
    s = f"{x:,.{nd}f}"
    return f"{s} {unit}" if unit else s


def _sig(x, unit="") -> str:
    """Three significant figures."""
    if x is None or not math.isfinite(x):
        return "–"
    nd = max(0, 2 - int(math.floor(math.log10(abs(x))))) if x else 0
    return _num(x, nd, unit)


def _fmt_t(t, tz, with_day=True) -> str:
    if t is None:
        return "–"
    t = t.tz_convert(tz)
    return t.strftime("%a %d %b %Y, %H:%M") if with_day else t.strftime("%H:%M")


def _fmt_dur(td: pd.Timedelta) -> str:
    m = int(round(td.total_seconds() / 60.0))
    if m < 60:
        return f"{m} min"
    h, m = divmod(m, 60)
    if h < 48:
        return f"{h} h {m:02d} min"
    d, h = divmod(h, 24)
    return f"{d} d {h} h"


def _unit_short(unit: str) -> str:
    return "kWh/unit" if unit == "kWh/unit" else "kW"


_LEVEL_LABEL = {0: "—", 1: "Warning", 2: "Critical"}


def _badge(level: int) -> str:
    if level == 0:
        return '<span class="muted">—</span>'
    cls = "crit" if level == 2 else "warn"
    icon = "▲" if level == 2 else "●"
    return f'<span class="badge {cls}"><span aria-hidden="true">{icon}</span> {_LEVEL_LABEL[level]}</span>'


# ----------------------------------------------------------------------
# chart data
# ----------------------------------------------------------------------
def _chart_data(r: MachineResult) -> dict:
    a, c = r.anchored, r.conventional
    n = len(a)
    bin_min = _chart_bin(r)
    g = np.arange(n) // bin_min
    prod = a["state"].values == "PRODUCTION"

    def prod_median(col_frame, col):
        v = np.where(prod, col_frame[col].values.astype(float), np.nan)
        return pd.Series(v).groupby(g).median()

    y = prod_median(a, "ci_per_piece_kg_obs")
    ba = prod_median(a, "baseline_kg_per_piece")
    bc = prod_median(c, "baseline_kg_per_piece")
    la = pd.Series(a["alert_level"].values).groupby(g).max()
    lc = pd.Series(c["alert_level"].values).groupby(g).max()
    t0 = a["time"].iloc[0]
    ts = [int((t0 + pd.Timedelta(minutes=int(i) * bin_min)).value // 1_000_000) for i in y.index]

    def clean(s, nd=5):
        return [None if not np.isfinite(v) else round(float(v), nd) for v in s.values]

    return dict(id=r.machine.machine_id, unit=_unit_short(r.machine.intensity_unit),
                bin=bin_min, t=ts, y=clean(y), ba=clean(ba), bc=clean(bc),
                la=[int(v) for v in la.values], lc=[int(v) for v in lc.values])


# ----------------------------------------------------------------------
# page
# ----------------------------------------------------------------------
def render_report(result: PlantResult, *, title: str = "Energy anomaly report",
                  inputs: Optional[Sequence[str]] = None) -> str:
    from . import __version__
    plant = result.plant
    tz = plant.display_tz
    tzname = _tz_label(tz, plant)
    machines = list(result.machines.values())
    starts = [r.anchored["time"].iloc[0] for r in machines]
    ends = [r.anchored["time"].iloc[-1] for r in machines]
    period = f"{_fmt_t(min(starts), tz)} – {_fmt_t(max(ends), tz)} ({tzname})"
    an = result.anomalies
    n_both = sum(a.detected_by == "both" for a in an)
    n_anch = sum(a.detected_by == "event-anchored only" for a in an)
    n_conv = sum(a.detected_by == "conventional only" for a in an)
    ex_kwh = sum(a.excess_kwh for a in an if math.isfinite(a.excess_kwh))
    ex_kg = sum(a.excess_kg_co2e for a in an if math.isfinite(a.excess_kg_co2e))
    prof = result.profile
    k = machines[0].limits.k_frac if machines else 0.10
    from .io import PROFILES
    hw, hc = PROFILES[prof]["cusum_h_warn"], PROFILES[prof]["cusum_h_crit"]

    parts = []
    parts.append(f"""
<header class="top">
  <p class="eyebrow">cimonitoring {_e(__version__)} · profile “{_e(prof)}”</p>
  <h1>{_e(title)}</h1>
  <p class="sub">{_e(period)} · {len(machines)} machine{'s' if len(machines) != 1 else ''}</p>
</header>
<section class="tiles" aria-label="Summary">
  <div class="tile"><div class="tv">{len(an)}</div><div class="tl">anomalies</div>
    <div class="td">{n_both} both detectors · {n_anch} event-anchored only · {n_conv} conventional only</div></div>
  <div class="tile"><div class="tv">{_num(ex_kwh, 1)}<span class="tu"> kWh</span></div>
    <div class="tl">estimated excess energy</div><div class="td">while the anomalies were flagged</div></div>
  <div class="tile"><div class="tv">{_num(ex_kg, 1)}<span class="tu"> kg CO₂e</span></div>
    <div class="tl">estimated excess emissions</div><div class="td">{_e(_ef_note(machines))}</div></div>
</section>""")

    gen_issues = [i for i in plant.issues if i.machine_id is None]
    if gen_issues:
        parts.append(_issues_box(gen_issues, "Notes on the input data"))

    parts.append('<section><h2>Anomalies</h2>')
    if an:
        parts.append(_anomaly_table(an, tz, show_machine=True))
        parts.append(f'<p class="note">An anomaly is a period in which at least one detector '
                     f'raised an alarm; alarms separated by less than {MERGE_PRODUCTION_MIN:.0f} min '
                     'of alarm-free production are grouped together. Excess is estimated '
                     'against the event-anchored baseline (the machine’s own healthy '
                     'reference) and is indicative.</p>')
    else:
        parts.append('<p>No detector raised an alarm in this period.</p>')
    parts.append('</section>')

    charts = []
    for r in machines:
        own = [i for i in plant.issues if i.machine_id == r.machine.machine_id]
        parts.append(_machine_section(r, tz, tzname, own))
        charts.append(_chart_data(r))

    parts.append(_method_section(k, hw, hc, prof, tzname, inputs))
    body = "\n".join(parts)
    data = json.dumps(dict(charts=charts, tzoffset=_tz_offset_min(tz, machines)),
                      separators=(",", ":")).replace("</", "<\\/")
    generated = _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    return (_TEMPLATE.replace("%%TITLE%%", _e(title)).replace("%%BODY%%", body)
            .replace("%%DATA%%", data).replace("%%GENERATED%%", generated)
            .replace("%%VERSION%%", _e(__version__)))


def _tz_label(tz, plant) -> str:
    if isinstance(tz, str):
        return tz
    try:
        off = tz.utcoffset(None)
        mins = int(off.total_seconds() // 60)
        return f"UTC{'+' if mins >= 0 else '−'}{abs(mins) // 60:02d}:{abs(mins) % 60:02d}"
    except Exception:
        return str(tz)


def _tz_offset_min(tz, machines) -> list:
    """Offset (minutes) for display at each chart's start; charts use one offset."""
    if not machines:
        return 0
    t = machines[0].anchored["time"].iloc[0].tz_convert(tz)
    return int(t.utcoffset().total_seconds() // 60)


def _ef_note(machines) -> str:
    efs = np.concatenate([r.anchored["ef_kg_per_kwh"].values for r in machines]) if machines else []
    if len(efs) and np.nanmax(efs) - np.nanmin(efs) < 1e-9:
        return f"grid factor {efs[0] * 1000:.0f} g/kWh (constant)"
    return "time-varying grid factor from grid.csv"


def _issues_box(issues, heading) -> str:
    items = "".join(f'<li><span class="lvl {i.level}">{_e(i.level)}</span> '
                    f'{_e((i.file + ": ") if i.file else "")}{_e(i.message)}</li>' for i in issues)
    return f'<aside class="issues"><h3>{_e(heading)}</h3><ul>{items}</ul></aside>'


def _anomaly_table(an: Sequence[Anomaly], tz, show_machine: bool) -> str:
    head = ("<th>Machine</th>" if show_machine else "") + (
        "<th>Start</th><th>Duration</th><th>Detected by</th>"
        "<th>Event-anchored</th><th>Conventional</th>"
        "<th class='r'>Excess</th><th class='r'>Excess energy</th><th class='r'>CO₂e</th>"
        "<th>Channel</th>")
    rows = []
    for a in an:
        def first(t, lvl):
            if t is None:
                return '<span class="muted">not flagged</span>'
            return f"{_badge(lvl)}<br><span class='small'>first {_e(_fmt_t(t, tz, with_day=False))}" \
                   f" (+{_e(_fmt_dur(t - a.start))})</span>" if t != a.start else \
                   f"{_badge(lvl)}<br><span class='small'>first {_e(_fmt_t(t, tz, with_day=False))}</span>"
        ch = (f"{_e(a.channel)} <span class='small'>+{_num(a.channel_delta_kw, 2)} kW</span>"
              if a.channel else '<span class="muted">–</span>')
        rows.append("<tr>" + (f"<td class='nw'>{_e(a.machine_id)}</td>" if show_machine else "") +
                    f"<td class='nw'>{_e(_fmt_t(a.start, tz))}</td>"
                    f"<td class='nw'>{_e(_fmt_dur(a.end - a.start + pd.Timedelta(minutes=1)))}"
                    f"<br><span class='small'>{a.production_min:.0f} min producing</span></td>"
                    f"<td>{_e(a.detected_by)}</td>"
                    f"<td>{first(a.anchored_first, a.anchored_peak)}</td>"
                    f"<td>{first(a.conventional_first, a.conventional_peak)}</td>"
                    f"<td class='r nw'>{_num(a.excess_pct, 0)} %<br><span class='small'>≈ {_num(a.excess_kw, 2)} kW</span></td>"
                    f"<td class='r nw'>{_num(a.excess_kwh, 1)} kWh</td>"
                    f"<td class='r nw'>{_num(a.excess_kg_co2e, 1)} kg</td>"
                    f"<td>{ch}</td></tr>")
    return (f'<div class="tablewrap"><table><thead><tr>{head}</tr></thead>'
            f'<tbody>{"".join(rows)}</tbody></table></div>')


def _machine_section(r: MachineResult, tz, tzname, own_issues=()) -> str:
    m = r.machine
    L = r.limits
    u = _unit_short(m.intensity_unit)
    measure = ("energy per unit (kWh/unit)" if m.per_unit else
               "energy per production hour (average kW while producing; no unit counts were given)")
    state_src = {"events": "from events.csv",
                 "inferred": "inferred from power (no production events given)",
                 "events+inferred": "from events.csv, inferred from power before the first event"
                 }[m.state_source]
    n_anchor = len(m.anchor_times_s)
    anchors = (f"{n_anchor} from events.csv ({sum(m.anchor_gated)} shift starts, health-gated; "
               f"{n_anchor - sum(m.anchor_gated)} maintenance, always accepted)" if n_anchor else
               "none given; anchored once at the first production period")
    native = m.native_interval_s
    sampling = (f"{native:.0f} s" if native < 120 else f"{native / 60:.1f} min")
    facts = [("Measured as", measure), ("Production state", state_src), ("Anchors", anchors),
             ("Sampling", f"{sampling} (analysed on a 1-min grid; intensity estimated over "
                          f"{m.estimation_window_min:.0f} min)")]
    if m.channels:
        facts.append(("Sub-meters", ", ".join(m.channels)))
    dl = "".join(f"<dt>{_e(a)}</dt><dd>{_e(b)}</dd>" for a, b in facts)

    limits = f"""
<div class="limits">
  <h4>Detection limits on this machine</h4>
  <p><strong>Event-anchored detector.</strong> A sustained excess below
  k = {L.k_frac:.0%} of the machine’s healthy baseline — about {_sig(L.anchored_floor)} {_e(u)}
  here, roughly {_num(L.anchored_floor_kw, 2)} kW at its typical
  {_num(L.production_kw, 1)} kW while producing — is not detected, by construction.
  Above that, the time to an alarm grows as the excess approaches the floor.</p>
  <p><strong>Conventional detector.</strong> It flags an excess above {L.conv_threshold_pct:.0f} %
  of its rolling {L.conv_window_min:.0f}-min baseline — about {_num(L.conv_floor_kw, 2)} kW here —
  held for at least {L.conv_persistence_min:.0f} min. A fault that builds up slowly is absorbed
  into the rolling baseline and can be missed altogether.</p>
</div>"""
    issues = _issues_box(own_issues, "Notes on this machine’s data") if own_issues else ""
    table = (_anomaly_table(r.anomalies, tz, show_machine=False) if r.anomalies
             else '<p class="muted">No alarms on this machine.</p>')
    mid = _e(m.machine_id)
    return f"""
<section class="machine" id="m-{mid}">
  <h2>{mid}</h2>
  <dl class="facts">{dl}</dl>
  {issues}
  <figure class="chart">
    <figcaption><strong>Energy intensity while producing</strong>
      <span class="muted">({_e(u)}, median per {_chart_bin(r)}-min block; times {_e(tzname)})</span></figcaption>
    <ul class="legend">
      <li><span class="key line s1"></span>Observed</li>
      <li><span class="key line s3"></span>Event-anchored baseline</li>
      <li><span class="key line s2"></span>Conventional rolling baseline</li>
      <li><span class="key blk warn"></span>Warning</li>
      <li><span class="key blk crit"></span>Critical</li>
    </ul>
    <div class="plot" data-machine="{mid}" role="img"
      aria-label="Energy intensity of {mid} over time, with both baselines and alarm periods. The table below lists every anomaly."></div>
  </figure>
  {limits}
  <h3>Anomalies on {mid}</h3>
  {table}
</section>"""


def _chart_bin(r: MachineResult) -> int:
    return max(5, int(math.ceil(len(r.anchored) / 3000.0)))


def _method_section(k, hw, hc, prof, tzname, inputs) -> str:
    files = ""
    if inputs:
        files = "<p><strong>Input files:</strong> " + ", ".join(_e(x) for x in inputs) + "</p>"
    return f"""
<section class="method">
  <h2>How to read this report</h2>
  <p>Both detectors watch the same signal: the energy used per unit produced (or per
  production hour), computed from the power data and the production counts. Grid carbon
  intensity is not part of detection, so a cleaner or dirtier grid cannot raise an alarm;
  it is only used to express excess energy as CO₂e.</p>
  <p><strong>Conventional rolling-baseline detector</strong> — compares the signal with its
  median over the previous hour and alarms when it stays more than 25 % above it
  (warning after 3 min, critical after 9 min).</p>
  <p><strong>Event-anchored detector</strong> — holds a fixed healthy baseline set right
  after an anchor event (a shift start that passes the health gate, or finished
  maintenance) and accumulates the excess above it with a CUSUM: slack k = {k:.2f},
  warning at h = {hw:g}, critical at h = {hc:g} (profile “{_e(prof)}”). Because the baseline
  does not follow the signal, slowly growing faults are not absorbed.</p>
  <p>Alarms are decision support: they say the machine used more energy per unit than its
  own healthy reference, not why. Confirm on the machine before acting. The detectors and
  their limits are described in the papers below; the detection limits shown per machine
  are computed from this data with the same definitions.</p>
  {files}
  <ul class="refs">
    <li>{_e(_PAPER1[0])} <a href="{_PAPER1[1]}">{_PAPER1[1]}</a></li>
    <li>{_e(_PAPER2[0])} <a href="{_PAPER2[1]}">{_PAPER2[1]}</a></li>
    <li>Software: ci-monitoring-simulation (cimonitoring). <a href="{_SOFTWARE}">{_SOFTWARE}</a></li>
  </ul>
</section>"""


# ----------------------------------------------------------------------
_TEMPLATE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>%%TITLE%%</title>
<style>
:root {
  color-scheme: light;
  --page: #f9f9f9; --surface: #ffffff; --ink: #191919; --ink-2: #666666;
  --grid: #e7e7e7; --axis: #c2c2c2; --border: rgba(11,11,11,0.10);
  --s1: #257de0; --s2: #f47230; --s3: #00b894;
  --warn: #fbb315; --crit: #dc3c3d; --warn-ink: #0b0b0b; --crit-ink: #ffffff;
  --note: #fff6e0;
}
@media (prefers-color-scheme: dark) {
  :root:not([data-theme="light"]) {
    color-scheme: dark;
    --page: #0b0b0b; --surface: #191919; --ink: #efefef; --ink-2: #9c9c9c;
    --grid: #303030; --axis: #474747; --border: rgba(255,255,255,0.10);
    --s1: #338ced; --s2: #e76624; --s3: #00a888; --note: #2a2414;
  }
}
:root[data-theme="dark"] {
  color-scheme: dark;
  --page: #0b0b0b; --surface: #191919; --ink: #efefef; --ink-2: #9c9c9c;
  --grid: #303030; --axis: #474747; --border: rgba(255,255,255,0.10);
  --s1: #338ced; --s2: #e76624; --s3: #00a888; --note: #2a2414;
}
* { box-sizing: border-box; }
body { margin: 0; background: var(--page); color: var(--ink);
  font: 15px/1.5 system-ui, -apple-system, "Segoe UI", sans-serif; }
main { max-width: 1100px; margin: 0 auto; padding: 24px 16px 48px; }
h1 { font-size: 28px; line-height: 1.2; margin: 4px 0; }
h2 { font-size: 20px; margin: 36px 0 12px; }
h3 { font-size: 16px; margin: 20px 0 8px; }
h4 { font-size: 15px; margin: 0 0 6px; }
a { color: var(--s1); }
.eyebrow { margin: 0; color: var(--ink-2); font-size: 13px; }
.sub, .muted, .note, .small { color: var(--ink-2); }
.small { font-size: 12.5px; }
.note { font-size: 13.5px; }
.tiles { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 12px; margin-top: 20px; }
.tile, section.machine, .method { background: var(--surface); border: 1px solid var(--border); border-radius: 10px; }
.tile { padding: 14px 16px; }
.tv { font-size: 30px; font-weight: 650; line-height: 1.1; }
.tu { font-size: 15px; font-weight: 500; color: var(--ink-2); }
.tl { font-weight: 600; margin-top: 2px; }
.td { color: var(--ink-2); font-size: 13px; }
section.machine, .method { padding: 4px 18px 18px; margin-top: 24px; }
section.machine h2, .method h2 { margin-top: 16px; }
.facts { display: grid; grid-template-columns: max-content 1fr; gap: 2px 14px; margin: 0 0 12px; font-size: 14px; }
.facts dt { color: var(--ink-2); } .facts dd { margin: 0; }
.tablewrap { overflow-x: auto; border: 1px solid var(--border); border-radius: 8px; background: var(--surface); }
table { border-collapse: collapse; width: 100%; font-size: 14px; }
th, td { text-align: left; padding: 8px 10px; border-bottom: 1px solid var(--grid); vertical-align: top; }
th { font-size: 12.5px; color: var(--ink-2); font-weight: 600; white-space: nowrap; }
tr:last-child td { border-bottom: 0; }
td.r, th.r { text-align: right; font-variant-numeric: tabular-nums; }
.nw { white-space: nowrap; }
.badge { display: inline-block; padding: 1px 7px; border-radius: 999px; font-size: 12.5px; font-weight: 600; white-space: nowrap; }
.badge.warn { background: var(--warn); color: var(--warn-ink); }
.badge.crit { background: var(--crit); color: var(--crit-ink); }
.issues { background: var(--note); border: 1px solid var(--border); border-radius: 8px; padding: 10px 14px; margin: 12px 0; font-size: 14px; }
.issues h3 { margin: 0 0 4px; font-size: 14px; }
.issues ul { margin: 0; padding-left: 18px; }
.lvl { font-size: 11.5px; text-transform: uppercase; letter-spacing: .04em; font-weight: 700; color: var(--ink-2); }
.lvl.error { color: var(--crit); }
.limits { border-left: 3px solid var(--s3); padding: 2px 0 2px 14px; margin: 16px 0; font-size: 14px; }
.limits p { margin: 6px 0; }
figure.chart { margin: 16px 0 8px; }
figcaption { font-size: 14px; }
.legend { list-style: none; display: flex; flex-wrap: wrap; gap: 4px 16px; padding: 0; margin: 6px 0 4px; font-size: 13px; color: var(--ink-2); }
.legend li { display: flex; align-items: center; gap: 6px; }
.key.line { width: 16px; height: 0; border-top: 2px solid; }
.key.line.s1 { border-color: var(--s1); } .key.line.s2 { border-color: var(--s2); border-top-style: dashed; }
.key.line.s3 { border-color: var(--s3); }
.key.blk { width: 12px; height: 8px; border-radius: 2px; }
.key.blk.warn { background: var(--warn); } .key.blk.crit { background: var(--crit); }
.plot { position: relative; width: 100%; }
.plot svg { display: block; width: 100%; height: auto; touch-action: pan-y; }
.plot text { fill: var(--ink-2); font-size: 11px; font-variant-numeric: tabular-nums; }
.tip { position: absolute; pointer-events: none; background: var(--surface); color: var(--ink);
  border: 1px solid var(--border); border-radius: 6px; padding: 6px 8px; font-size: 12.5px;
  box-shadow: 0 2px 8px rgba(0,0,0,.12); white-space: nowrap; display: none; z-index: 2; }
.tip .row { display: flex; align-items: center; gap: 6px; }
.tip .k { width: 12px; height: 0; border-top: 2px solid; }
.tip b { font-variant-numeric: tabular-nums; }
.refs { padding-left: 18px; font-size: 13.5px; }
footer { color: var(--ink-2); font-size: 12.5px; margin-top: 28px; }
@media (max-width: 600px) { .facts { grid-template-columns: 1fr; } .facts dd { margin-bottom: 6px; } h1 { font-size: 24px; } }
@media print { body { background: #fff; } .tip { display: none !important; } }
</style>
</head>
<body>
<main>
%%BODY%%
<footer>Generated %%GENERATED%% by cimonitoring %%VERSION%%. This report reads only the files given to it; nothing is sent anywhere.</footer>
</main>
<script id="report-data" type="application/json">%%DATA%%</script>
<script>
(function () {
  var D = JSON.parse(document.getElementById("report-data").textContent);
  var OFF = D.tzoffset * 60000;
  var DAYS = ["Sun","Mon","Tue","Wed","Thu","Fri","Sat"];
  function loc(ms) { return new Date(ms + OFF); }
  function hhmm(d) { return String(d.getUTCHours()).padStart(2, "0") + ":" + String(d.getUTCMinutes()).padStart(2, "0"); }
  function dayLabel(d) { return DAYS[d.getUTCDay()] + " " + d.getUTCDate(); }
  function fmt(v) { if (v == null) return "–"; var a = Math.abs(v); return v.toFixed(a >= 10 ? 1 : a >= 1 ? 2 : 3); }
  function css(name) { return getComputedStyle(document.documentElement).getPropertyValue(name).trim(); }
  var NS = "http://www.w3.org/2000/svg";
  function el(tag, attrs, parent) { var e = document.createElementNS(NS, tag); for (var k in attrs) e.setAttribute(k, attrs[k]); if (parent) parent.appendChild(e); return e; }

  function draw(host, c) {
    host.innerHTML = "";
    var W = Math.max(300, host.clientWidth), narrow = W < 560;
    var H = narrow ? 240 : 300, padL = 52, padR = 12, padT = 10, strip = 10, gapS = 6;
    var plotH = H - padT - 26 - 2 * (strip + gapS) - 14;
    var x0 = padL, x1 = W - padR, n = c.t.length;
    var tmin = c.t[0], tmax = c.t[n - 1] + c.bin * 60000;
    var vals = [];
    [c.y, c.ba, c.bc].forEach(function (s) { s.forEach(function (v) { if (v != null) vals.push(v); }); });
    vals.sort(function (a, b) { return a - b; });
    var lo = vals.length ? vals[Math.floor(vals.length * 0.005)] : 0, hi = vals.length ? vals[Math.floor(vals.length * 0.995)] : 1;
    var pad = (hi - lo) * 0.1 || hi * 0.1 || 1; lo = Math.max(0, lo - pad); hi = hi + pad;
    function X(t) { return x0 + (t - tmin) / (tmax - tmin) * (x1 - x0); }
    function Y(v) { return padT + (1 - (v - lo) / (hi - lo)) * plotH; }
    var svg = el("svg", { viewBox: "0 0 " + W + " " + H, width: W, height: H }, host);
    // gridlines + y ticks
    var step = niceStep((hi - lo) / 4);
    for (var v = Math.ceil(lo / step) * step; v <= hi; v += step) {
      el("line", { x1: x0, x2: x1, y1: Y(v), y2: Y(v), stroke: css("--grid"), "stroke-width": 1 }, svg);
      var tx = el("text", { x: x0 - 6, y: Y(v) + 4, "text-anchor": "end" }, svg); tx.textContent = fmt(v);
    }
    el("line", { x1: x0, x2: x1, y1: padT + plotH, y2: padT + plotH, stroke: css("--axis"), "stroke-width": 1 }, svg);
    // day ticks
    var spanDays = (tmax - tmin) / 86400000, every = Math.max(1, Math.ceil(spanDays / (narrow ? 5 : 10)));
    var d0 = loc(tmin); var first = Date.UTC(d0.getUTCFullYear(), d0.getUTCMonth(), d0.getUTCDate()) - OFF;
    var i = 0;
    for (var t = first; t <= tmax; t += 86400000, i++) {
      if (t < tmin) continue;
      if (i % every || X(t) > x1 - 36) continue;
      el("line", { x1: X(t), x2: X(t), y1: padT, y2: padT + plotH, stroke: css("--grid"), "stroke-width": 1 }, svg);
      var lbl = el("text", { x: X(t) + 3, y: padT + plotH + 14 }, svg); lbl.textContent = dayLabel(loc(t));
    }
    // series
    function path(s, color, dash, width) {
      var d = "", pen = false;
      for (var j = 0; j < n; j++) {
        if (s[j] == null) { pen = false; continue; }
        var px = X(c.t[j] + c.bin * 30000), py = Math.max(padT, Math.min(padT + plotH, Y(s[j])));
        d += (pen ? "L" : "M") + px.toFixed(1) + " " + py.toFixed(1); pen = true;
      }
      var a = { d: d, fill: "none", stroke: color, "stroke-width": width, "stroke-linejoin": "round", "stroke-linecap": "round" };
      if (dash) a["stroke-dasharray"] = dash;
      el("path", a, svg);
    }
    path(c.y, css("--s1"), null, 1.5);
    path(c.bc, css("--s2"), "5 3", 2);
    path(c.ba, css("--s3"), null, 2);
    // alarm strips
    var sy = padT + plotH + 24;
    [["Event-anchored", c.la], ["Conventional", c.lc]].forEach(function (row, r) {
      var y = sy + r * (strip + gapS);
      el("rect", { x: x0, y: y, width: x1 - x0, height: strip, fill: css("--grid"), rx: 2 }, svg);
      for (var j = 0; j < n; j++) {
        var lv = row[1][j]; if (!lv) continue;
        var k2 = j; while (k2 + 1 < n && row[1][k2 + 1] === lv) k2++;
        el("rect", { x: X(c.t[j]), y: y, width: Math.max(1.5, X(c.t[k2] + c.bin * 60000) - X(c.t[j])), height: strip,
                     fill: lv === 2 ? css("--crit") : css("--warn") }, svg);
        j = k2;
      }
      var tl = el("text", { x: x0 - 6, y: y + strip - 1, "text-anchor": "end" }, svg); tl.textContent = r ? "Conv." : "Anch.";
    });
    // hover
    var cross = el("line", { y1: padT, y2: sy + 2 * strip + gapS, stroke: css("--ink-2"), "stroke-width": 1, visibility: "hidden" }, svg);
    var tip = document.createElement("div"); tip.className = "tip"; host.appendChild(tip);
    var LV = ["none", "warning", "critical"];
    function show(ev) {
      var rect = svg.getBoundingClientRect(), mx = (ev.clientX - rect.left) * W / rect.width;
      if (mx < x0 || mx > x1) { hide(); return; }
      var t = tmin + (mx - x0) / (x1 - x0) * (tmax - tmin), j = Math.min(n - 1, Math.max(0, Math.floor((t - tmin) / (c.bin * 60000))));
      for (var dj = 1; c.y[j] == null && dj <= 4; dj++) {   // snap to a nearby producing block
        if (j - dj >= 0 && c.y[j - dj] != null) { j -= dj; break; }
        if (j + dj < n && c.y[j + dj] != null) { j += dj; break; }
      }
      var cx = X(c.t[j] + c.bin * 30000);
      cross.setAttribute("x1", cx); cross.setAttribute("x2", cx); cross.setAttribute("visibility", "visible");
      tip.textContent = "";
      var d = loc(c.t[j]), head = document.createElement("div");
      head.textContent = dayLabel(d) + ", " + hhmm(d) + "–" + hhmm(loc(c.t[j] + c.bin * 60000)); tip.appendChild(head);
      [["Observed", c.y[j], "--s1"], ["Event-anchored baseline", c.ba[j], "--s3"], ["Conventional baseline", c.bc[j], "--s2"]].forEach(function (r) {
        var row = document.createElement("div"); row.className = "row";
        var k = document.createElement("span"); k.className = "k"; k.style.borderColor = css(r[2]); row.appendChild(k);
        var b = document.createElement("b"); b.textContent = fmt(r[1]); row.appendChild(b);
        row.appendChild(document.createTextNode(" " + r[0])); tip.appendChild(row);
      });
      var al = document.createElement("div");
      al.textContent = "Alarm: anchored " + LV[c.la[j]] + ", conventional " + LV[c.lc[j]]; tip.appendChild(al);
      if (c.y[j] == null) { var np = document.createElement("div"); np.textContent = "(not producing)"; tip.appendChild(np); }
      tip.style.display = "block";
      var px = cx * rect.width / W, tw = tip.offsetWidth;
      tip.style.left = Math.min(rect.width - tw, Math.max(0, px + 12 + tw > rect.width ? px - tw - 12 : px + 12)) + "px";
      tip.style.top = "8px";
    }
    function hide() { tip.style.display = "none"; cross.setAttribute("visibility", "hidden"); }
    svg.addEventListener("pointermove", show); svg.addEventListener("pointerleave", hide);
  }
  function niceStep(raw) { var p = Math.pow(10, Math.floor(Math.log10(raw || 1))), f = raw / p; return (f < 1.5 ? 1 : f < 3.5 ? 2 : f < 7.5 ? 5 : 10) * p; }
  function render() {
    D.charts.forEach(function (c) {
      var host = document.querySelector('.plot[data-machine="' + CSS.escape(c.id) + '"]');
      if (host) draw(host, c);
    });
  }
  render();
  var tmr; window.addEventListener("resize", function () { clearTimeout(tmr); tmr = setTimeout(render, 150); });
  if (window.matchMedia) window.matchMedia("(prefers-color-scheme: dark)").addEventListener("change", render);
})();
</script>
</body>
</html>
"""
