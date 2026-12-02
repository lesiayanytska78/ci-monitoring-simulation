"""Tests for cimonitoring.io (plant-data reader) and cimonitoring.examples.

The end-to-end tests run both detectors on the synthetic example week, whose
injected faults are known, and check that the reader turns plant CSVs into
observation frames on which the detectors behave as in the papers.
"""
import numpy as np
import pandas as pd
import pytest

import cimonitoring as ci
from cimonitoring.examples import make_example_week, write_example_week
from cimonitoring.io import InputError, load_plant_data, anchored_config, conventional_config
from cimonitoring.monitoring import detect
from cimonitoring.monitoring_anchored import detect_anchored

TZ = "Europe/Berlin"


# ----------------------------------------------------------------------
# helpers
# ----------------------------------------------------------------------
@pytest.fixture(scope="module")
def week():
    return make_example_week(seed=42)


@pytest.fixture(scope="module")
def plant(week):
    return load_plant_data(week["power"], events=week["events"],
                           production=week["production"], grid=week["grid"])


def _power_day(kw_prod=5.0, kw_idle=2.5, minutes=8 * 60, step_s=60, machine="M1",
               start="2026-03-02T06:00:00+01:00", seed=0):
    """Simple synthetic power file: 50 min producing / 10 min idle, repeated."""
    rng = np.random.default_rng(seed)
    t = pd.date_range(start, periods=int(minutes * 60 / step_s), freq=f"{step_s}s")
    mins = (np.arange(len(t)) * step_s // 60) % 60
    prod = mins < 50
    kw = np.where(prod, kw_prod, kw_idle) * (1 + 0.02 * rng.standard_normal(len(t)))
    df = pd.DataFrame({"timestamp": [x.isoformat() for x in t], "machine_id": machine,
                       "power_kw": kw.round(4)})
    return df, t, prod


def _events_for(t, prod, machine="M1"):
    rows = [(t[0], "shift_start")]
    prev = None
    for ti, p in zip(t, prod):
        if p != prev:
            rows.append((ti, "job_start" if p else "job_end"))
            prev = p
    return pd.DataFrame({"timestamp": [r[0].isoformat() for r in rows],
                         "machine_id": machine, "event": [r[1] for r in rows]})


def _messages(exc_or_plant, level=None):
    issues = exc_or_plant.issues
    return " | ".join(str(i) for i in issues if level is None or i.level == level)


def _episodes(obs, level=1):
    on = obs["alert_level"].values >= level
    starts = np.flatnonzero(on & ~np.r_[False, on[:-1]])
    return [obs["time"].iloc[i].tz_convert(TZ) for i in starts]


# ----------------------------------------------------------------------
# reading and validation
# ----------------------------------------------------------------------
def test_minimal_power_only_loads_with_warnings():
    df, t, prod = _power_day()
    plant = load_plant_data(df)
    m = plant.machines["M1"]
    assert m.state_source == "inferred"
    assert m.intensity_unit == "kW while producing"
    assert m.anchor_times_s == ()
    msg = _messages(plant, "warning")
    assert "inferred from power" in msg and "anchors once" in msg
    # inferred production matches the truth for most samples
    agree = (m.obs["state"].values == "PRODUCTION") == prod
    assert agree.mean() > 0.9
    # per-hour intensity is the average power while producing
    assert np.nanmedian(m.obs["ci_per_piece_kg_obs"]) == pytest.approx(5.0, rel=0.05)


def test_missing_column_error_lists_found_columns_and_map_hint():
    df, _, _ = _power_day()
    df = df.rename(columns={"power_kw": "kW"})
    with pytest.raises(InputError) as e:
        load_plant_data(df)
    msg = str(e.value)
    assert 'missing column "power_kw"' in msg and "Found: timestamp, machine_id, kW" in msg
    assert "--map power_kw=" in msg


def test_column_map_renames():
    df, _, _ = _power_day()
    df = df.rename(columns={"power_kw": "Leistung_kW", "machine_id": "Asset"})
    plant = load_plant_data(df, column_map={"power_kw": "Leistung_kW", "machine_id": "Asset"})
    assert "M1" in plant.machines


def test_bad_timestamp_reports_row():
    df, _, _ = _power_day()
    df.loc[5, "timestamp"] = "04/03/2026 6:00"
    with pytest.raises(InputError) as e:
        load_plant_data(df)
    assert "row 7" in str(e.value) and "ISO 8601" in str(e.value)


def test_naive_timestamps_need_timezone():
    df, _, _ = _power_day()
    df["timestamp"] = df["timestamp"].str[:19]
    with pytest.raises(InputError) as e:
        load_plant_data(df)
    assert "--timezone" in str(e.value)
    plant = load_plant_data(df, timezone=TZ)
    first = plant.machines["M1"].obs["time"].iloc[0]
    assert first == pd.Timestamp("2026-03-02T05:00:00Z")


def test_mixed_offsets_is_an_error():
    df, _, _ = _power_day()
    df.loc[3, "timestamp"] = df.loc[3, "timestamp"][:19]
    with pytest.raises(InputError, match="some timestamps have a UTC offset"):
        load_plant_data(df)


def test_duplicates_are_an_error():
    df, _, _ = _power_day()
    df = pd.concat([df, df.iloc[[10]]], ignore_index=True)
    with pytest.raises(InputError, match="duplicate rows"):
        load_plant_data(df)


def test_unknown_event_is_an_error():
    df, t, prod = _power_day()
    ev = _events_for(t, prod)
    ev.loc[2, "event"] = "start"
    with pytest.raises(InputError) as e:
        load_plant_data(df, events=ev)
    assert 'unknown event "start"' in str(e.value) and "job_start" in str(e.value)


def test_all_errors_reported_together():
    df, t, prod = _power_day()
    df.loc[5, "timestamp"] = "yesterday"
    ev = _events_for(t, prod)
    ev.loc[2, "event"] = "start"
    with pytest.raises(InputError) as e:
        load_plant_data(df, events=ev)
    files = {i.file for i in e.value.issues}
    assert files == {"power.csv", "events.csv"}


def test_watts_are_suspected_and_converted():
    df, _, _ = _power_day()
    df["power_kw"] = df["power_kw"] * 1000
    plant = load_plant_data(df)
    assert "look like watts" in _messages(plant, "warning")
    plant = load_plant_data(df, power_unit="W")
    assert "look like watts" not in _messages(plant)
    m = plant.machines["M1"]
    assert np.nanmax(m.obs["total_kw_obs"]) < 10


def test_negative_power_clipped_with_warning():
    df, _, _ = _power_day()
    df.loc[df.index[::20], "power_kw"] = -1.0
    plant = load_plant_data(df)
    assert "regenerative braking" in _messages(plant, "warning")
    assert np.nanmin(plant.machines["M1"].obs["total_kw_obs"]) >= 0


def test_long_gap_is_nodata_short_gap_interpolated():
    df, _, _ = _power_day()
    df = df.drop(index=range(100, 103)).drop(index=range(200, 260))   # 3 min, 60 min
    plant = load_plant_data(df)
    st = plant.machines["M1"].obs["state"].values
    assert (st == "NODATA").sum() == 60
    assert "gap(s) longer than 5 min" in _messages(plant, "warning")


def test_fast_sampling_is_averaged_to_one_minute():
    df, _, _ = _power_day(step_s=10, minutes=4 * 60)
    plant = load_plant_data(df)
    m = plant.machines["M1"]
    assert m.native_interval_s == 10
    assert (m.obs["t_s"].diff().dropna() == 60).all()
    assert "median interval" not in _messages(plant)


def test_coarse_sampling_warns_and_too_coarse_is_rejected():
    df, _, _ = _power_day(step_s=300, minutes=16 * 60)
    plant = load_plant_data(df)
    assert "median interval 5.0 min" in _messages(plant, "warning")
    assert plant.machines["M1"].obs["state"].ne("NODATA").mean() > 0.95
    df, _, _ = _power_day(step_s=1800, minutes=48 * 60)
    with pytest.raises(InputError, match="coarser than 15 min"):
        load_plant_data(df)


def test_channels_are_summed():
    df, _, _ = _power_day()
    a = df.assign(channel="spindle", power_kw=df["power_kw"] * 0.4)
    b = df.assign(channel="auxiliary", power_kw=df["power_kw"] * 0.6)
    plant = load_plant_data(pd.concat([a, b], ignore_index=True))
    m = plant.machines["M1"]
    assert m.channels == ("auxiliary", "spindle")
    ref = load_plant_data(df).machines["M1"].obs["total_kw_obs"].values
    assert np.allclose(m.obs["total_kw_obs"].values, ref, atol=1e-3)


def test_cumulative_energy_counter():
    df, _, _ = _power_day()
    one = load_plant_data(df).machines["M1"].obs["total_kw_obs"].values
    kwh = np.cumsum(df["power_kw"].values / 60.0)
    cum = df.drop(columns="power_kw").assign(energy_kwh=kwh)
    m = load_plant_data(cum, cumulative_energy=True).machines["M1"]
    assert np.nanmedian(m.obs["total_kw_obs"]) == pytest.approx(np.nanmedian(one), rel=0.02)


def test_cumulative_units_match_interval_units(week):
    prod = week["production"]
    cum = prod.copy()
    cum["units"] = cum.groupby("machine_id")["units"].cumsum()
    a = load_plant_data(week["power"], events=week["events"], production=prod)
    b = load_plant_data(week["power"], events=week["events"], production=cum,
                        cumulative_units=True)
    for m in a.machines:
        x = a.machines[m].obs["ci_per_piece_kg_obs"]
        y = b.machines[m].obs["ci_per_piece_kg_obs"]
        assert np.nanmedian(x) == pytest.approx(np.nanmedian(y), rel=0.01)


def test_events_for_unknown_machine_warn():
    df, t, prod = _power_day()
    ev = pd.concat([_events_for(t, prod), _events_for(t, prod, machine="M9")])
    plant = load_plant_data(df, events=ev)
    assert 'machine "M9" has events but no power data' in _messages(plant, "warning")


def test_too_little_history_skips_machine_or_errors():
    df, _, _ = _power_day(minutes=15)
    with pytest.raises(InputError, match="no machine has enough usable data"):
        load_plant_data(df)
    big, _, _ = _power_day(machine="M2")
    plant = load_plant_data(pd.concat([df, big], ignore_index=True))
    assert list(plant.machines) == ["M2"]
    assert "Machine skipped" in _messages(plant, "warning")


def test_dst_repeated_hour_dropped_with_warning():
    t = pd.date_range("2026-10-25T00:00:00", "2026-10-25T05:59:00", freq="min")
    naive = [x.strftime("%Y-%m-%dT%H:%M:%S") for x in t]
    df = pd.DataFrame({"timestamp": naive, "machine_id": "M1", "power_kw": 5.0})
    plant = load_plant_data(df, timezone=TZ)
    assert "daylight-saving" in _messages(plant, "warning")


# ----------------------------------------------------------------------
# events -> state and anchors
# ----------------------------------------------------------------------
def test_events_drive_state_and_anchors():
    df, t, prod = _power_day()
    ev = _events_for(t, prod)
    ev = pd.concat([ev, pd.DataFrame({"timestamp": [t[130].isoformat()], "machine_id": "M1",
                                      "event": ["maintenance_done"]})])
    m = load_plant_data(df, events=ev).machines["M1"]
    assert m.state_source == "events"
    assert ((m.obs["state"].values == "PRODUCTION") == prod).all()
    assert m.anchor_times_s == (0.0, 130 * 60.0)
    assert m.anchor_gated == (True, False)
    cfg = anchored_config(m)
    assert cfg.anchor_mode == "events" and cfg.cusum_h_warn == 2.0 and cfg.cusum_h_crit == 4.0
    assert anchored_config(m, "paper").cusum_h_warn == 1.0
    with pytest.raises(ValueError):
        anchored_config(m, "fast")


def test_events_anchor_mode_reproduces_shift_start_when_single_anchor():
    """One anchor at the first production sample == the published shift_start mode."""
    sub = ci.inject_anomalies(ci.simulate_work_center(ci.Config(seed=3)), ci.AnomalyConfig([
        ci.AnomalySpec(onset_hour=11, duration_minutes=180, magnitude_kw=1.0,
                       onset_profile="ramp", onset_ramp_seconds=5400)]))
    ef = ci.CarbonConfig().static_emission_factor_kg_per_kwh
    base = ci.run_monitoring_anchored(sub, ci.AnchoredMonitorConfig(), ef)
    first = float(base.loc[base["state"] == "PRODUCTION", "t_s"].iloc[0])
    ev = ci.run_monitoring_anchored(sub, ci.AnchoredMonitorConfig(
        anchor_mode="events", anchor_times_s=(first - 30.0,), anchor_gated=(False,)), ef)
    assert np.array_equal(base["alert_level"].values, ev["alert_level"].values)


def test_health_gate_rejects_faulty_shift_start_but_not_maintenance():
    obs = pd.DataFrame({"t_s": np.arange(600) * 60.0, "state": "PRODUCTION"})
    ci_v = np.ones(600)
    ci_v[300:] = 1.3                     # fault present from minute 300 on
    obs["ci_per_piece_kg_obs"] = ci_v
    gated = ci.AnchoredMonitorConfig(anchor_mode="events", anchor_times_s=(0.0, 400 * 60.0),
                                     anchor_gated=(True, True))
    B = ci.held_baseline(obs, gated)
    assert B[-1] == pytest.approx(1.0)       # gated shift_start refused
    maint = ci.AnchoredMonitorConfig(anchor_mode="events", anchor_times_s=(0.0, 400 * 60.0),
                                     anchor_gated=(True, False))
    B = ci.held_baseline(obs, maint)
    assert B[-1] == pytest.approx(1.3)       # maintenance_done always accepted


# ----------------------------------------------------------------------
# example week, end to end
# ----------------------------------------------------------------------
def test_example_files_roundtrip(tmp_path):
    paths = write_example_week(tmp_path)
    assert set(paths) == {"power", "events", "production", "grid", "faults"}
    plant = load_plant_data(paths["power"], events=paths["events"],
                            production=paths["production"], grid=paths["grid"])
    assert not plant.warnings
    assert set(plant.machines) == {"CNC-07", "CNC-12"}


def test_example_week_loads_cleanly(plant):
    assert not plant.issues
    for m in plant.machines.values():
        assert m.intensity_unit == "kWh/unit" and m.state_source == "events"
        assert m.native_interval_s == 60
    assert plant.machines["CNC-12"].channels == ("auxiliary", "spindle")
    a = plant.machines["CNC-07"]
    assert len(a.anchor_times_s) == 6 and a.anchor_gated.count(False) == 1


def test_grid_is_for_reporting_only(week, plant):
    """Detection input must not change with the grid file (decision D2)."""
    flat = load_plant_data(week["power"], events=week["events"], production=week["production"])
    for m in plant.machines:
        a = plant.machines[m].obs
        b = flat.machines[m].obs
        assert np.allclose(a["ci_per_piece_kg_obs"], b["ci_per_piece_kg_obs"], equal_nan=True)
        assert not np.allclose(a["emissions_kg_window"], b["emissions_kg_window"])


def test_slow_leak_caught_by_anchored_missed_by_conventional(plant):
    """CNC-07: slow ramp from Wed 08:00, repaired before the Friday shift."""
    m = plant.machines["CNC-07"]
    anch = detect_anchored(m.obs.copy(), anchored_config(m))
    conv = detect(m.obs.copy(), conventional_config(m))
    eps = _episodes(anch)
    start = pd.Timestamp("2026-03-04T08:00:00+01:00")
    end = pd.Timestamp("2026-03-06T05:45:00+01:00")
    assert eps, "anchored detector missed the slow leak"
    assert all(start <= e < end for e in eps), "anchored false alarm outside the fault"
    assert eps[0] - start < pd.Timedelta(hours=6)
    # gated shift_start on Thursday refused, so alarms continue on Thursday
    assert any(e.day == 5 for e in eps)
    # the conventional detector absorbs the ramp into its rolling baseline
    assert not [e for e in _episodes(conv, 2) if start <= e < end]


def test_step_fault_caught_by_both(plant):
    """CNC-12: +1.5 kW step, Tue 10:00-13:00."""
    m = plant.machines["CNC-12"]
    start = pd.Timestamp("2026-03-03T10:00:00+01:00")
    end = pd.Timestamp("2026-03-03T13:00:00+01:00")
    anch = _episodes(detect_anchored(m.obs.copy(), anchored_config(m)))
    conv = _episodes(detect(m.obs.copy(), conventional_config(m)))
    assert anch and all(start <= e < end for e in anch)
    assert anch[0] - start < pd.Timedelta(minutes=30)
    assert any(start <= e < end for e in conv)


def test_example_week_is_deterministic():
    a = make_example_week(seed=5)
    b = make_example_week(seed=5)
    for k in a:
        pd.testing.assert_frame_equal(a[k], b[k])
