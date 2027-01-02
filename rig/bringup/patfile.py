"""patfile.py: read a G6 pattern file (G6PT version 2) and check every byte of it.

No hardware, no port: bytes in, a record out. The bring-up uses it to check its own test
patterns (rig/bringup/patterns/) and, later, the files it finds on an SD card.

It checks what the controller checks when it opens a file and reads a frame (the header
and its checksum, the size, "FR" and the checksum of each frame) and what a panel checks
in a block (the protocol version, the parity bit, the command). It also checks the frame
number, which neither does: a file that fails only there would still play.

The layout (Modular-LED-Display g6_04-pattern-file-format.md; the controller's own checks
are in its SdManager, the panel's in its messenger):

    header, 18 bytes   "G6PT", version 2 and arena id, observer id, frame count u16,
                       rows, columns, levels (1 = 2 levels, 2 = 16 levels), panel mask
                       (6 bytes), CRC-8 (AUTOSAR) of bytes 0 to 16
    frame              "FR", frame number u16, one block per panel (row 1 first),
                       CRC-16 (CCITT-FALSE) of the frame before it
    block, 16 levels   203 bytes: header (bit 7 = even parity of the rest, bits 0 to 6 the
                       protocol version, 1), command 0x30, 200 bytes of levels (4 bits per
                       LED), brightness range
    block, 2 levels    53 bytes: header, command 0x10, 50 bytes (1 bit per LED), range

The last byte of a block is a brightness range, 0 to 6 (0 = full, each step halves the
light). Files written before 2026-12-21 hold a duty there (128 in the lab's files): the
controller refuses them unless a trial names a range. A byte above 6 cannot be a range, so
such a file is known; a duty of 0 to 6 would read as a range.

The order of the LEDs in a block: the first 20 are the TOP row of the panel as it is seen
in the arena, left to right. That is what js/pat-encoder.js writes and what was seen on an
arena (2026-09-29, an orientation pattern: the bottom left LED of the picture lit the bottom
left LED of the panel). g6_04 words it the other way round ("row_from_bottom"): the
measurement decides.
"""
from __future__ import annotations

import binascii

HEADER = 18
FRAME_PREFIX = 4
FRAME_CRC = 2
BLOCK = {1: 53, 2: 203}             # bytes per panel block, by the header's levels code
LEVELS = {1: 2, 2: 16}
COMMAND = {1: 0x10, 2: 0x30}
PROTOCOL = 1                        # bits 0 to 6 of a block's first byte
PANEL = 20                          # LEDs per panel side
PANELS_MAX = 48                     # the 6-byte panel mask
RANGE_MAX = 6


class PatError(ValueError):
    """The bytes are not a pattern file the controller and the panels would take."""


def crc8_autosar(data: bytes) -> int:
    crc = 0xFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = ((crc << 1) ^ 0x2F) & 0xFF if crc & 0x80 else (crc << 1) & 0xFF
    return crc ^ 0xFF


def crc16_ccitt_false(data: bytes) -> int:
    """CRC-16, polynomial 0x1021, start value 0xFFFF."""
    return binascii.crc_hqx(bytes(data), 0xFFFF)


def parity(block: bytes) -> int:
    """Parity of header bits 0 to 6, the command byte and everything after it."""
    return (bin(block[0] & 0x7F).count("1") + bin(int.from_bytes(block[1:], "big")).count("1")) & 1


