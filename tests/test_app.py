"""Tests for the Streamlit web app (cimonitoring.app) and the bundled Brillinger data."""
import io
import zipfile

import numpy as np
import pandas as pd
import pytest

import cimonitoring as ci
from cimonitoring.app import main as appmod
from cimonitoring.brillinger import ATTRIBUTION, bundled_profiles


def test_bundled_brillinger_profiles():
    prof = bundled_profiles()
    assert len(prof) == 5 and all(len(v) > 5 for v in prof.values())
    assert all(np.nanmin(v) >= 0 for v in prof.values())          # regen clipped
    assert "10.17632/gtvvwmz7r7.2" in ATTRIBUTION and "CC BY 4.0" in ATTRIBUTION


@pytest.mark.parametrize("kind", ["synthetic", "brillinger"])
def test_examples_find_the_injected_faults(kind):
    ex = appmod.example_frames(kind)
    res = appmod.analyse(ex)
    table = appmod.anomalies_table(res, ex["faults"])
    hits = table[table["Injected fault?"] == "yes"]
    assert set(hits["Machine"]) == {"CNC-07", "CNC-12"}
    leak = hits[hits["Machine"] == "CNC-07"]
    assert (leak["Event-anchored first alarm"] != "").all()


def test_upload_path_with_renamed_columns_watts_and_timezone():
    ex = appmod.example_frames("synthetic")
    p = ex["power"].rename(columns={"power_kw": "Leistung", "timestamp": "Zeit"})
    p["Leistung"] = (p["Leistung"].astype(float) * 1000).astype(str)
    p["Zeit"] = p["Zeit"].str.slice(0, 19)                         # drop the offset
    buf = io.BytesIO(p.to_csv(index=False).encode())
    frames = {"power": appmod.read_upload(buf), "events": None, "production": None, "grid": None}
    res = appmod.analyse(frames, timezone="Europe/Berlin", power_unit="W",
                         column_map={"power_kw": "Leistung", "timestamp": "Zeit"})
    assert set(res.machines) == {"CNC-07", "CNC-12"}
    lim = appmod.limits_table(res)
    assert list(lim["Machine"]) == ["CNC-07", "CNC-12"]
    assert (lim["Typical power while producing (kW)"] < 10).all()


def test_upload_errors_are_input_errors():
    bad = pd.DataFrame({"time": ["x"], "kW": ["1"]})
    with pytest.raises(ci.InputError):
        appmod.analyse({"power": bad})


def test_example_zip_is_a_usable_template():
    data = appmod.example_zip("synthetic")
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        assert {"power.csv", "events.csv", "production.csv", "grid.csv", "faults.csv"} <= set(z.namelist())
        power = pd.read_csv(z.open("power.csv"), dtype=str, keep_default_na=False)
    assert ci.load_plant_data(power).machines


# ----------------------------------------------------------------------
# the page itself, through Streamlit's test harness
# ----------------------------------------------------------------------
def _run(source=None, profile=None):
    st_testing = pytest.importorskip("streamlit.testing.v1")
    at = st_testing.AppTest.from_file(str(appmod.__file__).replace("main.py", "streamlit_app.py"),
                                      default_timeout=120)
    at.run()
    if source:
        at.sidebar.radio(key="source").set_value(source).run()
    if profile:
        at.sidebar.radio(key="profile").set_value(profile).run()
    return at


def test_page_default_example():
    at = _run()
    assert not at.exception
    metrics = {m.label: m.value for m in at.metric}
    assert metrics["Machines"] == "2" and int(metrics["Anomalies"]) >= 2
    assert any("Injected fault?" in df.value.columns for df in at.dataframe)


def test_page_brillinger_and_paper_profile():
    at = _run("brillinger", "paper")
    assert not at.exception
    assert any("CC BY 4.0" in c.value for c in at.caption)


def test_page_upload_without_files_explains_what_to_do():
    at = _run("upload")
    assert not at.exception
    assert any("power.csv" in i.value for i in at.info)
