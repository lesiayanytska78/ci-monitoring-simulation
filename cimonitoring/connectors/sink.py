"""Turn tag values into rows of the plant-data CSV format and write them to disk.

``Sink`` is protocol-independent: the OPC UA and MQTT sources hand it
``(item, value, timestamp)`` and it writes power, events and production rows in
the format of docs/input-format.md, one folder per local day.
"""
from __future__ import annotations

import csv
import datetime as _dt
import logging
import math
import pathlib
import threading
from typing import Dict, List, Optional, Tuple

import pandas as pd

from .config import ItemConfig, RecorderConfig, normalise_value

__all__ = ["Sink", "CsvWriter", "FILES"]

log = logging.getLogger("cimonitoring.connectors")

FILES = {
    "power": ["timestamp", "machine_id", "channel", "power_kw"],
    "events": ["timestamp", "machine_id", "event", "note"],
    "production": ["timestamp", "machine_id", "units"],
}
UTC = _dt.timezone.utc
_DATA_GRACE_S = 15 * 60            # replays: notifications for one node may lag others
_MAX_HOLD_STEPS = 24 * 60          # never fill more than a day of 1-min holds at once


def utc(ts) -> _dt.datetime:
    """A timezone-aware UTC datetime (naive values are taken as UTC, as OPC UA sends them)."""
    if ts is None:
        return _dt.datetime.now(UTC)
    if isinstance(ts, pd.Timestamp):
        ts = ts.to_pydatetime()
    return ts.replace(tzinfo=UTC) if ts.tzinfo is None else ts.astimezone(UTC)


class CsvWriter:
    """Buffers rows and appends them to <out>/<YYYY-MM-DD>/<file>.csv on flush."""

    def __init__(self, out_dir, timezone: str = "UTC"):
        self.out = pathlib.Path(out_dir)
        self.tz = timezone
        self._buf: Dict[str, List[Tuple[_dt.datetime, list]]] = {k: [] for k in FILES}
        self._lock = threading.Lock()
        self.rows_written = {k: 0 for k in FILES}

    def add(self, kind: str, ts: _dt.datetime, values: list) -> None:
        with self._lock:
            self._buf[kind].append((ts, values))

    def _local(self, ts: _dt.datetime) -> pd.Timestamp:
        return pd.Timestamp(ts).tz_convert(self.tz)

    def flush(self) -> int:
        with self._lock:
            buf, self._buf = self._buf, {k: [] for k in FILES}
        n = 0
        for kind, rows in buf.items():
            by_day: Dict[str, list] = {}
            for ts, vals in rows:
                loc = self._local(ts)
                stamp = loc.isoformat(timespec="milliseconds" if loc.microsecond else "seconds")
                by_day.setdefault(loc.strftime("%Y-%m-%d"), []).append([stamp] + vals)
            for day, lines in by_day.items():
                path = self.out / day / f"{kind}.csv"
                path.parent.mkdir(parents=True, exist_ok=True)
                new = not path.exists()
                with open(path, "a", newline="", encoding="utf-8") as fh:
                    wr = csv.writer(fh)
                    if new:
                        wr.writerow(FILES[kind])
                    wr.writerows(lines)
                n += len(lines)
                self.rows_written[kind] += len(lines)
        return n


class _ItemState:
    __slots__ = ("last_ts", "last_kw", "anchor_clock", "anchor_ts", "repeats",
                 "last_norm", "last_event", "counter", "bad_values")

    def __init__(self):
        self.last_ts = None          # power: timestamp of the last row written
        self.last_kw = None
        self.anchor_clock = None     # clock when the last real value arrived
        self.anchor_ts = None        # its timestamp
        self.repeats = 0             # held rows written since then
        self.last_norm = None        # state/event: last normalised value
        self.last_event = None
        self.counter = None          # units: last counter reading
        self.bad_values = 0


