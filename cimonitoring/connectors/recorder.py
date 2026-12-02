"""Run every configured source and write the plant-data CSV files."""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Callable, Optional

from .config import RecorderConfig
from .sink import CsvWriter, Sink

__all__ = ["record", "check_sources"]

log = logging.getLogger("cimonitoring.connectors")


async def record(cfg: RecorderConfig, out_dir, *, duration_s: Optional[float] = None,
                 stop: Optional[asyncio.Event] = None,
                 on_status: Optional[Callable[[str], None]] = None,
                 status_every_s: float = 60.0) -> Sink:
    """Record until ``stop`` is set, ``duration_s`` has passed, or the task is cancelled.

    Returns the sink (its writer holds row counts). Everything buffered is flushed
    to disk before returning.
    """
    from .mqtt import run_mqtt_source
    from .opcua import run_opcua_source

    stop = stop or asyncio.Event()
    writer = CsvWriter(out_dir, cfg.timezone)
    sink = Sink(cfg, writer)
    runners = {"opcua": run_opcua_source, "mqtt": run_mqtt_source}
    tasks = [asyncio.ensure_future(runners[s.type](s, cfg, sink, stop))
             for s in cfg.sources.values()]
    t0 = last_flush = last_status = time.monotonic()
    try:
        while not stop.is_set():
            try:
                await asyncio.wait_for(stop.wait(), timeout=1.0)
            except asyncio.TimeoutError:
                pass
            now = time.monotonic()
            if cfg.clock == "wall":
                sink.tick()
            if now - last_flush >= cfg.flush_s:
                writer.flush()
                last_flush = now
            if on_status and now - last_status >= status_every_s:
                on_status(_status(sink))
                last_status = now
            if duration_s is not None and now - t0 >= duration_s:
                stop.set()
            for t in tasks:
                if t.done() and t.exception() is not None:
                    raise t.exception()
    finally:
        stop.set()
        await asyncio.gather(*tasks, return_exceptions=True)
        writer.flush()
    return sink


def _status(sink: Sink) -> str:
    w = sink.writer.rows_written
    con = ", ".join(f"{n} {'connected' if sink.connected(n) else 'NOT connected'}"
                    for n in sink.cfg.sources)
    return (f"{con} · rows written: {w['power']} power, {w['events']} events, "
            f"{w['production']} production")


def check_sources(cfg: RecorderConfig) -> list:
    """Read every item once: [(source, item, value, timestamp-or-error)]."""
    from . import mqtt, opcua
    out = []
    for s in cfg.sources.values():
        try:
            if s.type == "opcua":
                rows = asyncio.run(opcua.read_once(s, cfg))
            else:
                rows = mqtt.read_once(s, cfg)
            out += [(s, it, v, t) for it, v, t in rows]
        except Exception as exc:
            out += [(s, it, None, f"cannot connect: {type(exc).__name__}: {exc}")
                    for it in cfg.items_for(s.name)]
    return out
