"""Tests for cimonitoring.connectors (OPC UA / MQTT recorder).

No plant is needed: OPC UA tests run against an in-process asyncua server, MQTT
tests against the message handler directly and, when amqtt is installed, an
in-process broker. Tests that need an optional library are skipped without it.
"""
import ast
import asyncio
import datetime as dt
import pathlib
import socket
import threading

import numpy as np
import pandas as pd
import pytest

pytest.importorskip("yaml")
import cimonitoring as ci  # noqa: E402
from cimonitoring.connectors import (ConfigError, CsvWriter, Sink, load_config,  # noqa: E402
                                     load_recorded)
from cimonitoring.connectors.config import normalise_value  # noqa: E402
from cimonitoring.cli import EXIT_INPUT, EXIT_OK, main  # noqa: E402

UTC = dt.timezone.utc
PKG = pathlib.Path(ci.__file__).parent / "connectors"


def T(h, m=0, s=0, day=3):
    return dt.datetime(2026, 3, day, h, m, s, tzinfo=UTC)


def _cfg(extra=None, **machine):
    raw = {"timezone": "Europe/Berlin",
           "sources": [{"name": "plc", "type": "opcua", "endpoint": "opc.tcp://127.0.0.1:4840",
                        "security": "None"}],
           "machines": {"M1": machine or {"power": {"source": "plc", "node": "ns=2;s=P", "unit": "W"},
                                          "state": {"source": "plc", "node": "ns=2;s=R", "running": True},
                                          "units": {"source": "plc", "node": "ns=2;s=C", "cumulative": True},
                                          "events": [{"source": "plc", "node": "ns=2;s=MD",
                                                      "on": {True: "maintenance_done"}}]}}}
    raw.update(extra or {})
    return load_config(raw)


def _sink(tmp_path, cfg=None, connect=True):
    cfg = cfg or _cfg()
    sink = Sink(cfg, CsvWriter(tmp_path, cfg.timezone))
    if connect:
        for s in cfg.sources:
            sink.on_connect(s)
    return sink


def _item(cfg, kind):
    return next(i for i in cfg.items if i.kind == kind)


def _read(tmp_path, kind):
    files = sorted(pathlib.Path(tmp_path).glob(f"*/{kind}.csv"))
    return pd.concat([pd.read_csv(f, dtype=str, keep_default_na=False) for f in files],
                     ignore_index=True) if files else pd.DataFrame()


# ----------------------------------------------------------------------
# configuration
# ----------------------------------------------------------------------
def test_config_yaml_keeps_off_and_on_as_text(tmp_path):
    f = tmp_path / "plant.yaml"
    f.write_text("""
timezone: Europe/Berlin
schedule: {shift_starts: ["06:00", "14:00"]}
sources:
  - {name: b, type: mqtt, host: broker.local}
machines:
  M1:
    power: {source: b, topic: plant/m1/power, json_path: value, unit: W}
    state:
      source: b
      topic: plant/m1/mode
      mode: {RUN: job_start, OFF: off, ON: idle, 1: job_start, NO: job_end}
""")
    cfg = load_config(f)
    st = _item(cfg, "state")
    assert st.mapping == {"run": "job_start", "off": "off", "on": "idle", "1": "job_start",
                          "no": "job_end"}
    src = cfg.sources["b"]
    assert src.tls and src.port == 8883 and src.qos == 1
    assert [t.hour for t in cfg.shift_starts] == [6, 14]


def test_config_collects_all_problems():
    raw = {"timezone": "Mars/Base",
           "sources": [{"name": "plc", "type": "opcua", "endpoint": "http://x", "password": "x"},
                       {"name": "plc", "type": "modbus"}],
           "machines": {"M1": {"power": [{"source": "plc", "node": "a"}, {"source": "plc", "node": "b"}],
                               "state": {"source": "plc", "node": "s", "mode": {"RUN": "start"}}},
                        "M2": {"state": {"source": "nope", "node": "x", "running": True}}},
           "schedule": {"shift_starts": ["6am"]}}
    with pytest.raises(ConfigError) as e:
        load_config(raw)
    msg = str(e.value)
    for part in ("endpoint must look like opc.tcp://", "do not put the password in the file",
                 'type must be "opcua" or "mqtt"', "give each a channel name",
                 '"start" is not an allowed event', 'M2": power is required',
                 'source "nope" is not defined', 'unknown time zone "Mars/Base"',
                 '"6am" is not a time'):
        assert part in msg, part


