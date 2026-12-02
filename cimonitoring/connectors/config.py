"""Recorder configuration: which OPC UA servers / MQTT brokers to read, and what
each tag or topic means. Format: docs/connectors.md."""
from __future__ import annotations

import datetime as _dt
import os
import pathlib
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Union

import pandas as pd

from ..io import EVENT_TYPES, STATE_EVENTS

__all__ = ["ConfigError", "SourceConfig", "ItemConfig", "RecorderConfig", "load_config",
           "normalise_value"]

OPCUA_POLICIES = ("None", "Basic256Sha256", "Aes128Sha256RsaOaep", "Aes256Sha256RsaPss")
_TIME = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")


class ConfigError(ValueError):
    """The configuration cannot be used. ``problems`` lists every problem found."""

    def __init__(self, problems: List[str]):
        self.problems = list(problems)
        super().__init__("\n".join(self.problems))


@dataclass
class SourceConfig:
    name: str
    type: str                               # "opcua" | "mqtt"
    # OPC UA
    endpoint: str = ""
    security: str = "Basic256Sha256"
    security_mode: str = "SignAndEncrypt"   # or "Sign"
    certificate: str = ""                   # client certificate (generated if empty)
    private_key: str = ""
    server_certificate: str = ""
    mode: str = "subscribe"                 # "subscribe" | "poll"
    sampling_s: float = 1.0
    queue_size: int = 10
    # MQTT
    host: str = ""
    port: int = 0
    tls: bool = True
    ca_file: str = ""
    client_id: str = ""
    qos: int = 1
    keepalive_s: int = 60
    # both
    username_env: str = ""
    password_env: str = ""
    timeout_s: float = 10.0

    def credentials(self):
        """(username, password) from the environment, or (None, None)."""
        user = os.environ.get(self.username_env) if self.username_env else None
        pwd = os.environ.get(self.password_env) if self.password_env else None
        return user, pwd

    @property
    def label(self) -> str:
        return self.endpoint if self.type == "opcua" else f"mqtt{'s' if self.tls else ''}://{self.host}:{self.port}"


@dataclass
class ItemConfig:
    machine: str
    kind: str                       # "power" | "state" | "units" | "event"
    source: str
    address: str                    # OPC UA node id or MQTT topic
    channel: str = ""
    unit: str = "kW"                # power: "kW" | "W"
    scale: float = 1.0              # power: extra multiplier
    json_path: str = ""             # MQTT: dotted path to the value in a JSON payload
    time_path: str = ""             # MQTT: dotted path to a timestamp in a JSON payload
    running: Optional[bool] = None  # state: tag value meaning "running"
    mapping: Dict[str, str] = field(default_factory=dict)   # normalised value -> event
    cumulative: bool = False        # units: running counter

    @property
    def key(self) -> str:
        return f"{self.machine}/{self.kind}/{self.channel or self.address}"


@dataclass
class RecorderConfig:
    sources: Dict[str, SourceConfig]
    items: List[ItemConfig]
    timezone: str = "UTC"
    shift_starts: List[_dt.time] = field(default_factory=list)
    clock: str = "wall"             # "wall" | "data" (replays)
    hold_s: float = 60.0            # repeat an unchanged power value this often
    flush_s: float = 10.0
    pki_dir: str = "~/.cimonitor/pki"
    warnings: List[str] = field(default_factory=list)

    @property
    def machines(self) -> List[str]:
        return sorted({i.machine for i in self.items})

    def items_for(self, source: str) -> List[ItemConfig]:
        return [i for i in self.items if i.source == source]


def normalise_value(v: Any) -> str:
    """Comparable text for a tag value or a mapping key (case-insensitive)."""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    if hasattr(v, "name") and not isinstance(v, (str, bytes)):     # enum
        v = getattr(v, "name")
    return str(v).strip().lower()


