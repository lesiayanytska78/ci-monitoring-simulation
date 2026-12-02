"""Tests for cimonitoring.analysis, cimonitoring.report and the cimonitor command."""
import json
import re
import subprocess
import sys

import numpy as np
import pandas as pd
import pytest

import cimonitoring as ci
from cimonitoring.analysis import _episodes
from cimonitoring.cli import EXIT_INPUT, EXIT_OK, main
from cimonitoring.examples import write_example_week


@pytest.fixture(scope="module")
def demo(tmp_path_factory):
    return write_example_week(tmp_path_factory.mktemp("demo"))


@pytest.fixture(scope="module")
def result(demo):
    plant = ci.load_plant_data(demo["power"], events=demo["events"],
                               production=demo["production"], grid=demo["grid"])
    return ci.analyse_plant(plant)


def test_episode_merging_counts_only_production_time():
    alarm = np.zeros(400, bool)
    alarm[10:20] = alarm[300:310] = True
    idle = np.zeros(400, bool)                  # nothing produced in between
    assert _episodes(alarm, idle, 90) == [(10, 309)]
    prod = np.ones(400, bool)                   # 280 min of production in between
    assert _episodes(alarm, prod, 90) == [(10, 19), (300, 309)]
    assert _episodes(np.zeros(5, bool), prod[:5], 90) == []


def test_anomalies_match_injected_faults(result, demo):
    truth = pd.read_csv(demo["faults"])
    by_machine = {}
    for a in result.anomalies:
        by_machine.setdefault(a.machine_id, []).append(a)
    for _, f in truth.iterrows():
        start, end = pd.Timestamp(f.start), pd.Timestamp(f.end)
        hits = [a for a in by_machine[f.machine_id] if a.start < end and a.end >= start]
        assert len(hits) == 1, f"{f.machine_id}: expected one anomaly over the fault"
        a = hits[0]
        assert a.anchored_first is not None
        # excess estimated against the held baseline is close to the injected size
        assert a.excess_kw == pytest.approx(f.magnitude_kw, rel=0.25)
    leak = [a for a in by_machine["CNC-07"]][0]
    assert leak.detected_by == "event-anchored only" and leak.peak == 2
    step = [a for a in by_machine["CNC-12"] if a.detected_by == "both"][0]
    assert step.channel == "auxiliary"
    # the event-anchored detector raises nothing outside the injected faults
    for a in result.anomalies:
        if a.anchored_first is not None:
            f = truth[truth.machine_id == a.machine_id].iloc[0]
            assert pd.Timestamp(f.start) <= a.anchored_first < pd.Timestamp(f.end)


def test_detection_limits(result):
    lim = result.machines["CNC-07"].limits
    assert lim.k_frac == 0.10
    assert lim.anchored_floor == pytest.approx(0.10 * lim.baseline)
    assert 4.0 < lim.production_kw < 6.5
    assert lim.conv_floor_kw == pytest.approx(0.25 * lim.production_kw)


def test_anomalies_frame_columns(result):
    df = result.anomalies_frame()
    assert len(df) == len(result.anomalies)
    assert {"machine_id", "start", "detected_by", "excess_kwh", "excess_kg_co2e"} <= set(df)
    assert df["start"].str.endswith("+01:00").all()     # input time zone kept


def test_report_is_self_contained_and_lists_everything(result):
    page = ci.render_report(result, inputs=["power.csv"])
    assert page.startswith("<!doctype html>")
    assert not re.search(r'<(script|link|img)[^>]+(src|href)="https?:', page)
    for m in ("CNC-07", "CNC-12"):
        assert f'id="m-{m}"' in page
    assert "Detection limits on this machine" in page
    assert "10.1007/s00170-026-19464-w" in page and "10.1007/s00170-026-18713-2" in page
    data = json.loads(re.search(r'<script id="report-data" type="application/json">(.*?)</script>',
                                page, re.S).group(1))
    assert {c["id"] for c in data["charts"]} == {"CNC-07", "CNC-12"}
    c = data["charts"][0]
    assert len(c["t"]) == len(c["y"]) == len(c["ba"]) == len(c["la"])
    assert data["tzoffset"] == 60


def test_report_escapes_machine_names(tmp_path):
    t = pd.date_range("2026-03-02T06:00:00Z", periods=240, freq="min")
    kw = np.where((np.arange(240) % 60) < 50, 5.0, 2.0)
    df = pd.DataFrame({"timestamp": [x.isoformat() for x in t],
                       "machine_id": "<b>M&1</b>", "power_kw": kw})
    res = ci.analyse_plant(ci.load_plant_data(df))
    page = ci.render_report(res)
    assert "<b>M&1</b>" not in page.split('<script id="report-data"')[0]
    assert "&lt;b&gt;M&amp;1&lt;/b&gt;" in page


