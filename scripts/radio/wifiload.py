"""Loss on a Wi-Fi channel and a clear channel; run once idle and once under Wi-Fi load.

usage: wifiload.py <label>
"""

import sys
import time

from radiolab import close_boards, count_rx, open_boards, send_burst

label = sys.argv[1]
boards = open_boards(["vevav", "gopiv", "gipeg"])
try:
    for ch in (12, 75):
        for n, b in boards.items():
            if not b.tune(ch, 77):
                print(f"  {n}: tune to {ch} failed", flush=True)
        time.sleep(0.3)
        for b in boards.values():
            b.take()
        send_burst(boards["vevav"], "ww", 600, 20, 0.02)
        time.sleep(0.5)
        for rx in ("gopiv", "gipeg"):
            r = count_rx(boards[rx].take(), "ww", 600, 20)
            print(f"{label:8s} ch {ch} vevav->{rx}: loss={100 * r['loss']:.1f}% longest_gap={r['longest_gap']}", flush=True)
finally:
    close_boards(boards)
