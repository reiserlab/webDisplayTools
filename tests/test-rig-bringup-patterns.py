#!/usr/bin/env python3
"""test-rig-bringup-patterns.py: the test patterns of the G6 arena bring-up, with no hardware.

Run by `pixi run test` at the repository root (scripts/run-tests.py finds tests/test-*.py).
Standalone, no pytest. Needs Node.js for the generator. NO SERIAL PORT IS OPENED.

What it pins:
  1. The files in rig/bringup/patterns/10-10/card/ are what the generator makes today
     (rig/bringup/patterns/make_patterns.js --check), and --check sees a changed, a missing
     and a stray file.
  2. The manifest (set.json) and INDEX.txt name exactly those files, with their sizes and
     checksums. INDEX.txt has the line format that the controller firmware's card tool reads.
  3. Every file passes rig/bringup/patfile.py: header, frame checksums, parity, and a
     brightness range (not a duty) in every block. patfile.py is written from the format,
     not from the JavaScript encoder, so the two check each other.
  4. What each pattern shows, LED by LED: one bank only, all banks, the bank cycle, the
     16 levels, the moving ramp, the panel map.
  5. patfile.py refuses a damaged file and names a file that stores a duty.
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BRINGUP = ROOT / "rig" / "bringup"
PATTERNS = BRINGUP / "patterns"
HOME = PATTERNS / "10-10"          # the set: card/ (what goes onto the SD card) and set.json
SET = HOME / "card"
MAKE = PATTERNS / "make_patterns.js"
sys.path.insert(0, str(BRINGUP))

import patfile  # noqa: E402

results: list[tuple[str, bool, str]] = []

ROWS, COLS, PANEL, RANGE = 4, 10, 20, 3
# The line format of INDEX.txt as bench-10-10-v2/sd_restore.py (arena firmware) reads it,
# and the file names the controller takes.
INDEX_LINE = re.compile(r"\s*(\d+)\s+(\S+)\s+status (\d+)\s+(\d+) B sha1 ([0-9a-f]{12})(\s.*)?$")
INDEX_END = re.compile(r"# end: (\d+) files$")
CARD_NAME = re.compile(r"[A-Za-z0-9._-]{1,63}$")


def check(name: str, ok: bool, info: str = "") -> None:
    results.append((name, bool(ok), info))
    print(f"  {'PASS' if ok else 'FAIL'}  {name}{'' if ok else ' -- ' + str(info)}")


def make(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["node", str(MAKE), *args], cwd=ROOT, capture_output=True, text=True,
                          timeout=120)


def refix(data: bytearray) -> bytes:
    """Set the parity bit of every block and the checksum of every frame and of the header:
    a file changed on purpose is then wrong only where the test changed it."""
    data[17] = patfile.crc8_autosar(bytes(data[:17]))
    frames = data[6] | (data[7] << 8)
    panels = data[8] * data[9]
    flen = 4 + panels * 203 + 2
    for f in range(frames):
        o = 18 + f * flen
        for p in range(panels):
            b = o + 4 + p * 203
            block = data[b:b + 203]
            ones = bin(block[0] & 0x7F).count("1") + sum(bin(x).count("1") for x in block[1:])
            data[b] = (block[0] & 0x7F) | ((ones & 1) << 7)
        crc = patfile.crc16_ccitt_false(bytes(data[o:o + flen - 2]))
        data[o + flen - 2], data[o + flen - 1] = crc & 0xFF, crc >> 8
    return bytes(data)


def refused_quick(data: bytes) -> str:
    try:
        patfile.read(data, pixels=False)
    except patfile.PatError as e:
        return str(e)
    return ""


def refused(data: bytes) -> str:
    try:
        patfile.read(data)
    except patfile.PatError as e:
        return str(e)
    return ""


def main() -> int:
    # ---- 1. the files are what the generator makes -------------------------------------
    print("generator")
    r = make("--check")
    check("the set in the repository is what the generator makes", r.returncode == 0,
          r.stdout + r.stderr)
    check("the generator prints one line when the set is the same", len(r.stdout.splitlines()) == 1,
          r.stdout)
    with tempfile.TemporaryDirectory() as tmp:
        fresh_home = Path(tmp) / "deep" / "10-10"
        fresh = fresh_home / "card"
        r = make("--out", str(fresh_home))
        check("the generator writes a set into a new folder, parents included", r.returncode == 0, r.stdout + r.stderr)
        lf = lambda q: q.read_bytes().replace(b"\r\n", b"\n") if q.suffix in (".txt", ".json") else q.read_bytes()  # noqa: E731
        same = sorted(p.name for p in fresh.iterdir()) == sorted(p.name for p in SET.iterdir()) and all(
            lf(fresh / p.name) == lf(p) for p in SET.iterdir())
        check("a fresh set is byte for byte the set in the repository (lists: line for line)", same)
        check("the fresh manifest is the manifest in the repository", lf(fresh_home / "set.json") == lf(HOME / "set.json"))
        check("a set folder holds card/ and set.json, nothing else",
              sorted(p.name for p in fresh_home.iterdir()) == ["card", "set.json"]
              and sorted(p.name for p in HOME.iterdir()) == ["card", "set.json"])
        before = sorted((str(q), q.stat().st_mtime_ns) for q in fresh_home.rglob("*"))
        r = make("--out", str(fresh_home))
        check("the generator does not write into a folder that exists",
              r.returncode == 2 and before == sorted((str(q), q.stat().st_mtime_ns) for q in fresh_home.rglob("*")),
              f"{r.returncode} {r.stdout}{r.stderr}")
        (Path(tmp) / "empty").mkdir()
        r = make("--out", str(Path(tmp) / "empty"))
        check("... not into an empty one either", r.returncode == 2 and not list((Path(tmp) / "empty").iterdir()),
              f"{r.returncode} {r.stdout}{r.stderr}")
        check("--check passes on the fresh set", make("--check", "--out", str(fresh_home)).returncode == 0)
        victim = fresh / "bringup_05_all_banks.pat"
        whole = victim.read_bytes()
        victim.write_bytes(whole[:-1] + bytes([whole[-1] ^ 1]))
        r = make("--check", "--out", str(fresh_home))
        check("--check sees a changed file", r.returncode == 1 and "bringup_05_all_banks.pat: differs" in r.stdout,
              r.stdout)
        victim.unlink()
        r = make("--check", "--out", str(fresh_home))
        check("--check sees a missing file", r.returncode == 1 and "bringup_05_all_banks.pat: missing" in r.stdout,
              r.stdout)
        victim.write_bytes(whole)
        (fresh / "other.pat").write_bytes(b"x")
        r = make("--check", "--out", str(fresh_home))
        check("--check sees a file that is not part of the set",
              r.returncode == 1 and "other.pat: not part of the set" in r.stdout, r.stdout)
        (fresh / "other.pat").unlink()
        (fresh / "INDEX.txt").write_bytes((fresh / "INDEX.txt").read_bytes().replace(b"\n", b"\r\n"))
        (fresh_home / "set.json").write_bytes((fresh_home / "set.json").read_bytes().replace(b"\n", b"\r\n"))
        check("--check takes lists with the line ends of a Windows checkout",
              make("--check", "--out", str(fresh_home)).returncode == 0)
        (fresh / "INDEX.txt").write_text((fresh / "INDEX.txt").read_text().replace("bank0", "bankX"))
        r = make("--check", "--out", str(fresh_home))
        check("--check sees a changed list", r.returncode == 1 and "INDEX.txt: differs" in r.stdout, r.stdout)
        # An option without its value must not turn into another run.
        for args in (["--out"], ["--out", ""], ["--out", "--check"], ["--check", "--out"], ["--board"],
                     ["--board", "--check"], ["--range", "0"], ["extra"]):
            before = sorted(str(q) for q in Path(tmp).rglob("*"))
            r = make(*args)
            check(f"arguments {args} are refused and nothing is written",
                  r.returncode == 2 and before == sorted(str(q) for q in Path(tmp).rglob("*"))
                  and not (ROOT / "--check").exists(), f"{r.returncode} {r.stdout}{r.stderr}")
        for board in ("12-18", "constructor", "__proto__"):
            r = make("--out", str(Path(tmp) / "b"), "--board", board)
            check(f"board {board}: no set, refused", r.returncode == 2 and not (Path(tmp) / "b").exists(), r.stderr)
        (fresh_home / "set.json").write_text((fresh_home / "set.json").read_text().replace("bank 0", "bank X"))
        r = make("--check", "--out", str(fresh_home))
        check("--check sees a changed manifest", r.returncode == 1 and "set.json: differs" in r.stdout, r.stdout)
        (fresh_home / "notes.txt").write_text("x")
        r = make("--check", "--out", str(fresh_home))
        check("--check sees a file beside card/ and set.json", r.returncode == 1 and "notes.txt: not part of the set" in r.stdout,
              r.stdout)
        check("no part of a set is left behind", not [q for q in Path(tmp).rglob("*") if ".part-" in q.name],
              str(list(Path(tmp).iterdir())))

    # ---- 2. manifest and index -----------------------------------------------------------
    print("manifest and index")
    man = json.loads((HOME / "set.json").read_text())
    names = [f["name"] for f in man["files"]]
    on_disk = sorted(p.name for p in SET.iterdir())
    check("the manifest names the files of the folder", sorted(names + ["INDEX.txt"]) == on_disk,
          f"{names} / {on_disk}")
    check("the manifest gives board, size, levels and range",
          (man["board"], man["rows"], man["cols"], man["levels"], man["range"], man["arena_id"], man["arena"])
          == ("10-10", ROWS, COLS, 16, RANGE, 6, "G6_4x10"), str({k: v for k, v in man.items() if k != "files"}))
    check("sizes and checksums of the manifest are those of the files",
          all((SET / f["name"]).stat().st_size == f["size"]
              and hashlib.sha1((SET / f["name"]).read_bytes()).hexdigest() == f["sha1"] for f in man["files"]))
    check("every file says what it shows", all(len(f["shows"]) > 20 for f in man["files"]))
    check("every name is a file name the controller takes", all(CARD_NAME.match(n) for n in names), str(names))
    check("the names are in the order a sorted list gives (the number of a file on a card that holds only "
          "the set)", names == sorted(names), str(names))
    lines = (SET / "INDEX.txt").read_text().splitlines()
    end = INDEX_END.match(lines[-1])
    rows = [INDEX_LINE.match(ln) for ln in lines[:-1]]
    check("INDEX.txt has one file line per file and the count as its last line",
          end is not None and all(rows) and int(end.group(1)) == len(rows) == len(names), "\n".join(lines))
    if all(rows):
        check("INDEX.txt numbers the files 1, 2, 3 ... with status 0",
              [int(m.group(1)) for m in rows] == list(range(1, len(rows) + 1))
              and all(m.group(3) == "0" for m in rows))
        check("INDEX.txt names the files of the manifest with their sizes and checksums",
              [(m.group(2), int(m.group(4)), m.group(5)) for m in rows]
              == [(f["name"], f["size"], f["sha1"][:12]) for f in man["files"]])
    # The whole set is small: a card write of it takes seconds, not minutes.
    check("the set is under 1 MB", sum(f["size"] for f in man["files"]) < 1_000_000)

    # ---- 3. every file is a sound range file ----------------------------------------------
    print("the files")
    read = {}
    for f in man["files"]:
        try:
            read[f["name"]] = patfile.read((SET / f["name"]).read_bytes())
        except patfile.PatError as e:
            check(f"{f['name']} is a sound pattern file", False, str(e))
            continue
        rec = read[f["name"]]
        check(f"{f['name']}: {ROWS} x {COLS} panels, 16 levels, arena id 6, {f['frames']} frame(s)",
              (rec["rows"], rec["cols"], rec["levels"], rec["arena_id"], rec["observer_id"], rec["frames"])
              == (ROWS, COLS, 16, 6, 0, f["frames"]), str({k: v for k, v in rec.items() if k != "pixels"}))
        check(f"{f['name']}: every block ends in range {RANGE}, so it is not an old duty file",
              rec["last_bytes"] == [RANGE] and not rec["duty"], str(rec["last_bytes"]))
        check(f"{f['name']}: the panel mask names all {ROWS * COLS} panels", rec["mask_panels"] == ROWS * COLS,
              str(rec["mask_panels"]))
    if len(read) != len(man["files"]):
        return finish()

    # ---- 4. what each pattern shows -------------------------------------------------------
    print("what the patterns show")
    H, W = ROWS * PANEL, COLS * PANEL
    every = [(r, c) for r in range(H) for c in range(W)]
    bank = patfile.bank
    # The bank rule, from the specification: bottom row even column = bank 2, odd = bank 3;
    # the row above = banks 0 and 1. And it is the rule of the pattern tools.
    check("bank rule: the bottom row holds banks 2 and 3, the row above banks 0 and 1",
          [bank(0, 0), bank(0, 1), bank(1, 0), bank(1, 1)] == [2, 3, 0, 1])
    js = subprocess.run(
        ["node", "-e",
         "const P=require('./js/panel-color.js');const o=[];"
         "for(let r=0;r<40;r++)for(let c=0;c<40;c++)o.push(P.bankAt(r,c));console.log(JSON.stringify(o))"],
        cwd=ROOT, capture_output=True, text=True, timeout=60)
    check("bank rule: the same as PanelColor.bankAt of the pattern tools",
          js.returncode == 0 and json.loads(js.stdout) == [bank(r, c) for r in range(40) for c in range(40)],
          js.stderr)
    check("every panel has 100 LEDs on each bank",
          all(sum(1 for r in range(pr * PANEL, (pr + 1) * PANEL) for c in range(pc * PANEL, (pc + 1) * PANEL)
                  if bank(r, c) == b) == 100 for pr in range(ROWS) for pc in range(COLS) for b in range(4)))
    for b in range(4):
        px = read[f"bringup_0{b + 1}_bank{b}.pat"]["pixels"][0]
        check(f"bank {b} pattern: bank {b} at level 15 on every panel, every other LED off",
              all(px[r][c] == (15 if bank(r, c) == b else 0) for r, c in every))
    px = read["bringup_05_all_banks.pat"]["pixels"][0]
    check("all banks: every LED at level 15", all(px[r][c] == 15 for r, c in every))
    cyc = read["bringup_06_bank_cycle_4f.pat"]["pixels"]
    check("bank cycle: frame n lights bank n only",
          len(cyc) == 4 and all(cyc[f][r][c] == (15 if bank(r, c) == f else 0) for f in range(4) for r, c in every))
    check("bank cycle: its frames are the four single-bank patterns",
          all(cyc[b] == read[f"bringup_0{b + 1}_bank{b}.pat"]["pixels"][0] for b in range(4)))
    lev = read["bringup_07_levels_16f.pat"]["pixels"]
    check("levels: frame n has every LED at level n",
          len(lev) == 16 and all(lev[f][r][c] == f for f in range(16) for r, c in every))
    ramp = read["bringup_08_ramp_move_20f.pat"]["pixels"]
    check("ramp: every row of a frame is the same", all(fr[r] == fr[0] for fr in ramp for r in range(H)))
    check("ramp: every frame holds each of the 16 levels",
          all(set(fr[0]) == set(range(16)) for fr in ramp))
    first = ramp[0][0]
    period = [min(c // 2, 15) if c < 32 else 0 for c in range(40)]
    check("ramp: 40 LEDs per period: two LEDs per level 0 to 15, then 8 dark", first == period * (W // 40),
          str(first[:44]))
    check("ramp: every level step covers a whole 2 x 2 cell (all four banks at every level)",
          all(first[c] == first[c + 1] for c in range(0, W, 2)))
    check("ramp: each frame is the frame before it, 2 LEDs toward higher columns",
          all(ramp[f][0] == ramp[f - 1][0][-2:] + ramp[f - 1][0][:-2] for f in range(1, 20)))
    check("ramp: the last frame runs into the first (no jump when the pattern repeats)",
          ramp[0][0] == ramp[19][0][-2:] + ramp[19][0][:-2])
    check("ramp: the bright edge leads (the level drops to 0 right after 15, toward higher columns)",
          all(first[(c + 1) % W] == 0 for c in range(W) if first[c] == 15 and first[(c + 1) % W] != 15))
    pm = read["bringup_09_panel_map.pat"]["pixels"][0]
    cells = [tuple(tuple(pm[pr * PANEL + r][pc * PANEL + c] for c in range(PANEL)) for r in range(PANEL))
             for pr in range(ROWS) for pc in range(COLS)]
    check("panel map: only off and level 15", {v for cell in cells for row in cell for v in row} == {0, 15})
    check("panel map: 40 panels, no two alike", len(set(cells)) == ROWS * COLS)
    check("panel map: a square of 4 x 4 LEDs in the bottom left corner of every panel, apart from the number",
          all(all(cell[r][c] == 15 for r in range(4) for c in range(4))
              and all(cell[r][c] == 0 for r in range(6) for c in range(PANEL) if r >= 4 or c >= 4)
              for cell in cells))
    check("panel map: every lit LED is part of a whole 2 x 2 cell (all four banks light)",
          all(len({cell[r][c], cell[r][c + 1], cell[r + 1][c], cell[r + 1][c + 1]}) == 1
              for cell in cells for r in range(0, PANEL, 2) for c in range(0, PANEL, 2)))
    check("panel map: the number keeps clear of the panel's edge",
          all(cell[r][c] == 0 for cell in cells for r in range(4, PANEL) for c in (0, 1, 18, 19))
          and all(cell[r][c] == 0 for cell in cells for r in (16, 17, 18, 19) for c in range(PANEL)))
    # The digits, read back with a table written here (not the generator's): 3 x 5 cells,
    # top row first.
    font = {"111101101101111": 0, "010110010010111": 1, "111001111100111": 2, "111001111001111": 3,
            "101101111001001": 4, "111100111001111": 5, "111100111101111": 6, "111001010010010": 7,
            "111101111101111": 8, "111101111001111": 9}

    # The box of a number starts at column 6 (one digit) or 2 (two digits).
    def number_at(cell, position: int) -> bool:
        n = len(str(position))
        left = {1: 6, 2: 2}[n]
        got = []
        for i in range(n):
            bits = "".join("1" if cell[6 + (4 - gr) * 2][left + i * 8 + gc * 2] else "0"
                           for gr in range(5) for gc in range(3))
            got.append(font.get(bits))
        return None not in got and int("".join(str(d) for d in got)) == position

    check("panel map: panel n shows the number n (1 = first panel of row 1, 11 = first of row 2)",
          all(number_at(cells[i], i + 1) for i in range(ROWS * COLS)),
          str([i + 1 for i in range(ROWS * COLS) if not number_at(cells[i], i + 1)]))
    check("panel map: the reader used here does not take one number for another",
          not any(number_at(cells[i], j + 1) for i in range(ROWS * COLS) for j in range(ROWS * COLS) if i != j))

    # ---- 5. patfile refuses what is damaged ------------------------------------------------
    print("patfile")
    check("checksums: the published check values of CRC-8/AUTOSAR and CRC-16/CCITT-FALSE",
          patfile.crc8_autosar(b"123456789") == 0xDF and patfile.crc16_ccitt_false(b"123456789") == 0x29B1)
    check("parity: of bits 0 to 6 of the first byte and all bytes after it",
          [patfile.parity(bytes(b)) for b in ([0x01, 0x30], [0x81, 0x30], [0x01, 0x31], [0x03, 0x30, 0xFF, 0x01])]
          == [1, 1, 0, 1])
    good = (SET / "bringup_06_bank_cycle_4f.pat").read_bytes()
    quick = patfile.read(good, pixels=False)
    check("a file can be checked without its picture",
          quick["pixels"] is None and {k: v for k, v in quick.items() if k != "pixels"}
          == {k: v for k, v in read["bringup_06_bank_cycle_4f.pat"].items() if k != "pixels"})
    check("a sound file is still sound after the test's own repair", refix(bytearray(good)) == good)
    check("an empty file is refused", "G6PT" in refused(b""))
    check("a file of another kind is refused", "G6PT" in refused(b"G4" + good[2:]))
    d = bytearray(good)
    d[4] = (3 << 4) | (d[4] & 0x0F)
    check("another version is refused", "version 3" in refused(refix(d)), refused(refix(d)))
    d = bytearray(good)
    d[8] = 3
    check("a header changed without its checksum is refused", "header checksum" in refused(bytes(d)))
    d[11:17] = bytes([0xFF, 0xFF, 0xFF, 0x3F, 0, 0])          # a mask of 30 panels, to go with 3 rows
    check("a header that names other rows than the file holds is refused", "bytes" in refused(refix(d)),
          refused(refix(d)))
    check("a file cut short is refused", "bytes" in refused(good[:-1]))
    check("a file with bytes after its end is refused", "bytes" in refused(good + b"\0"))
    d = bytearray(good)
    d[6], d[7] = 0, 0
    check("a file of 0 frames is refused", "0 frames" in refused(refix(d)[:18]), refused(refix(d)[:18]))
    d = bytearray(good)
    d[18 + 4 + 50] ^= 0x10
    check("a frame changed without its checksum is refused", "frame 0: the checksum" in refused(bytes(d)))
    flen = 4 + 40 * 203 + 2
    d = bytearray(good)
    d[18 + 2 * flen + 4 + 7 * 203 + 60] ^= 0x01
    crc = patfile.crc16_ccitt_false(bytes(d[18 + 2 * flen:18 + 3 * flen - 2]))
    d[18 + 3 * flen - 2], d[18 + 3 * flen - 1] = crc & 0xFF, crc >> 8
    check("a block with a wrong parity bit is refused, and named",
          refused(bytes(d)) == "frame 2, panel 8: the parity bit is wrong", refused(bytes(d)))
    d = bytearray(good)
    d[18 + flen] = ord("X")
    check("a frame that does not start with FR is refused", "frame 1 does not start with FR" in refused(refix(d)))
    d = bytearray(good)
    d[18 + flen + 2] = 3
    check("a frame with another number is refused", "frame 1 carries the number 3" in refused(refix(d)))
    d = bytearray(good)
    d[18 + 4 + 1] = 0x10
    check("a block with the command of another block size is refused", "command 0x10" in refused(refix(d)))
    d = bytearray(good)
    d[18 + 4] = 0x02
    msg = refused(refix(d))
    check("a block of another protocol version is refused, with good parity and checksums too",
          msg.startswith("frame 0, panel 1: protocol version 2"), msg)
    check("... and when the file is checked without its picture", "protocol version 2" in refused_quick(refix(d)))
    d = bytearray(good)
    d[11:17] = b"\xff" * 6
    check("a panel mask with more panels than the grid is refused", "panel mask" in refused(refix(d)))
    d = bytearray(good)
    for f in range(4):
        for p in range(40):
            d[18 + f * flen + 4 + p * 203 + 202] = 128
    old = patfile.read(refix(d))
    check("a file that stores a duty reads, and is named a duty file", old["duty"] and old["last_bytes"] == [128])
    check("an old file holds the same picture", old["pixels"] == read["bringup_06_bank_cycle_4f.pat"]["pixels"])
    d = bytearray(good)
    d[18 + 4 + 202] = 6
    mixed = patfile.read(refix(d))
    check("ranges that differ between blocks are all listed", mixed["last_bytes"] == [3, 6] and not mixed["duty"])
    d = bytearray(good)
    d[18 + 4 + 202] = 7
    check("a last byte of 7 is not a range", patfile.read(refix(d))["duty"])
    d = bytearray(good)
    d[11:17] = bytes(6)
    check("a panel mask that names fewer panels is read, and the count is given",
          patfile.read(refix(d))["mask_panels"] == 0)

    # A file of 2 levels, made by the encoder of the pattern tools: 53-byte blocks, one bit
    # per LED. The picture has no symmetry, so a wrong row or bit order shows.
    with tempfile.TemporaryDirectory() as tmp:
        two = Path(tmp) / "two.pat"
        js = subprocess.run(
            ["node", "-e",
             "const E=require('./js/pat-encoder.js');const R=2,C=10,H=R*20,W=C*20;"
             "const f=new Uint8Array(H*W);for(let r=0;r<H;r++)for(let c=0;c<W;c++)f[r*W+c]=((r*7+c*3)%5===0)?1:0;"
             "const b=E.encode({generation:'G6',gs_val:2,numFrames:1,rowCount:R,colCount:C,pixelRows:H,pixelCols:W,"
             "frames:[f],stretchValues:[2],arena_id:1,observer_id:5});"
             "require('fs').writeFileSync(process.argv[1],Buffer.from(b))", str(two)],
            cwd=ROOT, capture_output=True, text=True, timeout=60)
        check("the encoder of the pattern tools writes a 2-level file", js.returncode == 0 and two.exists(), js.stderr)
        if two.exists():
            try:
                rec = patfile.read(two.read_bytes())
                check("a 2-level file reads: 2 x 10 panels, 2 levels, range 2, arena 1, observer 5",
                      (rec["rows"], rec["cols"], rec["levels"], rec["last_bytes"], rec["arena_id"], rec["observer_id"],
                       rec["mask_panels"]) == (2, 10, 2, [2], 1, 5, 20), str({k: v for k, v in rec.items() if k != "pixels"}))
                check("a 2-level file holds the picture that was encoded, LED by LED",
                      all(rec["pixels"][0][r][c] == (1 if (r * 7 + c * 3) % 5 == 0 else 0)
                          for r in range(40) for c in range(200)))
            except patfile.PatError as e:
                check("a 2-level file reads", False, str(e))

    # ---- 6. no port, no write outside the folder --------------------------------------------
    print("what the code may do")
    src = (BRINGUP / "patfile.py").read_text() + MAKE.read_text()
    check("patfile.py and the generator open no serial port",
          not re.search(r"\bserial\b|usbmodem|/dev/", src, re.I))
    return finish()


def finish() -> int:
    bad = [r for r in results if not r[1]]
    print(f"\n{len(results) - len(bad)} of {len(results)} checks passed")
    for name, _, info in bad:
        print(f"  FAILED: {name} -- {info}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
