#!/usr/bin/env python3
"""The Digital IO 3/4 bench script's decoder and helpers, without hardware.

scripts/dio34-bench/dio34_bench.py carries its own Python copy of the dio_edge record decoding
(the JS one is tested in tests/test-arena-telemetry.js); its --selftest pins that copy.
"""
import subprocess
import sys
from pathlib import Path

script = Path(__file__).resolve().parent.parent / "scripts" / "dio34-bench" / "dio34_bench.py"
out = subprocess.run([sys.executable, str(script), "--selftest"], capture_output=True, text=True)
print(out.stdout, end="")
print(out.stderr, end="", file=sys.stderr)
if out.returncode != 0 or "FAIL" in out.stdout or out.stdout.count("PASS") < 5:
    print("FAILED: dio34_bench.py --selftest")
    sys.exit(1)
print("dio34_bench.py --selftest: ok")
