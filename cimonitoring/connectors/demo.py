"""A local OPC UA server that replays the synthetic example week, for trying the
recorder without a plant (``cimonitor record --demo``) and for the tests.

This module is the only place in ``cimonitoring.connectors`` that writes OPC UA
values: it writes to ITS OWN in-process demo server, never to a plant system.
The recorder modules are read-only (checked by tests/test_connectors.py).
"""
from __future__ import annotations

import asyncio
import datetime as _dt
import logging
import socket
from typing import Dict, List, Optional, Tuple

import pandas as pd

from ..examples import make_example_week

__all__ = ["DemoServer", "demo_config", "run_demo", "DEMO_START", "DEMO_END"]

log = logging.getLogger("cimonitoring.connectors")

DEMO_START = pd.Timestamp("2026-03-03T05:00:00+01:00")    # Tuesday, before the shift
DEMO_END = pd.Timestamp("2026-03-04T23:00:00+01:00")      # Wednesday night

_STATE = {"job_start": (True, "AUTO_RUNNING"), "job_end": (False, "STOPPED"),
          "changeover": (False, "SETUP"), "idle": (False, "STOPPED"), "off": (False, "OFF")}


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def demo_config(endpoint: str, ns: int = 2) -> dict:
    n = lambda s: f"ns={ns};s={s}"   # noqa: E731
    return {
        "timezone": "Europe/Berlin",
        "schedule": {"shift_starts": ["06:00", "14:00"]},
        "recorder": {"clock": "data"},
        "sources": [{"name": "demo", "type": "opcua", "endpoint": endpoint, "security": "None",
                     "sampling_s": 0, "queue_size": 5000}],
        "machines": {
            "CNC-07": {
                "power": {"source": "demo", "node": n("CNC-07.Power"), "unit": "W"},
                "state": {"source": "demo", "node": n("CNC-07.Running"), "running": True},
                "units": {"source": "demo", "node": n("CNC-07.PartCounter"), "cumulative": True},
                "events": [{"source": "demo", "node": n("CNC-07.MaintenanceDone"),
                            "on": {True: "maintenance_done"}}],
            },
            "CNC-12": {
                "power": [{"source": "demo", "node": n("CNC-12.Power.Spindle"), "channel": "spindle"},
                          {"source": "demo", "node": n("CNC-12.Power.Auxiliary"), "channel": "auxiliary"}],
                "state": {"source": "demo", "node": n("CNC-12.Mode"),
                          "mode": {"AUTO_RUNNING": "job_start", "STOPPED": "job_end",
                                   "SETUP": "changeover", "OFF": "off"}},
                "units": {"source": "demo", "node": n("CNC-12.PartCounter"), "cumulative": True},
            },
        },
    }


class DemoServer:
    """In-process OPC UA server with the demo machines' nodes."""

    def __init__(self, port: Optional[int] = None):
        self.port = port or _free_port()
        self.endpoint = f"opc.tcp://127.0.0.1:{self.port}"
        self.server = None
        self.ns = None
        self.nodes: Dict[str, object] = {}
        self._types: Dict[str, object] = {}

    async def start(self):
        from asyncua import Server, ua
        srv = Server()
        await srv.init()
        srv.set_endpoint(self.endpoint)
        srv.set_server_name("cimonitoring demo plant (synthetic)")
        srv.set_security_policy([ua.SecurityPolicyType.NoSecurity])
        self.ns = await srv.register_namespace("urn:cimonitoring:demo")
        objs = srv.nodes.objects
        spec = {"CNC-07": [("Power", 0.0, ua.VariantType.Double), ("Running", False, ua.VariantType.Boolean),
                           ("PartCounter", 0, ua.VariantType.UInt32),
                           ("MaintenanceDone", False, ua.VariantType.Boolean)],
                "CNC-12": [("Power.Spindle", 0.0, ua.VariantType.Double),
                           ("Power.Auxiliary", 0.0, ua.VariantType.Double),
                           ("Mode", "OFF", ua.VariantType.String), ("PartCounter", 0, ua.VariantType.UInt32)]}
        for m, vars_ in spec.items():
            obj = await objs.add_object(ua.NodeId(m, self.ns), ua.QualifiedName(m, self.ns))
            for name, init, vt in vars_:
                key = f"{m}.{name}"
                var = await obj.add_variable(ua.NodeId(key, self.ns), ua.QualifiedName(name, self.ns),
                                             ua.Variant(init, vt))
                self.nodes[key] = var
                self._types[key] = vt
        await srv.start()
        self.server = srv
        return self

    async def stop(self):
        if self.server is not None:
            await self.server.stop()
            self.server = None

    async def set(self, key: str, value, t: _dt.datetime):
        from asyncua import ua
        dv = ua.DataValue(ua.Variant(value, self._types[key]),
                          SourceTimestamp=t, ServerTimestamp=t)
        await self.nodes[key].write_value(dv)   # the demo's own server, never a plant


