#!/usr/bin/env python3
"""rig/nodes/studio_loop.py without a Studio: when the loop ends, and what counts as clean.
Real runs in a row are in scripts/studio-smoke/g6_studio_smoke.py (part `remote`)."""
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'rig' / 'nodes'))
import studio_loop as L  # noqa: E402

failures = total = 0


def check(name, got, want):
    global failures, total
    total += 1
    failures += got != want
    print(f"  {'PASS' if got == want else 'FAIL'}  {name}" + ('' if got == want else f': got {got!r}, expected {want!r}'))


class Studio:
    def __init__(self, *answers):
        self.answers, self.seen = list(answers), []

    def run(self, protocol, **_):
        self.seen.append(protocol)
        return self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]


GOOD = {'state': 'done', 'summary': {'errors': 0}}
BAD = {'state': 'done', 'summary': {'errors': 2}, 'detail': 'completed with 2 step errors'}

s = Studio(GOOD)
lines = L.loop(s, ['a', 'b'], runs=3, pause_s=0)
check('so many runs, the protocols in turn', [s.seen, [x['clean'] for x in lines]], [['a', 'b', 'a'], [True] * 3])
s = Studio(GOOD, BAD, GOOD)
check('a run with step errors is not clean, and ends the loop', [x['clean'] for x in L.loop(s, ['a'], runs=5, pause_s=0)], [True, False])
s = Studio(GOOD, BAD, GOOD)
check('… not with keep_going', [x['clean'] for x in L.loop(s, ['a'], runs=3, pause_s=0, keep_going=True)], [True, False, True])
s = Studio(GOOD)
t0 = time.monotonic()
L.loop(s, ['a'], hours=0.3 / 3600, pause_s=60)
check('the pause does not go beyond the time, and no run starts after it', [len(s.seen), time.monotonic() - t0 < 5], [1, True])

print(f'\n=== Summary ===\n{total - failures} / {total} checks passed')
sys.exit(1 if failures else 0)