def test_insecure_settings_warn():
    cfg = load_config({"sources": [{"name": "b", "type": "mqtt", "host": "h", "tls": False},
                                   {"name": "p", "type": "opcua", "endpoint": "opc.tcp://h:4840",
                                    "security": "None"}],
                       "machines": {"M": {"power": {"source": "b", "topic": "t"}}}})
    text = " ".join(cfg.warnings)
    assert "tls is false" in text and "security is None" in text
    assert cfg.sources["b"].port == 1883
    secure = load_config({"sources": [{"name": "p", "type": "opcua", "endpoint": "opc.tcp://h:4840"}],
                          "machines": {"M": {"power": {"source": "p", "node": "ns=2;s=P"}}}})
    assert secure.sources["p"].security == "Basic256Sha256"
    assert secure.sources["p"].security_mode == "SignAndEncrypt"


def test_normalise_value():
    assert normalise_value(True) == "true" and normalise_value(2.0) == "2"
    assert normalise_value(" Auto_Running ") == "auto_running"


# ----------------------------------------------------------------------
# sink: values -> rows
# ----------------------------------------------------------------------
def test_power_rows_units_dedupe_and_bad_values(tmp_path):
    sink = _sink(tmp_path)
    p = _item(sink.cfg, "power")
    sink.on_value(p, 4120.0, T(9))
    sink.on_value(p, 4120.0, T(9))            # duplicate timestamp
    sink.on_value(p, 3000.0, T(8, 59))        # out of order
    sink.on_value(p, "n/a", T(9, 1))          # not a number
    sink.on_value(p, 5000.0, T(9, 1))
    sink.writer.flush()
    df = _read(tmp_path, "power")
    assert list(df["power_kw"]) == ["4.12", "5"]
    assert list(df["timestamp"]) == ["2026-03-03T10:00:00+01:00", "2026-03-03T10:01:00+01:00"]
    assert (tmp_path / "2026-03-03" / "power.csv").exists()


def test_unchanged_values_are_held_between_changes(tmp_path):
    """OPC UA reports changes only: a constant value must still produce 1-min rows."""
    sink = _sink(tmp_path)
    p = _item(sink.cfg, "power")
    sink.on_value(p, 200.0, T(5))
    sink.on_value(p, 4000.0, T(5, 10))
    sink.writer.flush()
    df = _read(tmp_path, "power")
    assert len(df) == 11 and (df["power_kw"].iloc[:10] == "0.2").all()


def test_hold_by_wall_clock_and_gap_after_disconnect(tmp_path):
    sink = _sink(tmp_path)
    p = _item(sink.cfg, "power")
    real_now = dt.datetime.now(UTC)
    sink.on_value(p, 1000.0, real_now - dt.timedelta(minutes=10))
    sink._state[p.key].anchor_clock = real_now - dt.timedelta(minutes=10)
    sink.tick(real_now)                        # rows until one interval before now
    sink.writer.flush()
    n_tick = len(_read(tmp_path, "power"))
    assert n_tick == 10
    sink.on_disconnect("plc")                  # value valid until the connection is lost
    sink.writer.flush()
    assert len(_read(tmp_path, "power")) == 11
    sink.tick(real_now + dt.timedelta(minutes=30))   # nothing held while disconnected
    sink.writer.flush()
    assert len(_read(tmp_path, "power")) == 11


def test_bad_quality_stops_holding(tmp_path):
    sink = _sink(tmp_path)
    p = _item(sink.cfg, "power")
    sink.on_value(p, 1000.0, T(9))
    sink.on_bad(p, "BadCommunicationError")
    sink.on_value(p, 1000.0, T(9, 30))
    sink.writer.flush()
    assert len(_read(tmp_path, "power")) == 2


