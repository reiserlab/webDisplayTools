#!/usr/bin/env python3
"""Refresh sim/: the simulated controller that is built from the controller firmware.

    pixi run refresh-sim -- --firmware ../LED-Display_G6_Firmware_Arena --build FOLDER
    pixi run refresh-sim -- --firmware DIR --ref SHA --emcc /path/to/em++

FOLDER is the web build `arena-sim-web` that the checks of the firmware repository keep for
each commit of main (sim/README.md says how to get it): its files must be the ones that
its built-from.json names, for a commit of main, and its page file and world.txt must be
those of that commit. Without --build the WebAssembly file is built here from --ref
(Emscripten; the firmware's checks use the container emscripten/emsdk:7.0.5).

Then it runs the simulator's page test on the three files, copies them to sim/ and writes
sim/firmware.json: the commit and the SHA-256 of each file. The firmware repository is
only read: everything happens in a temporary clone.
"""
import argparse
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

SIM = Path(__file__).resolve().parents[2] / 'sim'
FILES = ('arena-sim-wasm.js', 'arena-sim-page.js', 'world.txt')


def run(*args, cwd=None):
    return subprocess.run([str(a) for a in args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--firmware', required=True, type=Path, help='a checkout of LED-Display_G6_Firmware_Arena')
    ap.add_argument('--ref', default='origin/main', help='firmware commit (default: origin/main as the checkout has it)')
    ap.add_argument('--emcc', default='em++', help='path of em++')
    ap.add_argument('--build', type=Path, help='the folder arena-sim-web of a firmware check on main: nothing is built here')
    a = ap.parse_args()
    firmware = a.firmware.resolve()
    if a.build:
        said = json.loads((a.build / 'built-from.json').read_text())
        for name in FILES:
            if sha256(a.build / name) != said['files'][name]:
                sys.exit(f'{a.build / name} is not the file that built-from.json names')
        if said['changed_since']:
            sys.exit('built-from.json says that the source was changed after its commit')
        a.ref = said['commit']
        if subprocess.run(['git', 'merge-base', '--is-ancestor', a.ref, 'origin/main'], cwd=firmware).returncode:
            sys.exit(f'{a.ref} is not in origin/main of {firmware}: fetch there first, or take a build of main')
    elif not shutil.which(a.emcc):
        sys.exit(f'{a.emcc} not found: install Emscripten, or give the stored web build with --build')
    commit = run('git', 'rev-parse', a.ref + '^{commit}', cwd=firmware)
    with tempfile.TemporaryDirectory() as tmp:
        clone = Path(tmp) / 'firmware'
        run('git', 'clone', '--quiet', '--shared', '--no-checkout', firmware, clone)
        run('git', 'checkout', '--quiet', commit, cwd=clone)
        built = clone / 'sim' / 'build' / 'arena-sim-wasm.js'
        if a.build:
            for name in FILES[1:]:
                if sha256(a.build / name) != sha256(clone / 'sim' / name):
                    sys.exit(f'{name} of the build is not the one of {commit}')
            built.parent.mkdir(exist_ok=True)
            shutil.copyfile(a.build / built.name, built)
            shutil.copytree(a.build, built.parent / 'arena-sim-web')  # its page test reads it
        else:
            subprocess.run([sys.executable, 'sim/build.py', 'web', '--emcc', a.emcc], cwd=clone, check=True)
        subprocess.run(['node', 'sim/test-page.js'], cwd=clone, check=True)
        for name in FILES:
            shutil.copyfile(built if name == built.name else clone / 'sim' / name, SIM / name)
    record = {
        'repository': 'https://github.com/reiserlab/LED-Display_G6_Firmware_Arena',
        'commit': commit,
        'built': 'by the checks of the firmware repository (arena-sim-web)' if a.build else 'by scripts/g6/refresh_sim.py',
        'sha256': {name: sha256(SIM / name) for name in FILES},
    }
    (SIM / 'firmware.json').write_text(json.dumps(record, indent=2) + '\n')
    print(f'sim/ is now the firmware at {commit}. Next: pixi run test -- g6')


if __name__ == '__main__':
    main()
