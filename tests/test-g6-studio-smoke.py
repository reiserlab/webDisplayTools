#!/usr/bin/env python3
"""g6_studio.html in a headless Chrome on the simulated controller: scripts/studio-smoke/g6_studio_smoke.py.

Needs a local Chrome or Edge. Without one the test is left out, and says so."""
import subprocess
import sys
from pathlib import Path

smoke = Path(__file__).resolve().parents[1] / 'scripts' / 'studio-smoke'
sys.path.insert(0, str(smoke))
from cdp import find_chrome  # noqa: E402

try:
    find_chrome()
except SystemExit as e:
    print('SKIPPED: ' + str(e))
    sys.exit(0)
sys.exit(subprocess.run([sys.executable, str(smoke / 'g6_studio_smoke.py')]).returncode)
