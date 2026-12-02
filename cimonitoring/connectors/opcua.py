"""OPC UA source (IEC 62541), read-only: browse, read and subscribe; never write.

Uses the ``asyncua`` library (LGPL-3.0, installed separately with
``pip install "ci-monitoring-simulation[opcua]"``).
"""
from __future__ import annotations

import asyncio
import logging
import pathlib
import socket
from typing import Dict, List

from .config import ItemConfig, RecorderConfig, SourceConfig
from .sink import Sink

__all__ = ["run_opcua_source", "read_once", "client_certificate"]

log = logging.getLogger("cimonitoring.connectors")
APP_URI = "urn:cimonitoring:recorder"


def _asyncua():
    try:
        import asyncua
        return asyncua
    except ImportError as exc:
        raise ImportError('OPC UA needs the asyncua package: '
                          'pip install "ci-monitoring-simulation[opcua]"') from exc


async def client_certificate(pki_dir: str):
    """Path pair (certificate, key) for this recorder, created on first use."""
    from asyncua.crypto.cert_gen import setup_self_signed_certificate
    from cryptography.x509.oid import ExtendedKeyUsageOID
    d = pathlib.Path(pki_dir).expanduser()
    d.mkdir(parents=True, exist_ok=True)
    cert, key = d / "cimonitor-client-cert.der", d / "cimonitor-client-key.pem"
    if not cert.exists() or not key.exists():
        host = socket.gethostname()
        await setup_self_signed_certificate(
            key, cert, APP_URI, host, [ExtendedKeyUsageOID.CLIENT_AUTH],
            {"countryName": "XX", "organizationName": "cimonitoring",
             "commonName": f"cimonitor recorder ({host})"})
        log.warning(f"created a client certificate for this recorder: {cert}. The OPC UA "
                    "server administrator must trust it before secure connections work.")
    return str(cert), str(key)


async def _make_client(src: SourceConfig, cfg: RecorderConfig):
    ua_mod = _asyncua()
    client = ua_mod.Client(url=src.endpoint, timeout=src.timeout_s)
    client.application_uri = APP_URI
    user, pwd = src.credentials()
    if src.username_env and not user:
        raise RuntimeError(f"environment variable {src.username_env} (user for {src.name}) is not set")
    if src.password_env and not pwd:
        raise RuntimeError(f"environment variable {src.password_env} (password for {src.name}) is not set")
    if user:
        client.set_user(user)
    if pwd:
        client.set_password(pwd)
    if src.security != "None":
        from asyncua import ua
        from asyncua.crypto import security_policies as sp
        policy = getattr(sp, f"SecurityPolicy{src.security}")
        cert, key = (src.certificate, src.private_key) if src.certificate else \
            await client_certificate(cfg.pki_dir)
        await client.set_security(policy, cert, key,
                                  server_certificate=src.server_certificate or None,
                                  mode=getattr(ua.MessageSecurityMode, src.security_mode))
    return client


def _timestamp(dv):
    return getattr(dv, "SourceTimestamp", None) or getattr(dv, "ServerTimestamp", None)


def _status_good(dv) -> bool:
    sc = getattr(dv, "StatusCode", None) or getattr(dv, "StatusCode_", None)
    if sc is None:
        return True
    try:
        return bool(sc.is_good())
    except Exception:      # pragma: no cover
        return True


def _deliver(sink: Sink, items: List[ItemConfig], dv) -> None:
    if not _status_good(dv):
        for it in items:
            sink.on_bad(it, str(getattr(dv, "StatusCode", "")))
        return
    val = dv.Value.Value if hasattr(dv.Value, "Value") else dv.Value
    for it in items:
        sink.on_value(it, val, _timestamp(dv))


class _Handler:
    def __init__(self, sink: Sink, by_node: Dict[str, List[ItemConfig]]):
        self.sink, self.by_node = sink, by_node

    def datachange_notification(self, node, val, data):
        items = self.by_node.get(node.nodeid.to_string())
        if items:
            _deliver(self.sink, items, data.monitored_item.Value)

    def status_change_notification(self, status):      # pragma: no cover
        log.warning(f"OPC UA subscription status changed: {status}")


async def run_opcua_source(src: SourceConfig, cfg: RecorderConfig, sink: Sink,
                           stop: asyncio.Event, connected: asyncio.Event = None) -> None:
    """Record from one OPC UA server until ``stop`` is set, reconnecting as needed."""
    items = cfg.items_for(src.name)
    backoff = 1.0
    while not stop.is_set():
        try:
            client = await _make_client(src, cfg)
            async with client:
                by_node: Dict[str, List[ItemConfig]] = {}
                nodes = {}
                for it in items:
                    n = client.get_node(it.address)
                    key = n.nodeid.to_string()
                    by_node.setdefault(key, []).append(it)
                    nodes[key] = n
                sink.on_connect(src.name)
                log.info(f"{src.name}: connected to {src.endpoint} ({len(nodes)} nodes)")
                if connected is not None:
                    connected.set()
                backoff = 1.0
                mode = src.mode
                if mode == "subscribe":
                    try:
                        sub = await client.create_subscription(
                            max(50.0, min(1000.0, src.sampling_s * 1000.0)), _Handler(sink, by_node))
                        await sub.subscribe_data_change(list(nodes.values()), queuesize=src.queue_size,
                                                        sampling_interval=src.sampling_s * 1000.0)
                    except Exception as exc:
                        log.warning(f"{src.name}: subscriptions not available ({exc}); polling instead.")
                        mode = "poll"
                while not stop.is_set():
                    if mode == "poll":
                        for key, n in nodes.items():
                            _deliver(sink, by_node[key], await n.read_data_value())
                    await _sleep(stop, max(src.sampling_s, 0.2) if mode == "poll" else 2.0)
                    if mode == "subscribe":
                        await client.check_connection()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if stop.is_set():
                break
            log.warning(f"{src.name}: {type(exc).__name__}: {exc}. Reconnecting in {backoff:.0f} s.")
        finally:
            sink.on_disconnect(src.name)
        if not stop.is_set():
            await _sleep(stop, backoff)
            backoff = min(60.0, backoff * 2)


async def read_once(src: SourceConfig, cfg: RecorderConfig) -> List[tuple]:
    """(item, value, timestamp or error) for every item of this source -- for --check."""
    out = []
    client = await _make_client(src, cfg)
    async with client:
        for it in cfg.items_for(src.name):
            try:
                dv = await client.get_node(it.address).read_data_value()
                if not _status_good(dv):
                    out.append((it, None, f"bad quality: {dv.StatusCode}"))
                else:
                    out.append((it, dv.Value.Value, _timestamp(dv)))
            except Exception as exc:
                out.append((it, None, f"{type(exc).__name__}: {exc}"))
    return out


async def _sleep(stop: asyncio.Event, seconds: float):
    try:
        await asyncio.wait_for(stop.wait(), timeout=seconds)
    except asyncio.TimeoutError:
        pass
