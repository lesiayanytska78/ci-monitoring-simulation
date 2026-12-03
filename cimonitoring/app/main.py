"""The Streamlit web app: upload plant CSV files (or pick an example) and get the
anomalies, the detection limits and the HTML report, in the browser.

Run locally with ``cimonitor app`` (needs ``pip install "ci-monitoring-simulation[app]"``).
The analysis is the same as ``cimonitor run``: ``cimonitoring.io`` reads and checks
the files, ``cimonitoring.analysis`` runs both detectors, ``cimonitoring.report``
renders the report.
"""
from __future__ import annotations

import io
import math
import zipfile
from typing import Dict, Optional

import pandas as pd

from .. import __version__
from ..analysis import PlantResult, analyse_plant
from ..io import DEFAULT_EF_G_PER_KWH, PROFILES, InputError, load_plant_data
from ..report import render_report

DOCS = "https://lesiayanytska78.github.io/ci-monitoring-simulation/"
REPO = "https://github.com/lesiayanytska78/ci-monitoring-simulation"
PAPER1 = "https://doi.org/10.1007/s00170-026-18713-2"
PAPER2 = "https://doi.org/10.1007/s00170-026-19464-w"

SOURCES = {
    "synthetic": "Example: synthetic week (two machines, known faults)",
    "brillinger": "Example: measured spindle power (Brillinger 2025 dataset)",
    "upload": "Upload your own CSV files",
}
TIMEZONES = ["(timestamps have a UTC offset)", "Europe/Berlin", "Europe/London", "Europe/Paris",
             "Europe/Warsaw", "Europe/Kyiv", "America/New_York", "America/Chicago",
             "America/Los_Angeles", "Asia/Shanghai", "Asia/Tokyo", "UTC"]


# ----------------------------------------------------------------------
# data (cached; no Streamlit calls inside, so these are unit-testable)
# ----------------------------------------------------------------------
def example_frames(kind: str) -> Dict[str, pd.DataFrame]:
    """The four input frames plus ``faults`` (ground truth) for an example."""
    from ..examples import make_example_week
    profiles = None
    if kind == "brillinger":
        from ..brillinger import bundled_profiles
        profiles = bundled_profiles()
    week = make_example_week(seed=42, profiles=profiles)
    return {k: v.astype(str) if k != "faults" else v for k, v in week.items()}