def test_state_events_only_on_change(tmp_path):
    sink = _sink(tmp_path)
    st = _item(sink.cfg, "state")
    for v, t in [(False, T(5)), (True, T(6)), (True, T(6, 1)), (1, T(6, 2)), (False, T(7))]:
        sink.on_value(st, v, t)
    sink.writer.flush()
    assert list(_read(tmp_path, "events")["event"]) == ["job_end", "job_start", "job_end"]


def test_mode_map_and_unmapped_values(tmp_path, caplog):
    cfg = _cfg(power={"source": "plc", "node": "ns=2;s=P"},
               state={"source": "plc", "node": "ns=2;s=M",
                      "mode": {"AUTO": "job_start", "STOP": "job_end", "OFF": "off"}})
    sink = _sink(tmp_path, cfg)
    st = _item(cfg, "state")
    for v, h in [("OFF", 5), ("auto", 6), ("WEIRD", 7), ("STOP", 8)]:
        sink.on_value(st, v, T(h))
    sink.writer.flush()
    assert list(_read(tmp_path, "events")["event"]) == ["off", "job_start", "job_end"]
    assert "not in the mode map" in caplog.text


def test_maintenance_fires_on_change_not_on_first_reading(tmp_path):
    sink = _sink(tmp_path)
    md = _item(sink.cfg, "event")
    for v, h in [(True, 5), (False, 6), (True, 7), (True, 8)]:
        sink.on_value(md, v, T(h))
    sink.writer.flush()
    ev = _read(tmp_path, "events")
    assert list(ev["event"]) == ["maintenance_done"]
    assert ev["timestamp"].iloc[0].startswith("2026-03-03T08:00")


def test_cumulative_counter(tmp_path, caplog):
    sink = _sink(tmp_path)
    c = _item(sink.cfg, "units")
    for v, m in [(100, 0), (105, 5), (105, 10), (111, 15), (3, 20), (9, 25)]:
        sink.on_value(c, v, T(9, m))
    sink.writer.flush()
    assert list(_read(tmp_path, "production")["units"]) == ["5", "6", "6"]
    assert "treated as a reset" in caplog.text


def test_shift_starts_from_the_data_clock(tmp_path):
    cfg = _cfg({"schedule": {"shift_starts": ["06:00", "14:00"]}, "recorder": {"clock": "data"}})
    sink = _sink(tmp_path, cfg)
    p = _item(cfg, "power")
    for h in range(4, 16):
        sink.on_value(p, 1000.0, T(h))
    sink.writer.flush()
    ev = _read(tmp_path, "events")
    assert list(ev["timestamp"]) == ["2026-03-03T06:00:00+01:00", "2026-03-03T14:00:00+01:00"]
    assert set(ev["event"]) == {"shift_start"}


def test_daily_folders_by_local_date(tmp_path):
    sink = _sink(tmp_path)
    p = _item(sink.cfg, "power")
    sink.on_value(p, 1000.0, T(22, 59))       # 23:59 local
    sink.on_value(p, 1000.0, T(23, 0))        # 00:00 local, next day
    sink.writer.flush()
    assert (tmp_path / "2026-03-03" / "power.csv").exists()
    assert (tmp_path / "2026-03-04" / "power.csv").exists()
    rec = load_recorded(tmp_path)
    assert len(rec["power"]) == 2 and rec["events"] is None


# ----------------------------------------------------------------------
# read-only guarantee (decision C2)
# ----------------------------------------------------------------------
_FORBIDDEN = {"write_value", "write_values", "write_attribute", "write_attributes", "set_value",
              "set_attribute", "write_params", "call_method", "call", "publish", "add_nodes",
              "delete_nodes", "add_references", "delete_references", "write_array"}


