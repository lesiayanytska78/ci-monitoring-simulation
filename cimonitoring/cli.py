"""Command line: ``cimonitor``.

    cimonitor run --power power.csv --events events.csv --report report.html
    cimonitor example demo_data

Run ``cimonitor run --help`` for all options. The input format is described in
docs/input-format.md.
"""
from __future__ import annotations

import argparse
import sys
from typing import List, Optional

from . import __version__
from .io import DEFAULT_EF_G_PER_KWH, PROFILES, InputError, load_plant_data

EXIT_OK, EXIT_INPUT, EXIT_USAGE = 0, 2, 64


def _map_arg(text: str):
    if "=" not in text:
        raise argparse.ArgumentTypeError(f'--map expects canonical=actual, e.g. power_kw=Leistung_kW (got "{text}")')
    k, v = text.split("=", 1)
    return k.strip(), v.strip()


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="cimonitor",
        description="Detect energy anomalies in machine power data with the conventional "
                    "rolling-baseline detector and the event-anchored CUSUM detector.")
    p.add_argument("--version", action="version", version=f"cimonitor {__version__}")
    sub = p.add_subparsers(dest="command", metavar="command")

    r = sub.add_parser("run", help="analyse plant CSV files and write a report",
                       description="Analyse plant CSV files (format: docs/input-format.md).")
    g = r.add_argument_group("input files")
    g.add_argument("--power", metavar="CSV", help="power.csv (required unless --data is given)")
    g.add_argument("--data", metavar="FOLDER",
                   help="folder written by `cimonitor record` (daily subfolders); "
                        "--power/--events/--production given as well are added to it")
    g.add_argument("--events", metavar="CSV", help="events.csv: job_start/job_end/shift_start/… (strongly recommended)")
    g.add_argument("--production", metavar="CSV", help="production.csv: units per interval (optional)")
    g.add_argument("--grid", metavar="CSV", help="grid.csv: grid carbon intensity, for reporting (optional)")
    o = r.add_argument_group("output")
    o.add_argument("--report", metavar="HTML", default="report.html",
                   help="HTML report to write (default: report.html)")
    o.add_argument("--anomalies-csv", metavar="CSV", help="also write the anomaly list as CSV")
    o.add_argument("--title", default="Energy anomaly report", help="report title")
    f = r.add_argument_group("reading options")
    f.add_argument("--timezone", metavar="TZ", help="time zone for timestamps without a UTC offset, e.g. Europe/Berlin")
    f.add_argument("--power-unit", choices=["kW", "W"], default="kW", help="unit of the power column (default kW)")
    f.add_argument("--power-column", choices=["power_kw", "energy_kwh"], default="power_kw",
                   help="read power_kw (default) or a cumulative energy_kwh meter column")
    f.add_argument("--cumulative", action="store_true", help="the energy_kwh column is a running meter counter")
    f.add_argument("--cumulative-units", action="store_true", help="production units are a running counter")
    f.add_argument("--map", type=_map_arg, action="append", default=[], metavar="CANONICAL=ACTUAL",
                   help="use a differently named column, e.g. --map power_kw=Leistung_kW (repeatable)")
    f.add_argument("--emission-factor", type=float, default=DEFAULT_EF_G_PER_KWH, metavar="G_PER_KWH",
                   help=f"constant grid factor when no grid.csv is given (default {DEFAULT_EF_G_PER_KWH:g})")
    d = r.add_argument_group("detector")
    d.add_argument("--profile", choices=sorted(PROFILES), default="real",
                   help='operating point: "real" (default; k=0.10, h=2.0/4.0) or "paper" (h=1.0/2.0)')
    r.add_argument("-q", "--quiet", action="store_true", help="print only errors")

    rc = sub.add_parser("record", help="record plant data from OPC UA servers / MQTT brokers (read-only)",
                        description="Record plant data from OPC UA servers and MQTT brokers into the "
                                    "CSV format of docs/input-format.md. Read-only: never writes to a "
                                    "machine or publishes a message. Configuration: docs/connectors.md.")
    rc.add_argument("--config", metavar="YAML", help="recorder configuration")
    rc.add_argument("--out", metavar="FOLDER", default="data", help="output folder (default: data)")
    rc.add_argument("--duration", type=float, metavar="MIN", help="stop after this many minutes")
    rc.add_argument("--check", action="store_true",
                    help="check the configuration, read every tag/topic once, print the values and exit")
    rc.add_argument("--demo", action="store_true",
                    help="start a local OPC UA demo server that replays the synthetic example week "
                         "(Tue-Wed) and record it; needs the [opcua] extra")
    rc.add_argument("--speed", type=float, default=1800.0,
                    help="demo replay speed (default 1800: one hour of data in 2 s)")
    rc.add_argument("-v", "--verbose", action="store_true", help="log connection details")

    ap = sub.add_parser("app", help="open the web app in your browser (needs the [app] extra)",
                        description="Start the Streamlit web app on this computer. Files you "
                                    "upload stay on this computer.")
    ap.add_argument("--port", type=int, default=8501, help="port (default 8501)")
    ap.add_argument("--no-browser", action="store_true", help="do not open a browser window")

    e = sub.add_parser("example", help="write the synthetic example week (CSV files) to a folder")
    e.add_argument("folder", help="folder to write power.csv, events.csv, production.csv, grid.csv, faults.csv")
    e.add_argument("--seed", type=int, default=42)
    e.add_argument("--brillinger", metavar="PATH",
                   help="use measured spindle power from the Brillinger (2025) CNC machining dataset "
                        "(its 'Raw Datasets (.json)' folder, a real_profiles.npz, or 'bundled' for "
                        "the five job traces shipped with the package); "
                        "download it from https://doi.org/10.17632/gtvvwmz7r7.2 (CC BY 4.0)")
    return p


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "run":
        return _run(args, parser)
    if args.command == "example":
        return _example(args)
    if args.command == "record":
        return _record(args, parser)
    if args.command == "app":
        return _app(args)
    parser.print_help()
    return EXIT_USAGE


