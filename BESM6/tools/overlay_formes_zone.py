#!/usr/bin/env python3
"""Overlay verified ФОРМЕС (2053/0616) into a SIMH sbor2053 disk copy.

The stock demo sbor2053.bin may carry a different edition of zone 0616.
This writes the besmtool/reference payload (SHA-256 from formes.md) into
sbor2053_formes.bin with instruction/number parity tags from formes.sym.
"""
from __future__ import annotations

import argparse
import hashlib
import struct
import subprocess
import sys
from pathlib import Path

EXPECTED_SHA = "7f6db0b84da980f31cb24beb8495b38a4c29b6cdebcd0175b0ab83aefd89fff3"
ZONE_WORDS = 1032
ZONE_BYTES = ZONE_WORDS * 8
PARITY_INSN = 1
PARITY_NUMBER = 2


def load_code_ranges(sym: Path):
    ranges = []
    for line in sym.read_text().splitlines():
        parts = line.split()
        if len(parts) < 2 or parts[1] != "C":
            continue
        a, b = parts[0].split("-")
        ranges.append((int(a, 8), int(b, 8)))
    return ranges


def is_code(ranges, addr: int) -> bool:
    return any(lo <= addr <= hi for lo, hi in ranges)


def fetch_reference_zone(out: Path) -> bytes:
    out.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            "besmtool",
            "dump",
            "2053",
            "--start=0616",
            "--length=1",
            f"--to-file={out}",
        ],
        check=True,
        stdout=subprocess.DEVNULL,
    )
    data = out.read_bytes()
    if len(data) != 1024 * 6:
        raise SystemExit(f"unexpected dump size {len(data)}, want {1024*6}")
    sha = hashlib.sha256(data).hexdigest()
    if sha != EXPECTED_SHA:
        raise SystemExit(f"reference zone SHA {sha}, expected {EXPECTED_SHA}")
    return data


def overlay(src: Path, dst: Path, ref6: bytes, ranges) -> None:
    data = bytearray(src.read_bytes())
    zoff = 0o616 * ZONE_BYTES
    if zoff + ZONE_BYTES > len(data):
        raise SystemExit(f"{src}: too small for zone 0616")
    for addr in range(1024):
        w = int.from_bytes(ref6[addr * 6 : addr * 6 + 6], "big")
        tag = PARITY_INSN if (is_code(ranges, addr) and w != 0) else PARITY_NUMBER
        raw = (w & ((1 << 48) - 1)) | (tag << 48)
        struct.pack_into("<Q", data, zoff + (8 + addr) * 8, raw)
    dst.write_bytes(data)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument(
        "--src",
        type=Path,
        default=Path("sbor2053.bin"),
        help="SIMH system disk (default sbor2053.bin)",
    )
    ap.add_argument(
        "--dst",
        type=Path,
        default=Path("sbor2053_formes.bin"),
        help="output disk copy",
    )
    ap.add_argument(
        "--sym",
        type=Path,
        default=Path("/home/leob/git/leobru/dispak-tools/format/formes.sym"),
        help="formes.sym with C address ranges",
    )
    ap.add_argument(
        "--ref",
        type=Path,
        default=Path("/tmp/formes_zone/0616.bin"),
        help="optional pre-dumped 6-byte/word zone; dumped if missing",
    )
    args = ap.parse_args()
    if not args.src.is_file():
        raise SystemExit(f"missing {args.src}")
    if not args.sym.is_file():
        raise SystemExit(f"missing {args.sym}")
    if args.ref.is_file() and hashlib.sha256(args.ref.read_bytes()).hexdigest() == EXPECTED_SHA:
        ref6 = args.ref.read_bytes()
    else:
        ref6 = fetch_reference_zone(args.ref)
    overlay(args.src, args.dst, ref6, load_code_ranges(args.sym))
    print(f"PASS: wrote {args.dst} with FORMES zone 0616")
    return 0


if __name__ == "__main__":
    sys.exit(main())