def test_recorder_modules_never_write_or_publish():
    checked = 0
    for f in sorted(PKG.glob("*.py")):
        if f.name == "demo.py":            # writes to its own in-process demo server only
            continue
        tree = ast.parse(f.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr in _FORBIDDEN:
                pytest.fail(f"{f.name}:{node.lineno} uses .{node.attr}")
        checked += 1
    assert checked >= 5


# ----------------------------------------------------------------------
# OPC UA, end to end against an in-process server
# ----------------------------------------------------------------------
def test_opcua_replay_matches_source_and_detects_fault(tmp_path):
    pytest.importorskip("asyncua")
    from cimonitoring.connectors.demo import run_demo
    from cimonitoring.examples import make_example_week
    start = pd.Timestamp("2026-03-03T05:00:00+01:00")
    end = pd.Timestamp("2026-03-03T14:00:00+01:00")
    asyncio.run(run_demo(tmp_path, speed=3600, start=start, end=end))
    rec = load_recorded(tmp_path)
    w = make_example_week()["power"]
    w["t"] = pd.to_datetime(w["timestamp"], utc=True)
    w = w[(w["t"] >= start) & (w["t"] <= end)]
    r = rec["power"].assign(t=pd.to_datetime(rec["power"]["timestamp"], utc=True))
    m = r.merge(w, on=["t", "machine_id", "channel"], suffixes=("", "_src"))
    assert len(r) >= 0.99 * len(w)
    assert np.allclose(m["power_kw"].astype(float), m["power_kw_src"].astype(float), atol=1e-6)
    plant = ci.load_plant_data(rec["power"], events=rec["events"], production=rec["production"])
    res = ci.analyse_plant(plant)
    step = [a for a in res.anomalies if a.machine_id == "CNC-12" and a.detected_by == "both"]
    assert step and step[0].start.tz_convert("Europe/Berlin").hour == 10
    assert step[0].excess_kw == pytest.approx(1.5, rel=0.25)


class _ServerThread:
    """An asyncua server running in its own event loop, for synchronous tests."""

    def __init__(self, factory):
        self.loop = asyncio.new_event_loop()
        self.ready = threading.Event()
        self.factory = factory
        self.t = threading.Thread(target=self._run, daemon=True)

    def _run(self):
        asyncio.set_event_loop(self.loop)
        self.server = self.loop.run_until_complete(self.factory())
        self.ready.set()
        self.loop.run_forever()

    def __enter__(self):
        self.t.start()
        assert self.ready.wait(30)
        return self.server

    def __exit__(self, *a):
        asyncio.run_coroutine_threadsafe(self.server.stop(), self.loop).result(30)
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.t.join(10)


def test_check_and_poll_mode_against_demo_server(tmp_path, capsys):
    pytest.importorskip("asyncua")
    from cimonitoring.connectors.demo import DemoServer, demo_config

    async def make():
        s = await DemoServer().start()
        await s.set("CNC-07.Power", 4200.0, T(9))
        return s

    with _ServerThread(make) as srv:
        raw = demo_config(srv.endpoint, srv.ns)
        raw["machines"]["CNC-07"]["power"]["node"] = f"ns={srv.ns};s=CNC-07.Power"
        raw["machines"]["CNC-12"]["units"]["node"] = f"ns={srv.ns};s=CNC-12.Nope"
        f = tmp_path / "demo.yaml"
        import yaml
        f.write_text(yaml.safe_dump(raw))
        code = main(["record", "--config", str(f), "--check"])
        out = capsys.readouterr().out
        assert code == EXIT_INPUT                    # one node does not exist
        assert "4200.0" in out and "PROBLEM" in out and "CNC-12.Nope" in out
        # poll mode, wall clock: records for a few seconds
        raw["sources"][0].update(mode="poll", sampling_s=0.5)
        raw["recorder"] = {"clock": "wall", "flush_s": 1}
        raw["machines"]["CNC-12"]["units"]["node"] = f"ns={srv.ns};s=CNC-12.PartCounter"
        f.write_text(yaml.safe_dump(raw))
        code = main(["record", "--config", str(f), "--out", str(tmp_path / "rec"), "--duration", "0.06"])
        assert code == EXIT_OK
        p = _read(tmp_path / "rec", "power")
        assert "4.2" in set(p.loc[p.machine_id == "CNC-07", "power_kw"])


def test_opcua_security_and_credentials(tmp_path, monkeypatch):
    """Basic256Sha256 / SignAndEncrypt with a generated client certificate and a
    username and password taken from environment variables."""
    pytest.importorskip("asyncua")
    from asyncua import Server, ua
    from asyncua.crypto.cert_gen import setup_self_signed_certificate
    from asyncua.server.user_managers import UserManager
    from cryptography.x509.oid import ExtendedKeyUsageOID

    with socket.socket() as s_:
        s_.bind(("127.0.0.1", 0))
        port = s_.getsockname()[1]
    endpoint = f"opc.tcp://127.0.0.1:{port}"

    class Users(UserManager):
        def get_user(self, iserver, username=None, password=None, certificate=None):
            from asyncua.crypto.permission_rules import User, UserRole
            if username == "reader" and password == "s3cret":
                return User(role=UserRole.User)
            return None

    async def make():
        key, cert = tmp_path / "srv-key.pem", tmp_path / "srv-cert.der"
        await setup_self_signed_certificate(key, cert, "urn:test:server", "127.0.0.1",
                                            [ExtendedKeyUsageOID.SERVER_AUTH], {"commonName": "test"})
        srv = Server(user_manager=Users())
        await srv.init()
        srv.set_endpoint(endpoint)
        srv.set_security_policy([ua.SecurityPolicyType.Basic256Sha256_SignAndEncrypt])
        await srv.load_certificate(str(cert))
        await srv.load_private_key(str(key))
        ns = await srv.register_namespace("urn:test")
        obj = await srv.nodes.objects.add_object(ua.NodeId("M", ns), "M")
        await obj.add_variable(ua.NodeId("M.P", ns), "P", 1500.0)
        await srv.start()
        srv.ns = ns
        return srv

    with _ServerThread(make) as srv:
        raw = {"sources": [{"name": "plc", "type": "opcua", "endpoint": endpoint,
                            "username_env": "T_USER", "password_env": "T_PASS"}],
               "machines": {"M": {"power": {"source": "plc", "node": f"ns={srv.ns};s=M.P", "unit": "W"}}},
               "pki_dir": str(tmp_path / "pki")}
        cfg = load_config(raw)
        monkeypatch.setenv("T_USER", "reader")
        monkeypatch.setenv("T_PASS", "s3cret")
        rows = ci.connectors.check_sources(cfg)
        assert rows[0][2] == 1500.0, rows
        assert (tmp_path / "pki" / "cimonitor-client-cert.der").exists()
        monkeypatch.setenv("T_PASS", "wrong")
        rows = ci.connectors.check_sources(cfg)
        assert rows[0][2] is None and "cannot connect" in str(rows[0][3])
        monkeypatch.delenv("T_PASS")
        rows = ci.connectors.check_sources(cfg)
        assert "T_PASS" in str(rows[0][3])


# ----------------------------------------------------------------------
# MQTT
# ----------------------------------------------------------------------
def _mqtt_cfg(tls=False, port=1883):
    return load_config({
        "timezone": "Europe/Berlin",
        "sources": [{"name": "b", "type": "mqtt", "host": "127.0.0.1", "port": port, "tls": tls}],
        "machines": {"M1": {
            "power": [{"source": "b", "topic": "plant/m1/power/+", "channel": "spindle",
                       "json_path": "data.w", "time_path": "ts", "unit": "W"}],
            "state": {"source": "b", "topic": "plant/m1/mode",
                      "mode": {"RUN": "job_start", "STOP": "job_end"}},
            "units": {"source": "b", "topic": "plant/m1/parts"}}}})


def test_mqtt_payloads(tmp_path, caplog):
    pytest.importorskip("paho.mqtt")
    from cimonitoring.connectors.mqtt import MqttSource
    cfg = _mqtt_cfg()
    sink = _sink(tmp_path, cfg)
    m = MqttSource(cfg.sources["b"], cfg, sink)
    assert m.handle_message("plant/m1/power/spindle",
                            b'{"data": {"w": 4100}, "ts": "2026-03-03T09:00:00Z"}') == 1
    m.handle_message("plant/m1/power/spindle", b'{"data": {"w": 4200}, "ts": 1772528460000}')  # epoch ms
    m.handle_message("plant/m1/power/spindle", b"not json")
    m.handle_message("plant/m1/mode", b"RUN", received=T(9))
    m.handle_message("plant/m1/parts", b"3", received=T(9, 5))
    assert m.handle_message("plant/other", b"1") == 0
    sink.writer.flush()
    p = _read(tmp_path, "power")
    assert list(p["power_kw"]) == ["4.1", "4.2"]
    assert list(p["timestamp"]) == ["2026-03-03T10:00:00+01:00", "2026-03-03T10:01:00+01:00"]
    assert list(_read(tmp_path, "events")["event"]) == ["job_start"]
    assert list(_read(tmp_path, "production")["units"]) == ["3"]
    assert "cannot read message" in caplog.text


def test_mqtt_end_to_end_with_local_broker(tmp_path):
    pytest.importorskip("paho.mqtt")
    amqtt_broker = pytest.importorskip("amqtt.broker")
    import paho.mqtt.client as mqtt
    from cimonitoring.connectors.recorder import record

    with socket.socket() as s_:
        s_.bind(("127.0.0.1", 0))
        port = s_.getsockname()[1]
    cfg = _mqtt_cfg(port=port)

    async def scenario():
        broker = amqtt_broker.Broker({"listeners": {"default": {"type": "tcp", "bind": f"127.0.0.1:{port}"}},
                                      "sys_interval": 0, "auth": {"allow-anonymous": True}})
        await broker.start()
        stop = asyncio.Event()
        task = asyncio.ensure_future(record(cfg, tmp_path, stop=stop))
        await asyncio.sleep(1.5)
        pub = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)       # test publisher, not the recorder
        pub.connect("127.0.0.1", port)
        pub.loop_start()
        for i in range(5):
            payload = f'{{"data": {{"w": {4000 + i}}}, "ts": "2026-03-03T09:0{i}:00Z"}}'
            pub.publish("plant/m1/power/spindle", payload, qos=1).wait_for_publish(5)
        pub.publish("plant/m1/mode", "RUN", qos=1).wait_for_publish(5)
        await asyncio.sleep(1.0)
        pub.loop_stop()
        pub.disconnect()
        stop.set()
        await task
        await broker.shutdown()

    try:
        asyncio.run(scenario())
    except OSError as exc:              # pragma: no cover
        pytest.skip(f"local broker not available: {exc}")
    p = _read(tmp_path, "power")
    assert list(p["power_kw"].astype(float)) == [4.0, 4.001, 4.002, 4.003, 4.004]
    assert list(_read(tmp_path, "events")["event"]) == ["job_start"]


def test_cli_run_data_folder(tmp_path, capsys):
    sink = _sink(tmp_path / "rec")
    p, st = _item(sink.cfg, "power"), _item(sink.cfg, "state")
    sink.on_value(st, True, T(5))
    for i in range(240):
        sink.on_value(p, 5000.0 + (i % 7) * 10, T(5) + dt.timedelta(minutes=i))
    sink.writer.flush()
    code = main(["run", "--data", str(tmp_path / "rec"), "--report", str(tmp_path / "r.html"), "-q"])
    assert code == EXIT_OK and (tmp_path / "r.html").exists()
    assert main(["run", "--data", str(tmp_path / "empty"), "-q"]) == EXIT_INPUT


def test_example_config_in_repo_is_valid():
    cfg = load_config(pathlib.Path(__file__).resolve().parent.parent / "examples" / "plant.yaml")
    assert cfg.machines == ["CNC-07", "CNC-12"]
    assert cfg.sources["line2"].security == "Basic256Sha256" and cfg.sources["broker"].tls
    assert not cfg.warnings
