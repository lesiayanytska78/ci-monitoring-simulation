"""cimonitoring.connectors -- record plant data from OPC UA servers and MQTT brokers.

The recorder reads the machine data a plant already publishes and writes it in
the CSV format of docs/input-format.md, so ``cimonitor run`` analyses it with the
same validation and detectors as a CSV export. Configuration: docs/connectors.md.

    cimonitor record --config plant.yaml --out data/
    cimonitor run --data data/ --report report.html

READ-ONLY: the recorder only reads and subscribes. It never writes to an OPC UA
node and never publishes an MQTT message (enforced by tests/test_connectors.py).

Optional dependencies: ``pip install "ci-monitoring-simulation[connectors]"``
(asyncua for OPC UA, paho-mqtt for MQTT, PyYAML for the configuration file).
"""
from .config import ConfigError, ItemConfig, RecorderConfig, SourceConfig, load_config
from .sink import CsvWriter, Sink

__all__ = ["ConfigError", "ItemConfig", "RecorderConfig", "SourceConfig", "load_config",
           "CsvWriter", "Sink", "record", "check_sources", "load_recorded"]


def record(*args, **kwargs):
    """See ``cimonitoring.connectors.recorder.record`` (a coroutine)."""
    from .recorder import record as _record
    return _record(*args, **kwargs)


def check_sources(cfg):
    from .recorder import check_sources as _check
    return _check(cfg)


def load_recorded(folder):
    """Concatenate the daily files under ``folder`` into {power, events, production} frames
    (missing kinds are None), ready for ``cimonitoring.load_plant_data``."""
    import pathlib

    import pandas as pd
    root = pathlib.Path(folder)
    out = {}
    for kind in ("power", "events", "production", "grid"):
        files = sorted(set(root.glob(f"{kind}.csv")) | set(root.glob(f"*/{kind}.csv")))
        frames = [pd.read_csv(f, dtype=str, keep_default_na=False) for f in files]
        out[kind] = pd.concat(frames, ignore_index=True) if frames else None
    return out
