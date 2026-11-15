"""Identify every relay and print its firmware, stored config and capabilities."""

import sys

from radiolab import NAMES, Board

names = sys.argv[1:] or list(NAMES)
for n in names:
    try:
        b = Board(n).open()
    except Exception as exc:
        print(f"{n:6s} cannot open: {exc}")
        continue
    try:
        m = b.reset()
        if not m:
            print(f"{n:6s} no banner")
            continue
        banner = m[0].decode()
        ver = b.cmd("!VER?", rb"# (version: \S+|error.*)", 1.5)
        cfg = b.cmd("?", rb"# channel.*", 1.5)
        print(f"{n:6s} {banner}  {ver[1].decode() if ver else '-'}  {cfg[0].decode() if cfg else '-'}")
    finally:
        b.close()