def _example(args) -> int:
    from .examples import write_example_week
    profiles = None
    kind = "synthetic"
    if args.brillinger:
        from .brillinger import bundled_profiles, load_profiles
        try:
            profiles = (bundled_profiles() if args.brillinger == "bundled"
                        else load_profiles(args.brillinger))
        except (OSError, ValueError) as exc:
            print(f"cimonitor: {exc}", file=sys.stderr)
            return EXIT_INPUT
        kind = (f"semi-synthetic ({len(profiles)} measured spindle traces from the Brillinger "
                "(2025) dataset, CC BY 4.0; schedule, auxiliary load, counts and faults modelled)")
    paths = write_example_week(args.folder, seed=args.seed, profiles=profiles)
    print(f"Wrote {kind} example data to {args.folder}/: " + ", ".join(p.name for p in paths.values()))
    f = args.folder.rstrip("/")
    print(f"Try:  cimonitor run --power {f}/power.csv --events {f}/events.csv "
          f"--production {f}/production.csv --grid {f}/grid.csv --report report.html")
    return EXIT_OK


def _run(args, parser) -> int:
    from .analysis import analyse_plant
    from .report import write_report
    if args.cumulative and args.power_column != "energy_kwh":
        parser.error("--cumulative needs --power-column energy_kwh")
    if args.power_column == "energy_kwh" and not args.cumulative:
        parser.error("--power-column energy_kwh is read as a meter counter; add --cumulative")
    if not args.power and not args.data:
        parser.error("give --power power.csv, or --data FOLDER written by cimonitor record")
    power, events, production, grid = args.power, args.events, args.production, args.grid
    if args.data:
        from .connectors import load_recorded
        rec = load_recorded(args.data)
        if rec["power"] is None:
            print(f"cimonitor: no power.csv found in {args.data} or its subfolders.", file=sys.stderr)
            return EXIT_INPUT
        power, events, production, grid = (_combine(rec[k], x) for k, x in
                                           (("power", power), ("events", events),
                                            ("production", production), ("grid", grid)))
    try:
        plant = load_plant_data(
            power, events=events, production=production, grid=grid,
            timezone=args.timezone, power_unit=args.power_unit, column_map=dict(args.map),
            cumulative_energy=args.cumulative, cumulative_units=args.cumulative_units,
            emission_factor_g_per_kwh=args.emission_factor)
    except InputError as exc:
        print(f"cimonitor: the input cannot be analysed ({len(exc.issues)} problem"
              f"{'s' if len(exc.issues) != 1 else ''}):", file=sys.stderr)
        for i in exc.issues:
            print(f"  {i}", file=sys.stderr)
        return EXIT_INPUT
    if not args.quiet:
        for i in plant.warnings:
            print(f"  {i}", file=sys.stderr)
    result = analyse_plant(plant, profile=args.profile)
    inputs = [x for x in (args.data, args.power, args.events, args.production, args.grid) if x]
    write_report(result, args.report, title=args.title, inputs=inputs)
    if args.anomalies_csv:
        result.anomalies_frame().to_csv(args.anomalies_csv, index=False)
    if not args.quiet:
        n = len(result.anomalies)
        print(f"{len(result.machines)} machine(s) analysed, {n} anomal{'y' if n == 1 else 'ies'} "
              f"found. Report: {args.report}")
        tz = plant.display_tz
        for a in result.anomalies:
            print(f"  {a.machine_id:<12} {a.start.tz_convert(tz):%a %d %b %H:%M}  "
                  f"{a.detected_by:<20} excess ≈ {a.excess_kw:.2f} kW")
    return EXIT_OK


if __name__ == "__main__":     # pragma: no cover
    sys.exit(main())


def _combine(recorded, extra):
    """Recorded frame plus an extra CSV file given on the command line (e.g. events
    typed in by hand)."""
    import pandas as pd
    if extra is None:
        return recorded
    more = pd.read_csv(extra, dtype=str, keep_default_na=False)
    return more if recorded is None else pd.concat([recorded, more], ignore_index=True)