# ----------------------------------------------------------------------
def _yaml_loader():
    """SafeLoader in which only true/false are booleans, so OFF, ON, YES and NO
    stay text (YAML 1.1 would read them as booleans, breaking value maps)."""
    import yaml

    class Loader(yaml.SafeLoader):
        pass

    Loader.yaml_implicit_resolvers = {k: [r for r in v if r[0] != "tag:yaml.org,2002:bool"]
                                      for k, v in yaml.SafeLoader.yaml_implicit_resolvers.items()}
    Loader.add_implicit_resolver("tag:yaml.org,2002:bool", re.compile(r"^(?:true|True|TRUE|false|False|FALSE)$"),
                                 list("tTfF"))
    return Loader


def load_config(src: Union[str, pathlib.Path, dict]) -> RecorderConfig:
    """Read and check a recorder configuration (YAML file, YAML text or dict)."""
    if isinstance(src, dict):
        raw = src
    else:
        try:
            import yaml
        except ImportError as exc:      # pragma: no cover
            raise ImportError('reading a configuration needs PyYAML: '
                              'pip install "ci-monitoring-simulation[connectors]"') from exc
        text = pathlib.Path(src).read_text(encoding="utf-8") if pathlib.Path(str(src)).exists() \
            else str(src)
        try:
            raw = yaml.load(text, Loader=_yaml_loader())
        except yaml.YAMLError as exc:
            raise ConfigError([f"the configuration is not valid YAML: {exc}"])
    if not isinstance(raw, dict):
        raise ConfigError(["the configuration must be a mapping with 'sources' and 'machines'."])
    p: List[str] = []
    w: List[str] = []

    sources = {}
    for i, s in enumerate(raw.get("sources") or []):
        src_cfg = _source(s, i, p, w)
        if src_cfg is None:
            continue
        if src_cfg.name in sources:
            p.append(f'sources: the name "{src_cfg.name}" is used twice.')
        sources[src_cfg.name] = src_cfg
    if not sources and not p:
        p.append("sources: list at least one OPC UA server or MQTT broker.")

    items: List[ItemConfig] = []
    machines = raw.get("machines") or {}
    if not isinstance(machines, dict) or not machines:
        p.append("machines: list at least one machine.")
        machines = {}
    for m, spec in machines.items():
        _machine(str(m), spec or {}, sources, items, p)

    sched = raw.get("schedule") or {}
    tz = str(raw.get("timezone") or sched.get("timezone") or "UTC")
    try:
        pd.Timestamp("2026-01-01").tz_localize(tz)
    except Exception:
        p.append(f'timezone: unknown time zone "{tz}". Use an IANA name such as Europe/Berlin.')
    shifts = []
    for s in sched.get("shift_starts") or []:
        mt = _TIME.match(str(s).strip())
        if not mt:
            p.append(f'schedule.shift_starts: "{s}" is not a time like "06:00".')
        else:
            shifts.append(_dt.time(int(mt.group(1)), int(mt.group(2))))
    if not shifts:
        w.append("no schedule.shift_starts: the event-anchored detector gets anchors only from "
                 "maintenance events, or anchors once at the first production period.")

    opts = raw.get("recorder") or {}
    clock = str(opts.get("clock", "wall"))
    if clock not in ("wall", "data"):
        p.append('recorder.clock must be "wall" or "data".')
    for k in ("hold_s", "flush_s"):
        if k in opts and not (isinstance(opts[k], (int, float)) and opts[k] > 0):
            p.append(f"recorder.{k} must be a positive number.")
    unknown = set(raw) - {"sources", "machines", "schedule", "timezone", "recorder", "pki_dir"}
    if unknown:
        p.append(f"unknown top-level key(s): {', '.join(sorted(unknown))}.")
    if p:
        raise ConfigError(p)
    return RecorderConfig(sources=sources, items=items, timezone=tz, shift_starts=shifts,
                          clock=clock, hold_s=float(opts.get("hold_s", 60.0)),
                          flush_s=float(opts.get("flush_s", 10.0)),
                          pki_dir=str(raw.get("pki_dir", "~/.cimonitor/pki")), warnings=w)


