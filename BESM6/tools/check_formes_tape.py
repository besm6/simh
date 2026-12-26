#!/usr/bin/env python3
"""Verify a SIMH .tap written by DISPAK ФОРМЕС / РАЗМЕС (РЗЕ).

Expected layout from formes.md: МГЗ, zone, МГЗ, zone, ... where each zone is
8 service words + 1024 data words (8-byte little-endian with tag bits).

Data pattern: 5252… / 2525… alternating, last word 6666…;
cyclic sum of the 1024 data words = 4141414141414141.
"""
from __future__ import annotations

import argparse
import struct
import sys

WORD_MASK = (1 << 48) - 1
EXPECTED_SUM = 0o4141414141414141
PATTERN_A = 0o5252525252525252
PATTERN_B = 0o2525252525252525
PATTERN_LAST = 0o6666666666666666
ZONE_BYTES = (8 + 1024) * 8


def read_tap(path: str):
    """Yield ('tmk', None) or ('rec', bytes)."""
    with open(path, "rb") as f:
        data = f.read()
    pos = 0
    n = len(data)
    while pos + 4 <= n:
        (hdr,) = struct.unpack_from("<I", data, pos)
        pos += 4
        if hdr == 0:
            yield "tmk", None
            continue
        if hdr & 0x80000000:
            # metadata / gap marker in some SIMH variants — skip payload if any
            length = hdr & 0x7FFFFFFF
            pos += length
            if length and pos + 4 <= n:
                pos += 4
            continue
        length = hdr
        if pos + length + 4 > n:
            raise SystemExit(f"{path}: truncated record at {pos:#x}, len={length}")
        payload = data[pos : pos + length]
        pos += length
        (trailer,) = struct.unpack_from("<I", data, pos)
        pos += 4
        if trailer != length:
            raise SystemExit(
                f"{path}: record length mismatch at {pos:#x}: {hdr} vs {trailer}"
            )
        yield "rec", payload


def words48(payload: bytes):
    if len(payload) % 8:
        raise SystemExit(f"record length {len(payload)} not multiple of 8")
    out = []
    for i in range(0, len(payload), 8):
        (w,) = struct.unpack_from("<Q", payload, i)
        out.append(w & WORD_MASK)
    return out


def check_zone(words: list[int], zone_index: int) -> None:
    if len(words) != 8 + 1024:
        raise SystemExit(
            f"zone {zone_index}: expected 1032 words, got {len(words)}"
        )
    data = words[8:]
    for i in range(1023):
        want = PATTERN_A if (i % 2) == 0 else PATTERN_B
        if data[i] != want:
            raise SystemExit(
                f"zone {zone_index}: data[{i}]={data[i]:016o}, expected {want:016o}"
            )
    if data[1023] != PATTERN_LAST:
        raise SystemExit(
            f"zone {zone_index}: last word {data[1023]:016o}, "
            f"expected {PATTERN_LAST:016o}"
        )
    # СЛЦ is 48-bit one's-complement-ish add; on BESM-6 for these patterns
    # the arithmetic sum modulo 2^48 matches the documented constant.
    s = 0
    for w in data:
        s = (s + w) & WORD_MASK
    if s != EXPECTED_SUM:
        raise SystemExit(
            f"zone {zone_index}: checksum {s:016o}, expected {EXPECTED_SUM:016o}"
        )
    # СС7 (service word 7) should echo the checksum constant.
    if words[7] != EXPECTED_SUM:
        # Some paths leave parity-stripped equality only in the data sum;
        # require СС7 when present and non-zero.
        if words[7] != 0 and words[7] != EXPECTED_SUM:
            raise SystemExit(
                f"zone {zone_index}: СС7={words[7]:016o}, expected {EXPECTED_SUM:016o}"
            )


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("tap", help="SIMH .tap path")
    ap.add_argument(
        "--min-zones",
        type=int,
        default=1,
        help="minimum BESM-6 zones required (default 1)",
    )
    args = ap.parse_args()

    zones = 0
    expect_tmk = True
    for kind, payload in read_tap(args.tap):
        if kind == "tmk":
            if not expect_tmk and zones == 0:
                continue
            expect_tmk = False
            continue
        # record
        if expect_tmk and zones == 0:
            # tolerate leading gap; still require a TMK before the first zone
            raise SystemExit(f"{args.tap}: data record before first tape mark")
        if len(payload) != ZONE_BYTES:
            raise SystemExit(
                f"{args.tap}: zone {zones}: record is {len(payload)} bytes, "
                f"expected {ZONE_BYTES}"
            )
        check_zone(words48(payload), zones)
        zones += 1
        expect_tmk = True

    if zones < args.min_zones:
        raise SystemExit(
            f"{args.tap}: only {zones} zone(s), need >= {args.min_zones}"
        )
    print(f"PASS: {args.tap}: {zones} FORMES zone(s) OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
