#!/usr/bin/env python3
"""The hardware pass (scripts/studio-smoke/g6_bench_hw.py) against the simulated controller.

The pass opens g6_bench.html in a headless Chrome and talks through its own serial bridge,
as on the bench; the controller is the firmware built for the computer (sim/README.md).
Three passes at the same time cover what one pass cannot do together: outputs on Digital
IO 1 and 2 and the analog loop, outputs on 3 and 4 (with Digital IO 1 found as an output,
which that pass must free and put back), and the window tables. `--strict`: a check that
could not be made fails the pass. No serial port is opened. Needs a local Chrome or Edge; without one the test is left out, and says so."""
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

smoke = Path(__file__).resolve().parents[1] / 'scripts' / 'studio-smoke'
sys.path.insert(0, str(smoke))
from cdp import find_chrome  # noqa: E402

PASSES = {
    'analog loop, Digital IO 1 and 2': ['--ao', '2000', '--tee', '--dio', '12', '--dio-loop', '--attended'],
    'Digital IO 3 and 4, PWM': ['--d34', '--d34-free', '--attended'],
    'window tables, no trigger': ['--windows', '--no-trigger'],
}


def main():
    try:
        find_chrome()
    except SystemExit as e:
        print('SKIPPED: ' + str(e))
        return 0
    failed = 0
    with tempfile.TemporaryDirectory(prefix='g6-bench-hw-sim-') as tmp:
        runs = [(name, subprocess.Popen([sys.executable, str(smoke / 'g6_bench_hw.py'), '--device', 'sim',
                                         '--out', str(Path(tmp) / str(k)), '--strict', *options],
                                        env={**os.environ, 'G6_SIM_DIO1_OUT': '1' if '--d34-free' in options else '0'},
                                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True))
                for k, (name, options) in enumerate(PASSES.items())]
        for name, proc in runs:
            out = proc.communicate()[0]
            counts = re.search(r'(\d+) passed, (\d+) failed, (\d+) skipped', out)
            ok = proc.returncode == 0 and counts and counts.group(2) == '0'
            print(f'{"PASS" if ok else "FAIL"}  {name}: {counts.group(0) if counts else "no summary"}')
            if not ok:
                failed += 1
                print(out)
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