def _source(s, i, p, w) -> Optional[SourceConfig]:
    where = f"sources[{i}]"
    if not isinstance(s, dict):
        p.append(f"{where}: must be a mapping.")
        return None
    name = str(s.get("name", "")).strip()
    typ = str(s.get("type", "")).strip().lower()
    if not name:
        p.append(f"{where}: missing name.")
        return None
    where = f'source "{name}"'
    allowed = {"name", "type", "username_env", "password_env", "timeout_s"}
    if typ == "opcua":
        allowed |= {"endpoint", "security", "security_mode", "certificate", "private_key",
                    "server_certificate", "mode", "sampling_s", "queue_size"}
    elif typ == "mqtt":
        allowed |= {"host", "port", "tls", "ca_file", "client_id", "qos", "keepalive_s"}
    else:
        p.append(f'{where}: type must be "opcua" or "mqtt" (got "{s.get("type", "")}").')
        return None
    extra = set(s) - allowed
    if extra:
        p.append(f"{where}: unknown key(s) {', '.join(sorted(extra))}.")
    for k in ("username", "password"):
        if k in s:
            p.append(f"{where}: do not put the {k} in the file; set an environment variable "
                     f"and name it with {k}_env.")
    cfg = SourceConfig(name=name, type=typ)
    for k in ("username_env", "password_env", "endpoint", "certificate", "private_key",
              "server_certificate", "host", "ca_file", "client_id"):
        if k in s:
            setattr(cfg, k, str(s[k]))
    try:
        cfg.timeout_s = float(s.get("timeout_s", 10.0))
    except (TypeError, ValueError):
        p.append(f"{where}: timeout_s must be a number.")
    if typ == "opcua":
        if not cfg.endpoint.startswith("opc.tcp://"):
            p.append(f'{where}: endpoint must look like opc.tcp://host:4840 (got "{cfg.endpoint}").')
        cfg.security = str(s.get("security", "Basic256Sha256"))
        if cfg.security not in OPCUA_POLICIES:
            p.append(f'{where}: security must be one of {", ".join(OPCUA_POLICIES)}.')
        cfg.security_mode = str(s.get("security_mode", "SignAndEncrypt"))
        if cfg.security_mode not in ("Sign", "SignAndEncrypt"):
            p.append(f'{where}: security_mode must be "Sign" or "SignAndEncrypt".')
        if cfg.security == "None":
            w.append(f"{where}: security is None; data and credentials travel unencrypted. "
                     "Use this only on an isolated test network.")
        cfg.mode = str(s.get("mode", "subscribe"))
        if cfg.mode not in ("subscribe", "poll"):
            p.append(f'{where}: mode must be "subscribe" or "poll".')
        try:
            cfg.sampling_s = float(s.get("sampling_s", 1.0))
            cfg.queue_size = int(s.get("queue_size", 10))
            if cfg.sampling_s < 0 or cfg.queue_size < 1:
                raise ValueError
        except (TypeError, ValueError):
            p.append(f"{where}: sampling_s must be ≥ 0 and queue_size ≥ 1.")
    else:
        if not cfg.host:
            p.append(f"{where}: missing host.")
        cfg.tls = s.get("tls", True) is True
        if s.get("tls", True) not in (True, False):
            p.append(f"{where}: tls must be true or false.")
        if not cfg.tls:
            w.append(f"{where}: tls is false; data and credentials travel unencrypted. "
                     "Use this only on an isolated test network.")
        try:
            cfg.port = int(s.get("port", 8883 if cfg.tls else 1883))
            cfg.qos = int(s.get("qos", 1))
            cfg.keepalive_s = int(s.get("keepalive_s", 60))
            if cfg.qos not in (0, 1, 2):
                raise ValueError
        except (TypeError, ValueError):
            p.append(f"{where}: port and keepalive_s must be integers, qos 0, 1 or 2.")
    return cfg