def test_cli_run_writes_report_and_csv(demo, tmp_path, capsys):
    rep, csv = tmp_path / "r.html", tmp_path / "a.csv"
    code = main(["run", "--power", str(demo["power"]), "--events", str(demo["events"]),
                 "--production", str(demo["production"]), "--grid", str(demo["grid"]),
                 "--report", str(rep), "--anomalies-csv", str(csv)])
    assert code == EXIT_OK
    assert rep.read_text().count("<section") >= 3
    out = capsys.readouterr().out
    assert "2 machine(s) analysed" in out and "event-anchored only" in out
    assert len(pd.read_csv(csv)) >= 2


def test_cli_reports_input_errors(tmp_path, capsys):
    bad = tmp_path / "power.csv"
    bad.write_text("time,machine,kW\n2026-03-02T06:00:00Z,M1,5\n")
    code = main(["run", "--power", str(bad), "--report", str(tmp_path / "r.html")])
    assert code == EXIT_INPUT
    err = capsys.readouterr().err
    assert 'missing columns "timestamp", "machine_id", "power_kw"' in err and "--map" in err
    assert not (tmp_path / "r.html").exists()


def test_cli_map_timezone_and_watts(tmp_path, capsys):
    t = pd.date_range("2026-03-02 06:00", periods=300, freq="min")
    kw = np.where((np.arange(300) % 60) < 50, 5000.0, 2000.0)
    f = tmp_path / "p.csv"
    pd.DataFrame({"Zeit": t.strftime("%Y-%m-%dT%H:%M:%S"), "Anlage": "M1", "Leistung": kw}).to_csv(f, index=False)
    code = main(["run", "--power", str(f), "--map", "timestamp=Zeit", "--map", "machine_id=Anlage",
                 "--map", "power_kw=Leistung", "--timezone", "Europe/Berlin", "--power-unit", "W",
                 "--report", str(tmp_path / "r.html"), "-q"])
    assert code == EXIT_OK
    assert capsys.readouterr().err == ""


def test_cli_bad_map_and_flag_combination(tmp_path):
    with pytest.raises(SystemExit):
        main(["run", "--power", "x.csv", "--map", "power_kw"])
    with pytest.raises(SystemExit):
        main(["run", "--power", "x.csv", "--cumulative"])


def test_cli_example_and_module_entry(tmp_path):
    assert main(["example", str(tmp_path / "ex")]) == EXIT_OK
    assert (tmp_path / "ex" / "faults.csv").exists()
    r = subprocess.run([sys.executable, "-m", "cimonitoring", "--version"],
                       capture_output=True, text=True)
    assert r.returncode == 0 and r.stdout.startswith("cimonitor ")


# ----------------------------------------------------------------------
# Brillinger dataset reader (structure fixture; the dataset is not shipped)
# ----------------------------------------------------------------------
def _fake_job(path, seconds, kw):
    from cimonitoring.brillinger import SAMPLES_PER_SECOND, SPINDLE_POWER_COLUMN
    rows = []
    for i in range(seconds * SAMPLES_PER_SECOND):
        r = [0.0] * (SPINDLE_POWER_COLUMN + 3)
        r[SPINDLE_POWER_COLUMN] = kw * 1000.0 if i % 2 else -200.0     # W, with regen
        rows.append(r)
    path.write_text(json.dumps({"Payload": [{"HFData": rows[:len(rows) // 2]},
                                            {"HFData": rows[len(rows) // 2:]}, {"LFData": []}]}))


def test_brillinger_reader_json_and_npz(tmp_path):
    from cimonitoring.brillinger import load_profiles
    raw = tmp_path / "Raw Datasets (.json)" / "Al"
    raw.mkdir(parents=True)
    _fake_job(raw / "job_a.json", 8, 2.0)
    _fake_job(raw / "job_b.json", 3, 2.0)            # too short, dropped
    (raw / "machine_config.json").write_text("{}")   # ignored
    (raw / "broken.json").write_text("{not json")    # ignored
    prof = load_profiles(str(tmp_path / "Raw Datasets (.json)"))
    assert list(prof) == ["job_a"]
    assert len(prof["job_a"]) == 8
    assert prof["job_a"] == pytest.approx(1.0)       # regen clipped to 0, then averaged
    np.savez(tmp_path / "p.npz", **prof)
    assert list(load_profiles(str(tmp_path / "p.npz"))) == ["job_a"]
    with pytest.raises(FileNotFoundError):
        load_profiles(str(tmp_path / "empty_dir_that_does_not_exist"))


def test_example_week_with_measured_profiles():
    rng = np.random.default_rng(0)
    profiles = {"a": 0.9 + 3.0 * (rng.random(120) < 0.5), "b": 1.0 + 2.5 * (rng.random(200) < 0.6)}
    week = make_example_week_profiles(profiles)
    plant = ci.load_plant_data(week["power"], events=week["events"], production=week["production"])
    res = ci.analyse_plant(plant)
    leak = [a for a in res.anomalies if a.machine_id == "CNC-07" and a.anchored_first is not None]
    assert leak and leak[0].anchored_first.day in (4, 5)


def make_example_week_profiles(profiles):
    from cimonitoring.examples import make_example_week
    return make_example_week(seed=42, profiles=profiles)