def example_zip(kind: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, df in example_frames(kind).items():
            z.writestr(f"{name}.csv", df.to_csv(index=False))
    return buf.getvalue()


def read_upload(file) -> Optional[pd.DataFrame]:
    if file is None:
        return None
    return pd.read_csv(file, dtype=str, keep_default_na=False, skipinitialspace=True)


def analyse(frames: Dict[str, Optional[pd.DataFrame]], *, profile: str = "real",
            timezone: Optional[str] = None, power_unit: str = "kW",
            emission_factor: float = DEFAULT_EF_G_PER_KWH,
            column_map: Optional[Dict[str, str]] = None) -> PlantResult:
    plant = load_plant_data(frames["power"], events=frames.get("events"),
                            production=frames.get("production"), grid=frames.get("grid"),
                            timezone=timezone, power_unit=power_unit,
                            column_map=column_map or None,
                            emission_factor_g_per_kwh=emission_factor)
    return analyse_plant(plant, profile=profile)


def limits_table(result: PlantResult) -> pd.DataFrame:
    rows = []
    for m, r in result.machines.items():
        L = r.limits
        rows.append({
            "Machine": m,
            "Measured as": L.intensity_unit,
            "Typical power while producing (kW)": round(L.production_kw, 2),
            "Event-anchored: not detected below": f"{L.k_frac:.0%} of baseline ≈ {L.anchored_floor_kw:.2f} kW",
            "Conventional: flags above": f"{L.conv_threshold_pct:.0f} % of rolling baseline ≈ {L.conv_floor_kw:.2f} kW",
        })
    return pd.DataFrame(rows)


def anomalies_table(result: PlantResult, truth: Optional[pd.DataFrame] = None) -> pd.DataFrame:
    """Display table; with ``truth`` (an example's faults.csv), mark each anomaly
    that overlaps an injected fault on the same machine."""
    df = result.anomalies_frame()
    if df.empty:
        return df
    fmt = lambda s: s.str.slice(0, 16).str.replace("T", " ")   # noqa: E731
    out = pd.DataFrame({
        "Machine": df["machine_id"],
        "Start": fmt(df["start"]),
        "End": fmt(df["end"]),
        "Detected by": df["detected_by"],
        "Level": df["peak_level"],
        "Event-anchored first alarm": fmt(df["event_anchored_first_alarm"].fillna("")),
        "Conventional first alarm": fmt(df["conventional_first_alarm"].fillna("")),
        "Excess (%)": df["excess_pct"],
        "Excess (kW)": df["excess_kw"],
        "Excess energy (kWh)": df["excess_kwh"],
        "CO₂e (kg)": df["excess_kg_co2e"],
        "Channel": df["channel"].fillna(""),
    })
    if truth is not None:
        def hit(a):
            f = truth[truth["machine_id"] == a.machine_id]
            return any(a.start < pd.Timestamp(e) and a.end >= pd.Timestamp(s)
                       for s, e in zip(f["start"], f["end"]))
        out.insert(4, "Injected fault?", ["yes" if hit(a) else "no (false alarm)"
                                          for a in result.anomalies])
    return out


def truth_table(truth: pd.DataFrame) -> pd.DataFrame:
    fmt = lambda s: s.astype(str).str.slice(0, 16).str.replace("T", " ")   # noqa: E731
    return pd.DataFrame({"Machine": truth["machine_id"], "Injected fault": truth["fault"],
                         "Start": fmt(truth["start"]), "End": fmt(truth["end"]),
                         "Size (kW)": truth["magnitude_kw"], "Shape": truth["profile"]})


def report_height(result: PlantResult) -> int:
    return 900 + 1150 * len(result.machines) + 60 * len(result.anomalies)


def _embed_html(st, page: str, height: int) -> None:   # pragma: no cover
    """Show the report (our own escaped HTML, never raw uploaded content)."""
    if hasattr(st, "iframe"):                 # Streamlit >= 1.5x
        st.iframe(page, height=height)
    else:
        import streamlit.components.v1 as components
        components.html(page, height=height, scrolling=True)


# ----------------------------------------------------------------------
# page
# ----------------------------------------------------------------------
def main() -> None:   # pragma: no cover - exercised through streamlit.testing in the tests
    import streamlit as st

    st.set_page_config(page_title="Energy anomaly detection", page_icon="⚡", layout="wide")
    cached_example = st.cache_data(show_spinner=False)(example_frames)
    cached_zip = st.cache_data(show_spinner=False)(example_zip)

    st.title("Energy anomaly detection for manufacturing")
    st.markdown(
        "Upload machine power data (and, ideally, production events and unit counts) and see "
        "the energy anomalies that two detectors find, **which** detector found each one, and "
        "the **detection limits** that apply to your own data. "
        f"Method: [paper 1]({PAPER1}), [paper 2]({PAPER2}) · [Documentation]({DOCS}) · "
        f"[Source code]({REPO}). Choose an example or upload files in the sidebar.")

    with st.sidebar:
        st.header("1. Data")
        source = st.radio("Data", list(SOURCES), format_func=SOURCES.get, key="source",
                          label_visibility="collapsed")
        files = {}
        tz = None
        unit = "kW"
        cmap: Dict[str, str] = {}
        if source == "upload":
            st.caption(f"Format: [input format guide]({DOCS}input-format/). "
                       "Files are analysed in memory and not saved by this app.")
            files["power"] = st.file_uploader("power.csv (required)", type=["csv"], key="power")
            files["events"] = st.file_uploader("events.csv (recommended)", type=["csv"], key="events")
            files["production"] = st.file_uploader("production.csv (optional)", type=["csv"],
                                                   key="production")
            files["grid"] = st.file_uploader("grid.csv (optional)", type=["csv"], key="grid")
            with st.expander("Reading options"):
                tz_choice = st.selectbox("Time zone of timestamps without offset", TIMEZONES,
                                         key="tz")
                tz = None if tz_choice.startswith("(") else tz_choice
                unit = st.radio("Power unit", ["kW", "W"], horizontal=True, key="unit")
                st.caption("Different column names? Give yours here:")
                for canon in ("timestamp", "machine_id", "power_kw", "event", "units"):
                    v = st.text_input(canon, value="", key=f"map_{canon}", placeholder=canon)
                    if v.strip() and v.strip() != canon:
                        cmap[canon] = v.strip()
            st.download_button("Download example files (zip)", cached_zip("synthetic"),
                               file_name="cimonitor_example_week.zip", mime="application/zip",
                               help="The synthetic example week, as a template for your own files.")
        st.header("2. Settings")
        profile = st.radio("Detector operating point", list(PROFILES), key="profile",
                           format_func=lambda p: {"real": "real (h = 2 / 4, recommended)",
                                                  "paper": "paper (h = 1 / 2, more sensitive)"}[p])
        ef = st.number_input("Grid factor if no grid.csv (g CO₂e/kWh)", min_value=0.0,
                             max_value=2000.0, value=float(DEFAULT_EF_G_PER_KWH), step=10.0,
                             key="ef")
        st.divider()
        st.caption("Public demo: files you upload are sent to the server running this app, "
                   "analysed in memory and not stored by the app. For real plant data, run it on "
                   "your own computer: `pip install \"ci-monitoring-simulation[app]\"` then "
                   "`cimonitor app`.")
        st.caption(f"cimonitoring {__version__} · research software; detectors evaluated on "
                   "simulated and semi-synthetic data, not yet validated in a production plant.")

    # ---- inputs ----
    truth = None
    if source == "upload":
        if files.get("power") is None:
            st.info("Upload **power.csv** in the sidebar to start, or choose an example. "
                    f"The [input format guide]({DOCS}input-format/) shows the columns.")
            return
        try:
            frames = {k: read_upload(f) for k, f in files.items()}
        except Exception as exc:
            st.error(f"Could not read a file as CSV: {exc}")
            return
    else:
        with st.spinner("Preparing the example week…"):
            ex = cached_example(source)
        frames = {k: ex[k] for k in ("power", "events", "production", "grid")}
        truth = ex["faults"]
        if source == "brillinger":
            from ..brillinger import ATTRIBUTION
            st.caption(f"Semi-synthetic: {ATTRIBUTION} Shift schedule, auxiliary load, unit "
                       "counts and the injected faults are modelled.")
        else:
            st.caption("Synthetic: generated by the papers' calibrated simulator, with two "
                       "injected faults (ground truth below).")

    with st.spinner("Running both detectors…"):
        try:
            result = analyse(frames, profile=profile, timezone=tz, power_unit=unit,
                             emission_factor=ef, column_map=cmap)
        except InputError as exc:
            st.error("The files cannot be analysed:\n\n" +
                     "\n".join(f"- {i}" for i in exc.issues))
            return
        except Exception as exc:
            st.error(f"Analysis failed: {type(exc).__name__}: {exc}")
            return

    an = result.anomalies
    kwh = sum(a.excess_kwh for a in an if math.isfinite(a.excess_kwh))
    kg = sum(a.excess_kg_co2e for a in an if math.isfinite(a.excess_kg_co2e))
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Machines", len(result.machines))
    c2.metric("Anomalies", len(an))
    c3.metric("Excess energy", f"{kwh:,.1f} kWh")
    c4.metric("Excess emissions", f"{kg:,.1f} kg CO₂e")

    warnings = [str(i) for i in result.plant.issues]
    if warnings:
        with st.expander(f"Notes on the input data ({len(warnings)})", expanded=source == "upload"):
            for w in warnings:
                st.markdown(f"- {w}")

    page = render_report(result, inputs=[SOURCES[source]])
    tab_rep, tab_an, tab_lim = st.tabs(["Report", "Anomalies" + (" vs. injected faults" if truth
                                                                  is not None else ""),
                                        "Detection limits"])
    with tab_rep:
        st.caption("Energy per unit while producing, both baselines and the alarm periods of each "
                   f"detector, per machine. [How to read this]({DOCS}report/)")
        _embed_html(st, page, report_height(result))
    with tab_an:
        table = anomalies_table(result, truth)
        if table.empty:
            st.success("No detector raised an alarm. That means no excess above the detection "
                       "limits was seen (see the Detection limits tab), not that there was none.")
        else:
            st.dataframe(table, hide_index=True)
            st.caption("An anomaly groups the alarms of either detector that are separated by "
                       "less than 90 min of alarm-free production. Excess is estimated against "
                       f"the event-anchored baseline. [How to read this]({DOCS}report/)")
        if truth is not None:
            st.markdown("**Injected faults (ground truth of the example)**")
            st.dataframe(truth_table(truth), hide_index=True)
    with tab_lim:
        st.dataframe(limits_table(result), hide_index=True)
        st.markdown(
            "- **Event-anchored detector:** a sustained excess below *k* = 10 % of the machine's "
            "healthy baseline is not detected, by construction; close to that floor, alarms "
            "take longer.\n"
            "- **Conventional rolling-baseline detector:** flags an excess above 25 % of its "
            "rolling 60-min baseline held for at least 3 min; a fault that builds up slowly is "
            "absorbed into the baseline and can be missed altogether.")

    d1, d2 = st.columns(2)
    d1.download_button("Download the report (HTML)", page.encode("utf-8"),
                       file_name="energy_anomaly_report.html", mime="text/html")
    d2.download_button("Download the anomalies (CSV)",
                       result.anomalies_frame().to_csv(index=False).encode("utf-8"),
                       file_name="anomalies.csv", mime="text/csv")
