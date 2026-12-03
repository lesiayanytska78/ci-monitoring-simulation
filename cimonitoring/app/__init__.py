"""cimonitoring.app -- the Streamlit web app (``cimonitor app``).

Needs the optional extra: ``pip install "ci-monitoring-simulation[app]"``.
"""
import pathlib

SCRIPT = pathlib.Path(__file__).with_name("streamlit_app.py")

__all__ = ["SCRIPT"]