def _machine(m, spec, sources, items, p):
    where = f'machine "{m}"'
    if not isinstance(spec, dict):
        p.append(f"{where}: must be a mapping.")
        return
    extra = set(spec) - {"power", "state", "units", "events"}
    if extra:
        p.append(f"{where}: unknown key(s) {', '.join(sorted(extra))}.")
    power = spec.get("power")
    if not power:
        p.append(f"{where}: power is required.")
        power = []
    if isinstance(power, dict):
        power = [power]
    channels = set()
    for j, e in enumerate(power):
        it = _item(m, "power", e, sources, p, f"{where} power[{j}]")
        if it is None:
            continue
        if it.channel in channels:
            p.append(f"{where}: two power entries with the same channel \"{it.channel}\".")
        channels.add(it.channel)
        items.append(it)
    if len(power) > 1 and "" in channels:
        p.append(f"{where}: with several power entries, give each a channel name.")
    if spec.get("state"):
        it = _item(m, "state", spec["state"], sources, p, f"{where} state")
        if it is not None:
            items.append(it)
    if spec.get("units"):
        it = _item(m, "units", spec["units"], sources, p, f"{where} units")
        if it is not None:
            items.append(it)
    for j, e in enumerate(spec.get("events") or []):
        it = _item(m, "event", e, sources, p, f"{where} events[{j}]")
        if it is not None:
            items.append(it)


def _item(m, kind, e, sources, p, where) -> Optional[ItemConfig]:
    if not isinstance(e, dict):
        p.append(f"{where}: must be a mapping.")
        return None
    src = str(e.get("source", ""))
    if src not in sources:
        p.append(f'{where}: source "{src}" is not defined under sources.')
        return None
    typ = sources[src].type
    addr_key = "node" if typ == "opcua" else "topic"
    addr = str(e.get(addr_key, "")).strip()
    if not addr:
        p.append(f"{where}: missing {addr_key} (source \"{src}\" is {'OPC UA' if typ == 'opcua' else 'MQTT'}).")
        return None
    allowed = {"source", addr_key}
    if typ == "mqtt":
        allowed |= {"json_path", "time_path"}
    allowed |= {"power": {"channel", "unit", "scale"}, "state": {"running", "mode"},
                "units": {"cumulative"}, "event": {"on"}}[kind]
    extra = set(e) - allowed
    if extra:
        p.append(f"{where}: unknown key(s) {', '.join(sorted(extra))}.")
    it = ItemConfig(machine=m, kind=kind, source=src, address=addr,
                    json_path=str(e.get("json_path", "")), time_path=str(e.get("time_path", "")))
    if kind == "power":
        it.channel = str(e.get("channel", "")).strip()
        it.unit = str(e.get("unit", "kW"))
        if it.unit not in ("kW", "W"):
            p.append(f'{where}: unit must be "kW" or "W".')
        try:
            it.scale = float(e.get("scale", 1.0))
        except (TypeError, ValueError):
            p.append(f"{where}: scale must be a number.")
    elif kind == "state":
        has_run, has_mode = "running" in e, "mode" in e
        if has_run == has_mode:
            p.append(f"{where}: give either running: true|false (a boolean tag) or mode: "
                     "{{value: event}} (a value map).")
        elif has_run:
            if e["running"] not in (True, False):
                p.append(f"{where}: running must be true or false.")
            it.running = bool(e["running"])
        else:
            it.mapping = _mapping(e["mode"], set(STATE_EVENTS), where + " mode", p)
    elif kind == "units":
        it.cumulative = e.get("cumulative", False) is True
    elif kind == "event":
        it.mapping = _mapping(e.get("on"), set(EVENT_TYPES), where + " on", p)
    return it


def _mapping(raw, allowed, where, p) -> Dict[str, str]:
    if not isinstance(raw, dict) or not raw:
        p.append(f"{where}: must map tag values to events, e.g. {{AUTO_RUNNING: job_start}}.")
        return {}
    out = {}
    for k, v in raw.items():
        ev = str(v).strip().lower()
        if ev not in allowed:
            p.append(f'{where}: "{v}" is not an allowed event ({", ".join(sorted(allowed))}).')
        out[normalise_value(k)] = ev
    return out
