"""``python -m cimonitoring`` is the same as the ``cimonitor`` command."""
import sys

from .cli import main

sys.exit(main())
