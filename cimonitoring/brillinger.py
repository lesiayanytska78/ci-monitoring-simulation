"""cimonitoring.brillinger -- real spindle-power traces from the open Brillinger CNC dataset.

The Brillinger et al. (2025) CNC machining dataset (Mendeley Data,
DOI 10.17632/gtvvwmz7r7.2, licence CC BY 4.0) records the servo-drive power of
real milling jobs. It is NOT redistributed with this package. After downloading
and unzipping it, the traces can be turned into a week of plant data in the
format of docs/input-format.md:

    cimonitor example demo_real --brillinger "<path to Raw Datasets (.json)>"

or, in Python:

    >>> from cimonitoring.brillinger import load_profiles
    >>> from cimonitoring.examples import write_example_week
    >>> profiles = load_profiles("Raw Datasets (.json)")        # doctest: +SKIP
    >>> write_example_week("demo_real", profiles=profiles)      # doctest: +SKIP

The result is SEMI-SYNTHETIC, as in the papers' real-data check: the spindle
channel is the measured drive power (regenerative-braking negatives clipped to
zero, averaged to 1 s, job traces tiled to fill each production run); the
auxiliary load, the shift schedule, the unit counts and the injected faults are
modelled. ``path`` may also be a ``real_profiles.npz`` written by
``paper2_anchored_detector/extract_brillinger_profiles.py``.

Five extracted job traces ship with the package (``bundled_profiles()``, file
``cimonitoring/data/brillinger_profiles.npz``, CC BY 4.0), so the semi-synthetic
week can also be built without downloading the dataset:
``cimonitor example demo_real --brillinger bundled``.

Please cite the dataset when you use it: Brillinger, M. et al. (2025), Mendeley
Data, https://doi.org/10.17632/gtvvwmz7r7.2 (CC BY 4.0).
"""
from __future__ import annotations

import glob
import json
import os
from typing import Dict

import numpy as np

__all__ = ["load_profiles", "bundled_profiles", "DATASET_DOI", "ATTRIBUTION"]

DATASET_DOI = "10.17632/gtvvwmz7r7.2"
ATTRIBUTION = ("Measured spindle power from Brillinger, M. (2025). CNC Machining Data Repository - Geometry, NC Code & High-Frequency Energy Consumption Data for Aluminum and Plastic Machining. "
               "Mendeley Data, V2, https://doi.org/10.17632/gtvvwmz7r7.2, licensed CC BY 4.0 "
               "(spindle channel extracted, negative values clipped, 1-s means).")
SPINDLE_POWER_COLUMN = 75    # POWER|5 (spindle drive power) in the HFData rows
SAMPLES_PER_SECOND = 500     # ~500 Hz servo cycle


def bundled_profiles() -> Dict[str, np.ndarray]:
    """The five job traces shipped with the package (``cimonitoring/data``,
    CC BY 4.0, see ``ATTRIBUTION``), so no download is needed."""
    import pathlib
    return load_profiles(str(pathlib.Path(__file__).parent / "data" / "brillinger_profiles.npz"))


def load_profiles(path: str, min_seconds: int = 6) -> Dict[str, np.ndarray]:
    """Per-job spindle power in kW at 1 s, keyed by job name.

    ``path`` is the dataset's "Raw Datasets (.json)" folder (searched
    recursively) or a ``.npz`` file of already extracted profiles.
    """
    if str(path).endswith(".npz"):
        with np.load(path) as z:
            prof = {k: np.asarray(z[k], float) for k in z.files}
    else:
        prof = {}
        files = [f for f in glob.glob(os.path.join(str(path), "**", "*.json"), recursive=True)
                 if "config" not in os.path.basename(f).lower()]
        if not files:
            raise FileNotFoundError(
                f"no .json job files under {path!r}. Point to the 'Raw Datasets (.json)' "
                f"folder of the Brillinger dataset (DOI {DATASET_DOI}).")
        for f in sorted(files):
            v = _read_job(f)
            if v is not None:
                prof[os.path.splitext(os.path.basename(f))[0]] = v
    prof = {k: v for k, v in prof.items() if len(v) >= min_seconds}
    if not prof:
        raise ValueError(f"no spindle-power traces of at least {min_seconds} s found in {path!r}.")
    return prof


def _read_job(fname: str):
    try:
        with open(fname, encoding="utf-8") as fh:
            d = json.load(fh)
    except (OSError, ValueError):
        return None
    vals = []
    for blk in d.get("Payload", []) if isinstance(d, dict) else []:
        for row in blk.get("HFData") or []:
            if len(row) > SPINDLE_POWER_COLUMN:
                vals.append(row[SPINDLE_POWER_COLUMN])
    if not vals:
        return None
    v = np.clip(np.asarray(vals, float), 0.0, None) / 1000.0     # regen clip, W -> kW
    n = (len(v) // SAMPLES_PER_SECOND) * SAMPLES_PER_SECOND
    if n == 0:
        return None
    return v[:n].reshape(-1, SAMPLES_PER_SECOND).mean(axis=1)
