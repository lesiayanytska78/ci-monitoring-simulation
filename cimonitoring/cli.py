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
    g.add_argument("--power", required=True, metavar="CSV", help="power.csv (required)")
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

    e = sub.add_parser("example", help="write the synthetic example week (CSV files) to a folder")
    e.add_argument("folder", help="folder to write power.csv, events.csv, production.csv, grid.csv, faults.csv")
    e.add_argument("--seed", type=int, default=42)
    e.add_argument("--brillinger", metavar="PATH",
                   help="use measured spindle power from the Brillinger et al. (2025) CNC dataset "
                        "(its 'Raw Datasets (.json)' folder, or a real_profiles.npz); "
                        "download it from https://doi.org/10.17632/gtvvwmz7r7.2 (CC BY 4.0)")
    return p


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "run":
        return _run(args, parser)
    if args.command == "example":
        return _example(args)
    parser.print_help()
    return EXIT_USAGE


def _example(args) -> int:
    from .examples import write_example_week
    profiles = None
    kind = "synthetic"
    if args.brillinger:
        from .brillinger import load_profiles
        try:
            profiles = load_profiles(args.brillinger)
        except (OSError, ValueError) as exc:
            print(f"cimonitor: {exc}", file=sys.stderr)
            return EXIT_INPUT
        kind = (f"semi-synthetic ({len(profiles)} measured spindle traces from the Brillinger "
                "et al. 2025 dataset, CC BY 4.0; schedule, auxiliary load, counts and faults modelled)")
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
    try:
        plant = load_plant_data(
            args.power, events=args.events, production=args.production, grid=args.grid,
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
    inputs = [x for x in (args.power, args.events, args.production, args.grid) if x]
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
