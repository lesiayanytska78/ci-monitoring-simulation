"""Entry point for the hosted public demo (Streamlit Community Cloud).

The app itself lives in the package (cimonitoring/app/main.py); this file only
starts it. app/requirements.txt pins the released package version the demo runs.
Locally, use `cimonitor app` instead.
"""
from cimonitoring.app.main import main

main()