def _record(args, parser) -> int:
    import asyncio
    import logging
    try:
        from .connectors import ConfigError, load_config
    except ImportError as exc:        # pragma: no cover
        print(f"cimonitor: {exc}", file=sys.stderr)
        return EXIT_INPUT
    logging.basicConfig(format="  %(message)s")
    logging.getLogger("cimonitoring").setLevel(logging.INFO if args.verbose else logging.WARNING)
    if not args.verbose:
        logging.getLogger("asyncua").setLevel(logging.ERROR)
    if args.demo:
        return _record_demo(args)
    if not args.config:
        parser.error("record needs --config plant.yaml (or --demo)")
    try:
        cfg = load_config(args.config)
    except ConfigError as exc:
        print(f"cimonitor: the configuration cannot be used ({len(exc.problems)} problem"
              f"{'s' if len(exc.problems) != 1 else ''}):", file=sys.stderr)
        for p in exc.problems:
            print(f"  {p}", file=sys.stderr)
        return EXIT_INPUT
    except ImportError as exc:
        print(f"cimonitor: {exc}", file=sys.stderr)
        return EXIT_INPUT
    for w in cfg.warnings:
        print(f"  warning: {w}", file=sys.stderr)
    try:
        if args.check:
            return _check(cfg)
        from .connectors.recorder import record
        print(f"Recording {len(cfg.machines)} machine(s) from {len(cfg.sources)} source(s) into "
              f"{args.out}/ (read-only). Stop with Ctrl+C.")
        duration = args.duration * 60.0 if args.duration else None
        sink = asyncio.run(record(cfg, args.out, duration_s=duration,
                                  on_status=lambda m: print(f"  {m}")))
    except ImportError as exc:
        print(f"cimonitor: {exc}", file=sys.stderr)
        return EXIT_INPUT
    except KeyboardInterrupt:
        print("\nStopped; everything received so far is written.")
        return EXIT_OK
    w = sink.writer.rows_written
    print(f"Done: {w['power']} power rows, {w['events']} events, {w['production']} production rows "
          f"in {args.out}/. Analyse with:  cimonitor run --data {args.out} --report report.html")
    return EXIT_OK


def _check(cfg) -> int:
    from .connectors import check_sources
    ok = True
    print(f"{'machine':<12} {'what':<7} {'source':<10} value / problem")
    for s, it, v, t in check_sources(cfg):
        what = it.kind + (f":{it.channel}" if it.channel else "")
        if v is None:
            ok = False
            print(f"{it.machine:<12} {what:<7} {s.name:<10} PROBLEM  {it.address}: {t}")
        else:
            print(f"{it.machine:<12} {what:<7} {s.name:<10} {v!r}  ({it.address}, {t})")
    print("All tags and topics answered." if ok else "Some tags or topics did not answer (see above).")
    return EXIT_OK if ok else EXIT_INPUT


def _record_demo(args) -> int:
    import asyncio
    try:
        import asyncua  # noqa: F401  (only checks that the extra is installed)
    except ImportError:
        print('cimonitor: the demo needs OPC UA support: pip install "ci-monitoring-simulation[opcua]"',
              file=sys.stderr)
        return EXIT_INPUT
    from .connectors.demo import DEMO_END, DEMO_START, run_demo
    hours = (DEMO_END - DEMO_START).total_seconds() / 3600.0
    print(f"Demo: a local OPC UA server replays {hours:.0f} h of the SYNTHETIC example week "
          f"(two machines, known faults) at {args.speed:g}x; recording into {args.out}/ "
          f"(about {hours * 3600 / args.speed / 60:.1f} min).")
    cfg, sink = asyncio.run(run_demo(args.out, speed=args.speed, on_status=lambda m: print(f"  {m}")))
    w = sink.writer.rows_written
    print(f"Done: {w['power']} power rows, {w['events']} events, {w['production']} production rows.")
    print(f"Analyse with:  cimonitor run --data {args.out} --report report.html")
    return EXIT_OK


def _app(args) -> int:
    import subprocess
    try:
        import streamlit  # noqa: F401  (only checks that the extra is installed)
    except ImportError:
        print('cimonitor: the web app needs Streamlit: pip install "ci-monitoring-simulation[app]"',
              file=sys.stderr)
        return EXIT_INPUT
    from .app import SCRIPT
    cmd = [sys.executable, "-m", "streamlit", "run", str(SCRIPT), "--server.port", str(args.port),
           "--server.address", "localhost", "--browser.gatherUsageStats", "false",
           "--client.toolbarMode", "viewer"]
    if args.no_browser:
        cmd += ["--server.headless", "true"]
    print(f"Starting the web app at http://localhost:{args.port}  (stop with Ctrl+C)")
    try:
        return subprocess.call(cmd)
    except KeyboardInterrupt:
        return EXIT_OK
