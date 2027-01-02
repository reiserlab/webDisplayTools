#!/usr/bin/env python3
"""The hardware pass of G6 Studio (scripts/studio-smoke/g6_studio_hw.py) against the simulated controller.

The pass opens g6_studio.html in a headless Chrome and talks through its own serial bridge, as on
the bench; the controller is the firmware built for the computer (sim/README.md). `--strict`: a
check that could not be made fails the pass. No serial port is opened. Needs a local Chrome or
Edge; without one the test is left out, and says so."""
import subprocess
import sys
import tempfile
from pathlib import Path

smoke = Path(__file__).resolve().parents[1] / 'scripts' / 'studio-smoke'
sys.path.insert(0, str(smoke))
from cdp import find_chrome  # noqa: E402

try:
    find_chrome()
except SystemExit as e:
    print('SKIPPED: ' + str(e))
    sys.exit(0)
with tempfile.TemporaryDirectory(prefix='g6-studio-hw-sim-') as tmp:
    sys.exit(subprocess.run([sys.executable, str(smoke / 'g6_studio_hw.py'), '--device', 'sim', '--card', '--strict', '--out', tmp + '/pass']).returncode)
