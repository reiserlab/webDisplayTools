#!/usr/bin/env python3
"""The allow list of the G6 Studio hardware pass (StudioGuard in scripts/studio-smoke/g6_studio_hw.py):
what it does not let through, without a controller and without a browser."""
import sys
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts' / 'studio-smoke'))
import g6_studio_hw as hw  # noqa: E402

passed = failed = 0


def check(ok, what):
    global passed, failed
    passed, failed = passed + bool(ok), failed + (not ok)
    print('  %s  %s' % ('ok  ' if ok else 'FAIL', what))


def refused(g, frame):
    return g.judge(bytes(frame))[0] is not None


def cmd(op, body=b''):
    return bytes([1 + len(body), op]) + bytes(body)


g = hw.StudioGuard(3)
check(not refused(g, cmd(0xA8, b'\x01\0\0')) and refused(g, cmd(0xA8, b'\0\0\0')), 'the event store is switched on and never off')
check(refused(g, cmd(0xB0)) and refused(g, cmd(0xB1, b'\x18\x01\0\x20')), 'no scan of the Qwiic jack and no transfer on it')
check(refused(g, cmd(0x86, b'\x01\0')) and refused(g, cmd(0x83, b'\0\0\x01a')), 'without --card no file is named or deleted')

g = hw.StudioGuard(3, card=True)
name = g.card_file.encode()
check(g.card_file != hw.StudioGuard(3, card=True).card_file, 'every pass has a file name of its own')
check(refused(g, cmd(0x86, b'\x01\0')), 'before the pass is armed nothing is deleted')
g.armed = True
check(refused(g, cmd(0x86, b'\x01\0')), 'nor before the step has read its file back')
check(refused(g, cmd(0x1D, b'\x01')) and refused(g, bytes([0x32, 2, 0, 1, 2])), 'no change of the mode and no streamed frame')
g.may_delete = 3
check(refused(g, cmd(0x86, b'\x02\0')) and not refused(g, cmd(0x86, b'\x03\0')) and refused(g, cmd(0x86, b'\x03\0')), 'one deletion, of its number')

made = bytes(range(200)) * 30
size_crc = len(made).to_bytes(4, 'little') + zlib.crc32(made).to_bytes(4, 'little')
begin, commit = cmd(0x87, b'\0\0' + size_crc), cmd(0x8B)
part = lambda at, data: bytes([0, 0x89]) + at.to_bytes(4, 'little') + data  # noqa: E731
named = cmd(0x83, b'\0\0' + bytes([len(name)]) + name)
check(refused(g, begin), 'nothing is written before the step says what')
g.made = made
check(refused(g, part(0, made[:4096])) and refused(g, commit) and refused(g, named), 'an upload starts with its begin')
check(refused(g, cmd(0x87, b'\x01\0' + size_crc)) and refused(g, cmd(0x87, b'\0\0' + bytes(8))), 'no other target, size or check sum')
check(not refused(g, begin) and not refused(g, part(0, made[:4096])) and not refused(g, begin), 'an upload may begin again')
check(refused(g, commit) and not refused(g, part(4096, made[4096:])) and refused(g, commit) and not refused(g, part(0, made[:4096])), 'it does not end before every byte went out')
check(refused(g, part(0, b'')) and refused(g, part(0, made[:4097])) and refused(g, part(1, made[:9])) and refused(g, part(len(made), b'x')), 'no part that is empty, too long or not of the file')
check(not refused(g, part(4096, made[4096:])) and refused(g, named) and not refused(g, commit) and not refused(g, commit), 'the name comes after the end of the upload, which may be said again')
check(refused(g, cmd(0x83, b'\0\0\x03' + name)) and refused(g, cmd(0x83, b'\0\0\x05a.pat')), 'no other name, and none cut short by its length byte')
check(not refused(g, named) and refused(g, named) and refused(g, begin), 'one file, once')
print('%d / %d checks passed' % (passed, passed + failed))
sys.exit(1 if failed else 0)
