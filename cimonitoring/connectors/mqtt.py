"""MQTT source (OASIS MQTT 3.1.1 / 5), read-only: subscribe; never publish.

Uses ``paho-mqtt`` (EPL-2.0 / EDL-1.0, installed separately with
``pip install "ci-monitoring-simulation[mqtt]"``).
"""
from __future__ import annotations

import asyncio
import datetime as _dt
import json
import logging
import threading
import time
from typing import List, Optional

from .config import ItemConfig, RecorderConfig, SourceConfig
from .sink import Sink, utc

__all__ = ["MqttSource", "parse_payload", "run_mqtt_source"]

log = logging.getLogger("cimonitoring.connectors")


def _paho():
    try:
        import paho.mqtt.client as mqtt
        return mqtt
    except ImportError as exc:
        raise ImportError('MQTT needs the paho-mqtt package: '
                          'pip install "ci-monitoring-simulation[mqtt]"') from exc


def _path(obj, path: str):
    for part in path.split("."):
        if isinstance(obj, list):
            obj = obj[int(part)]
        else:
            obj = obj[part]
    return obj


def _parse_time(v) -> Optional[_dt.datetime]:
    if v is None:
        return None
    if isinstance(v, (int, float)):
        sec = v / 1000.0 if v > 1e11 else float(v)            # epoch ms or s
        return _dt.datetime.fromtimestamp(sec, _dt.timezone.utc)
    import pandas as pd
    t = pd.Timestamp(str(v))
    if t.tzinfo is None:
        raise ValueError("timestamp without UTC offset")
    return t.to_pydatetime()


def parse_payload(item: ItemConfig, payload: bytes):
    """(value, timestamp or None) from an MQTT payload, per the item's json_path/time_path."""
    text = payload.decode("utf-8").strip()
    ts = None
    if item.json_path or item.time_path:
        doc = json.loads(text)
        value = _path(doc, item.json_path) if item.json_path else doc
        if item.time_path:
            ts = _parse_time(_path(doc, item.time_path))
    else:
        value = text
        try:
            value = float(text)
        except ValueError:
            if text.lower() in ("true", "false"):
                value = text.lower() == "true"
    return value, ts


class MqttSource:
    """Subscribes to every topic of one broker and passes values to the sink."""

    def __init__(self, src: SourceConfig, cfg: RecorderConfig, sink: Sink):
        self.src, self.cfg, self.sink = src, cfg, sink
        self.items = cfg.items_for(src.name)
        self.connected = threading.Event()
        self.client = None
        self._warned = set()

    def topics(self) -> List[str]:
        return sorted({it.address for it in self.items})

    # called by paho (or by tests) for every message
    def handle_message(self, topic: str, payload: bytes, received=None) -> int:
        mqtt = _paho()
        n = 0
        for it in self.items:
            if not mqtt.topic_matches_sub(it.address, topic):
                continue
            try:
                value, ts = parse_payload(it, payload)
            except Exception as exc:
                key = (it.key, type(exc).__name__)
                if key not in self._warned:
                    self._warned.add(key)
                    log.warning(f"{it.machine}: cannot read message on {topic} ({exc}); skipped.")
                continue
            self.sink.on_value(it, value, ts or utc(received))
            n += 1
        return n

    def start(self) -> None:
        mqtt = _paho()
        s = self.src
        c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=s.client_id or "",
                        clean_session=True)
        user, pwd = s.credentials()
        if s.username_env and not user:
            raise RuntimeError(f"environment variable {s.username_env} (user for {s.name}) is not set")
        if s.password_env and not pwd:
            raise RuntimeError(f"environment variable {s.password_env} (password for {s.name}) is not set")
        if user:
            c.username_pw_set(user, pwd)
        if s.tls:
            c.tls_set(ca_certs=s.ca_file or None)
        c.reconnect_delay_set(min_delay=1, max_delay=60)

        def on_connect(client, userdata, flags, reason_code, properties=None):
            if getattr(reason_code, "is_failure", False):
                log.warning(f"{s.name}: broker refused the connection ({reason_code}).")
                return
            client.subscribe([(t, s.qos) for t in self.topics()])
            self.sink.on_connect(s.name)
            self.connected.set()
            log.info(f"{s.name}: connected to {s.label} ({len(self.topics())} topics)")

        def on_disconnect(client, userdata, flags, reason_code, properties=None):
            self.connected.clear()
            self.sink.on_disconnect(s.name)
            log.warning(f"{s.name}: disconnected ({reason_code}); reconnecting.")

        def on_message(client, userdata, msg):
            self.handle_message(msg.topic, msg.payload)

        c.on_connect, c.on_disconnect, c.on_message = on_connect, on_disconnect, on_message
        self.client = c
        c.connect_async(s.host, s.port, keepalive=s.keepalive_s)
        c.loop_start()

    def stop(self) -> None:
        if self.client is not None:
            self.client.disconnect()
            self.client.loop_stop()
            self.sink.on_disconnect(self.src.name)


async def run_mqtt_source(src: SourceConfig, cfg: RecorderConfig, sink: Sink,
                          stop: asyncio.Event, connected: asyncio.Event = None) -> None:
    m = MqttSource(src, cfg, sink)
    m.start()
    try:
        while not stop.is_set():
            if connected is not None and m.connected.is_set():
                connected.set()
            try:
                await asyncio.wait_for(stop.wait(), timeout=0.5)
            except asyncio.TimeoutError:
                pass
    finally:
        m.stop()


def read_once(src: SourceConfig, cfg: RecorderConfig, wait_s: float = 10.0) -> List[tuple]:
    """First message per item within ``wait_s`` (retained messages arrive at once) -- for --check."""
    class _Collect:
        def __init__(self):
            self.got = {}

        def on_value(self, it, value, ts=None):
            self.got.setdefault(it.key, (it, value, ts))

        def on_connect(self, name):
            pass

        def on_disconnect(self, name):
            pass

    col = _Collect()
    m = MqttSource(src, cfg, col)       # type: ignore[arg-type]
    m.start()
    t0 = time.time()
    try:
        while time.time() - t0 < wait_s and len(col.got) < len(m.items):
            time.sleep(0.1)
    finally:
        m.stop()
    return [col.got.get(it.key, (it, None, "no message received in "
                                           f"{wait_s:.0f} s (is the topic right? retained?)"))
            for it in m.items]