def replay_plan(start=DEMO_START, end=DEMO_END, seed: int = 42) -> List[Tuple[pd.Timestamp, str, object]]:
    """Time-ordered (time, node key, value) updates for the demo window."""
    w = make_example_week(seed)
    p = w["power"].copy()
    p["t"] = pd.to_datetime(p["timestamp"], utc=True)
    upd = []
    s_utc, e_utc = start.tz_convert("UTC"), end.tz_convert("UTC")
    win = p[(p["t"] >= s_utc) & (p["t"] <= e_utc)]
    for r in win.itertuples(index=False):
        if r.machine_id == "CNC-07":
            upd.append((r.t, "CNC-07.Power", float(r.power_kw) * 1000.0))       # watts
        else:
            key = "CNC-12.Power.Spindle" if r.channel == "spindle" else "CNC-12.Power.Auxiliary"
            upd.append((r.t, key, float(r.power_kw)))
    ev = w["events"].copy()
    ev["t"] = pd.to_datetime(ev["timestamp"], utc=True)
    init: Dict[str, object] = {}
    for r in ev.itertuples(index=False):
        if r.event in _STATE:
            running, mode = _STATE[r.event]
            key, val = ((f"{r.machine_id}.Running", running) if r.machine_id == "CNC-07"
                        else (f"{r.machine_id}.Mode", mode))
        elif r.event == "maintenance_done" and r.machine_id == "CNC-07":
            if s_utc <= r.t <= e_utc:
                upd.append((r.t, "CNC-07.MaintenanceDone", True))
                upd.append((r.t + pd.Timedelta(minutes=1), "CNC-07.MaintenanceDone", False))
            continue
        else:
            continue
        if r.t < s_utc:
            init[key] = val
        elif r.t <= e_utc:
            upd.append((r.t, key, val))
    pr = w["production"].copy()
    pr["t"] = pd.to_datetime(pr["timestamp"], utc=True)
    for m, g in pr.groupby("machine_id"):
        cum = g["units"].cumsum()
        before = cum[g["t"] < s_utc]
        init[f"{m}.PartCounter"] = int(before.iloc[-1]) if len(before) else 0
        for t, c in zip(g["t"], cum):
            if s_utc <= t <= e_utc:
                upd.append((t, f"{m}.PartCounter", int(c)))
    init.setdefault("CNC-07.MaintenanceDone", False)
    for k in ("CNC-07.Running", "CNC-12.Mode"):
        init.setdefault(k, False if k.endswith("Running") else "OFF")
    # power at the window start, so every node has a value stamped in the window
    first_power = {}
    for t, k, v in upd:
        if "Power" in k and k not in first_power:
            first_power[k] = v
    init.update({k: v for k, v in first_power.items() if k not in init})
    first = [(s_utc, k, v) for k, v in init.items()]
    upd.sort(key=lambda x: x[0])
    return first + upd


async def run_demo(out_dir, *, speed: float = 1200.0, start=DEMO_START, end=DEMO_END,
                   on_status=None) -> tuple:
    """Start the demo server, record its replay into ``out_dir``, stop. Returns (cfg, sink)."""
    from .config import load_config
    from .recorder import record

    plan = replay_plan(start, end)
    server = await DemoServer().start()
    try:
        # initial values, then let the recorder subscribe before replaying
        t0 = plan[0][0].to_pydatetime()
        for t, key, val in plan:
            if t > plan[0][0]:
                break
            await server.set(key, val, t0)
        cfg = load_config(demo_config(server.endpoint, server.ns))
        stop = asyncio.Event()
        rec = asyncio.ensure_future(record(cfg, out_dir, stop=stop, on_status=on_status,
                                           status_every_s=15.0))
        await asyncio.sleep(2.0)
        loop = asyncio.get_event_loop()
        wall0 = loop.time()
        sim0 = plan[0][0]
        i = 0
        while i < len(plan):
            t = plan[i][0]
            due = wall0 + (t - sim0).total_seconds() / speed
            delay = due - loop.time()
            if delay > 0:
                await asyncio.sleep(delay)
            while i < len(plan) and plan[i][0] == t:
                await server.set(plan[i][1], plan[i][2], t.to_pydatetime())
                i += 1
            if rec.done():
                break
        await asyncio.sleep(2.0)            # let the last notifications arrive
        stop.set()
        sink = await rec
        return cfg, sink
    finally:
        await server.stop()