class Sink:
    """Thread-safe: sources may call ``on_value`` from any thread."""

    def __init__(self, cfg: RecorderConfig, writer: CsvWriter):
        self.cfg = cfg
        self.writer = writer
        self._lock = threading.RLock()
        self._state = {it.key: _ItemState() for it in cfg.items}
        self._connected = {s: False for s in cfg.sources}
        self._data_clock: Dict[str, _dt.datetime] = {}
        self._shift_checked: Optional[_dt.datetime] = None
        self.values_received = 0
        self._warned = set()

    # --- connection status ------------------------------------------------
    def on_connect(self, source: str) -> None:
        with self._lock:
            self._connected[source] = True

    def on_disconnect(self, source: str) -> None:
        """Values held so far are written up to now; after that, nothing is held:
        a lost connection must become a gap."""
        with self._lock:
            if self._connected.get(source):
                self._fill_until_now(source)
            self._connected[source] = False
            for it in self.cfg.items_for(source):
                st = self._state[it.key]
                st.anchor_clock = st.anchor_ts = None

    def _fill_until_now(self, source: str) -> None:
        hold = _dt.timedelta(seconds=self.cfg.hold_s)
        now = _dt.datetime.now(UTC)
        for it in self.cfg.items_for(source):
            st = self._state[it.key]
            if it.kind != "power" or st.anchor_clock is None:
                continue
            clock = self._data_clock.get(source) if self.cfg.clock == "data" else now
            if clock is None:
                continue
            steps = int((clock - st.anchor_clock) / hold)
            if steps - st.repeats > _MAX_HOLD_STEPS:
                continue
            while st.repeats < steps:
                st.repeats += 1
                t = st.anchor_ts + st.repeats * hold
                if st.last_ts is None or t > st.last_ts:
                    self.writer.add("power", t, [it.machine, it.channel, _fmt(st.last_kw)])
                    st.last_ts = t

    def connected(self, source: str) -> bool:
        return self._connected.get(source, False)

    # --- values -------------------------------------------------------------
    def on_bad(self, item: ItemConfig, reason: str) -> None:
        """A value with bad quality: stop holding the last good one."""
        with self._lock:
            st = self._state[item.key]
            st.anchor_clock = st.anchor_ts = None
            self._warn_once(("bad", item.key), f"{item.machine}: {item.address} reported bad quality "
                                               f"({reason}); no value recorded until it recovers.")

    def on_value(self, item: ItemConfig, value, ts=None) -> None:
        ts = utc(ts)
        with self._lock:
            self.values_received += 1
            st = self._state[item.key]
            if item.kind == "power":
                self._power(item, st, value, ts)
            elif item.kind == "state":
                self._state_event(item, st, value, ts)
            elif item.kind == "event":
                self._mapped_event(item, st, value, ts)
            elif item.kind == "units":
                self._units(item, st, value, ts)
            if self.cfg.clock == "data" and item.kind == "power":
                # replays: time advances with the power data only (a tag that never
                # changed may carry an old or unrelated timestamp)
                prev = self._data_clock.get(item.source)
                if prev is None or ts > prev:
                    self._data_clock[item.source] = ts
                self._tick_locked(None)

    def _power(self, item, st, value, ts):
        try:
            kw = float(value) * item.scale / (1000.0 if item.unit == "W" else 1.0)
            if not math.isfinite(kw):
                raise ValueError
        except (TypeError, ValueError):
            st.bad_values += 1
            self._warn_once(("num", item.key), f"{item.machine}: {item.address} sent a non-numeric "
                                               f"power value ({value!r}); such values are skipped.")
            return
        if st.last_ts is not None and ts <= st.last_ts:
            return                                   # duplicate or out of order
        # the previous value held until now (servers report changes only):
        # write it for the intervals in between, unless that stretch is too long
        if st.anchor_ts is not None and st.last_kw is not None:
            hold = _dt.timedelta(seconds=self.cfg.hold_s)
            steps = int((ts - st.anchor_ts) / hold)
            if steps <= _MAX_HOLD_STEPS:
                for j in range(st.repeats + 1, steps + 1):
                    t = st.anchor_ts + j * hold
                    if t < ts and t > st.last_ts:
                        self.writer.add("power", t, [item.machine, item.channel, _fmt(st.last_kw)])
                        st.last_ts = t
        self.writer.add("power", ts, [item.machine, item.channel, _fmt(kw)])
        st.last_ts, st.last_kw = ts, kw
        st.anchor_ts, st.anchor_clock, st.repeats = ts, self._clock(item.source, ts), 0

    def _state_event(self, item, st, value, ts):
        if item.running is not None:
            on = normalise_value(value) in ("true", "1", "on", "yes")
            ev = "job_start" if on == item.running else "job_end"
        else:
            ev = item.mapping.get(normalise_value(value))
            if ev is None:
                self._warn_once(("map", item.key, normalise_value(value)),
                                f"{item.machine}: value {value!r} of {item.address} is not in the "
                                "mode map; ignored.")
                return
        if ev != st.last_event:
            self.writer.add("events", ts, [item.machine, ev, f"{item.source}:{item.address}={value}"])
            st.last_event = ev

    def _mapped_event(self, item, st, value, ts):
        norm = normalise_value(value)
        changed = norm != st.last_norm
        first = st.last_norm is None
        st.last_norm = norm
        ev = item.mapping.get(norm)
        # an event fires when the tag changes TO a mapped value (not on the first
        # reading, which only tells the current value, e.g. a stale "done" flag)
        if ev and changed and not first:
            self.writer.add("events", ts, [item.machine, ev, f"{item.source}:{item.address}={value}"])

    def _units(self, item, st, value, ts):
        try:
            u = float(value)
        except (TypeError, ValueError):
            self._warn_once(("num", item.key), f"{item.machine}: {item.address} sent a non-numeric "
                                               f"unit count ({value!r}); skipped.")
            return
        if item.cumulative:
            prev, st.counter = st.counter, u
            if prev is None:
                return                                   # first reading only sets the reference
            d = u - prev
            if d < 0:
                self._warn_once(("reset", item.key), f"{item.machine}: unit counter went backwards "
                                                     f"({prev:g} → {u:g}); treated as a reset.")
                return
            if d == 0:
                return
            u = d
        if u < 0:
            return
        self.writer.add("production", ts, [item.machine, _fmt(u)])

    # --- time-driven work: hold unchanged values, shift starts ----------------
    def tick(self, now=None) -> None:
        """Call about once a second (wall clock); in data-clock mode it is driven by the data."""
        with self._lock:
            self._tick_locked(utc(now))

    def _clock(self, source, ts):
        if self.cfg.clock == "data":
            prev = self._data_clock.get(source)
            return max(prev, ts) if prev else ts
        return _dt.datetime.now(UTC)

    def _tick_locked(self, now):
        hold = _dt.timedelta(seconds=self.cfg.hold_s)
        grace = _dt.timedelta(seconds=self.cfg.hold_s if self.cfg.clock == "wall"
                              else max(self.cfg.hold_s, _DATA_GRACE_S))
        for it in self.cfg.items:
            if it.kind != "power" or not self._connected.get(it.source, False):
                continue
            st = self._state[it.key]
            if st.anchor_clock is None:
                continue
            clock = self._data_clock.get(it.source) if self.cfg.clock == "data" else now
            if clock is None:
                continue
            # a held row is written only once the clock is well past it, so that a real
            # value still in flight (notifications arrive in bursts) is not shadowed
            k = int((clock - st.anchor_clock - grace) / hold)
            if k - st.repeats > _MAX_HOLD_STEPS:
                self._warn_once(("jump", it.key), f"{it.machine}: time jumped by more than a day "
                                                  "with no new value; not filled.")
                st.anchor_clock = st.anchor_ts = None
                continue
            while st.repeats < k:
                st.repeats += 1
                t = st.anchor_ts + st.repeats * hold
                if st.last_ts is None or t > st.last_ts:
                    self.writer.add("power", t, [it.machine, it.channel, _fmt(st.last_kw)])
                    st.last_ts = t
        self._shifts(now if self.cfg.clock == "wall" else
                     (max(self._data_clock.values()) if self._data_clock else None))

    def _shifts(self, clock):
        if clock is None or not self.cfg.shift_starts:
            return
        if self._shift_checked is None:
            self._shift_checked = clock
            return
        if clock <= self._shift_checked:
            return
        tz = self.cfg.timezone
        day = pd.Timestamp(self._shift_checked).tz_convert(tz).normalize()
        end = pd.Timestamp(clock)
        while day <= end.tz_convert(tz).normalize():
            for t in self.cfg.shift_starts:
                local = pd.Timestamp(_dt.datetime.combine(day.date(), t))
                try:
                    at = local.tz_localize(tz, nonexistent="shift_forward", ambiguous=True)
                except Exception:      # pragma: no cover
                    continue
                at = at.tz_convert("UTC").to_pydatetime()
                if self._shift_checked < at <= clock:
                    for m in self.cfg.machines:
                        self.writer.add("events", at, [m, "shift_start", "schedule"])
            day += pd.Timedelta(days=1)
        self._shift_checked = clock

    # --- misc ---------------------------------------------------------------
    def _warn_once(self, key, msg):
        if key not in self._warned:
            self._warned.add(key)
            log.warning(msg)


def _fmt(x: float) -> str:
    return f"{x:.6g}"