def read(data: bytes, pixels: bool = True) -> dict:
    """The content of a pattern file, or PatError with the reason in plain words.

    Returns: arena_id, observer_id, frames, rows, cols, levels (2 or 16), size,
    mask_panels (how many panels the header's mask names), last_bytes (sorted list of the
    last byte of every block), duty (a byte above 6 is among them: the file stores a duty,
    not a range), and `pixels`: one list per frame of rows (row 0 = the bottom of the
    arena) of levels, columns from the left of panel 1.

    `pixels=False` checks the file and leaves the picture out (pixels = None): a long file
    from a card needs no picture.
    """
    if len(data) < HEADER or data[:4] != b"G6PT":
        raise PatError("not a G6 pattern file (it does not start with G6PT)")
    if data[4] >> 4 != 2:
        raise PatError(f"pattern file version {data[4] >> 4}: only version 2 is read")
    if crc8_autosar(data[:HEADER - 1]) != data[HEADER - 1]:
        raise PatError("the header checksum is wrong")
    frames = data[6] | (data[7] << 8)
    rows, cols, code = data[8], data[9], data[10]
    if code not in BLOCK:
        raise PatError(f"levels code {code}: 1 (2 levels) or 2 (16 levels) expected")
    panels = rows * cols
    if frames == 0:
        raise PatError("the header names 0 frames")
    if not 1 <= panels <= PANELS_MAX:
        raise PatError(f"{rows} x {cols} panels: a file holds 1 to {PANELS_MAX}")
    mask_panels = sum(bin(b).count("1") for b in data[11:17])
    if mask_panels > panels:
        raise PatError("the panel mask names more panels than the grid has")
    block_len = BLOCK[code]
    frame_len = FRAME_PREFIX + panels * block_len + FRAME_CRC
    if len(data) != HEADER + frames * frame_len:
        raise PatError(f"the file has {len(data)} bytes; {frames} frames of {rows} x {cols} "
                       f"panels need {HEADER + frames * frame_len}")
    last_bytes: set[int] = set()
    picture = [] if pixels else None
    for f in range(frames):
        start = HEADER + f * frame_len
        body = data[start:start + frame_len - FRAME_CRC]
        stored = data[start + frame_len - 2] | (data[start + frame_len - 1] << 8)
        if body[:2] != b"FR":
            raise PatError(f"frame {f} does not start with FR")
        if (body[2] | (body[3] << 8)) != f:
            raise PatError(f"frame {f} carries the number {body[2] | (body[3] << 8)}")
        if crc16_ccitt_false(body) != stored:
            raise PatError(f"frame {f}: the checksum is wrong")
        grid = [[0] * (cols * PANEL) for _ in range(rows * PANEL)] if pixels else None
        for p in range(panels):
            block = body[FRAME_PREFIX + p * block_len:FRAME_PREFIX + (p + 1) * block_len]
            if block[0] & 0x7F != PROTOCOL:
                raise PatError(f"frame {f}, panel {p + 1}: protocol version {block[0] & 0x7F}, "
                               f"{PROTOCOL} expected (a panel shows an error on it)")
            if block[0] >> 7 != parity(block):
                raise PatError(f"frame {f}, panel {p + 1}: the parity bit is wrong")
            if block[1] != COMMAND[code]:
                raise PatError(f"frame {f}, panel {p + 1}: command 0x{block[1]:02X}, "
                               f"0x{COMMAND[code]:02X} expected")
            last_bytes.add(block[-1])
            if grid is None:
                continue
            prow, pcol = divmod(p, cols)
            for n in range(PANEL * PANEL):
                # LED n of a block: row by row from the top of the panel, left to right.
                if code == 2:
                    byte = block[2 + n // 2]
                    level = byte >> 4 if n % 2 == 0 else byte & 0x0F
                else:
                    level = (block[2 + n // 8] >> (7 - n % 8)) & 1
                row = prow * PANEL + (PANEL - 1 - n // PANEL)
                grid[row][pcol * PANEL + n % PANEL] = level
        if picture is not None:
            picture.append(grid)
    return {
        "arena_id": ((data[4] & 0x0F) << 2) | (data[5] >> 6),
        "observer_id": data[5] & 0x3F,
        "frames": frames,
        "rows": rows,
        "cols": cols,
        "levels": LEVELS[code],
        "size": len(data),
        "mask_panels": mask_panels,
        "last_bytes": sorted(last_bytes),
        "duty": any(b > RANGE_MAX for b in last_bytes),
        "pixels": picture,
    }


def bank(row: int, col: int) -> int:
    """The LED bank (0 to 3) of the LED at (row, col); row 0 = bottom, column 0 = left.

    A panel's four banks form a 2 x 2 mosaic. In the panel's own row count bank 0 is at
    even row, even column (g6_02-led-mapping.md); a pattern file counts the rows of a panel
    from the other end, so here the bottom row holds banks 2 and 3 (measured on a four-color
    panel, 2026-09-29; js/panel-color.js has the same rule as PanelColor.bankAt).
    """
    return 2 * ((row + 1) % 2) + col % 2


def stream_payload(file_bytes: bytes, frame_index: int, positions: int) -> bytes:
    """Frame `frame_index` of a G6 pattern file as the payload of a streamed frame: "FR", the
    frame number, and the blocks of the first `positions` panels (row 1 first). The file must
    hold that many panels or more. The frame's checksum is not sent."""
    data = bytes(file_bytes)
    if len(data) < HEADER or data[:4] != b"G6PT":
        raise ValueError("not a G6 pattern file")
    frames = data[6] | (data[7] << 8)
    panels = data[8] * data[9]
    block = BLOCK.get(data[10])
    if block is None:
        raise ValueError("unknown levels code in the pattern file")
    frame_len = FRAME_PREFIX + panels * block + FRAME_CRC
    if not 0 <= frame_index < frames or len(data) != HEADER + frames * frame_len:
        raise ValueError("the pattern file does not hold that frame")
    if not 1 <= positions <= panels:
        raise ValueError(f"the pattern file holds {panels} panels, {positions} are wanted")
    start = HEADER + frame_index * frame_len
    return data[start : start + FRAME_PREFIX + positions * block]
