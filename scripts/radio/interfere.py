"""Measure a victim link while a third board transmits on a related channel/group.

usage: interfere.py <victim_tx> <victim_rx> <interferer> [channel] [count] [interferer_size]
"""

import sys
import threading
import time

from radiolab import close_boards, count_rx, open_boards, payload, send_burst

GROUP = 77


def blast(board, size, stop, sent):
    i = 0
    while not stop.is_set():
        board.write(b"> " + payload("zz", i % 100000, size) + b"\n")
        i += 1
        time.sleep(size / 11520 + 0.001)
    sent.append(i)


def main():
    vtx, vrx, intf = sys.argv[1:4]
    ch = int(sys.argv[4]) if len(sys.argv) > 4 else 75
    count = int(sys.argv[5]) if len(sys.argv) > 5 else 300
    isize = int(sys.argv[6]) if len(sys.argv) > 6 else 200
    boards = open_boards([vtx, vrx, intf])
    if len(boards) < 3:
        sys.exit("missing boards")
    cases = [("none", None, None), ("same ch, same group", 0, GROUP), ("same ch, other group", 0, 33)]
    cases += [(f"ch{d:+d}", d, 33) for d in (1, -1, 2, 3, 5, 10)]
    try:
        boards[vtx].tune(ch, GROUP)
        boards[vrx].tune(ch, GROUP)
        print(f"victim {vtx}->{vrx} ch {ch}, interferer {intf} {isize}-byte packets flat out")
        for label, delta, group in cases:
            stop, sent = threading.Event(), []
            thread = None
            if delta is not None:
                boards[intf].tune(ch + delta, group)
                thread = threading.Thread(target=blast, args=(boards[intf], isize, stop, sent))
                thread.start()
                time.sleep(0.3)
            boards[vrx].take()
            dur = send_burst(boards[vtx], "vv", count, 20, 0.015)
            time.sleep(0.5)
            stop.set()
            if thread:
                thread.join()
            r = count_rx(boards[vrx].take(), "vv", count, 20)
            rate = f"{sent[0] / (dur + 0.8):.0f} pkt/s" if sent else "-"
            print(f"  {label:22s} loss={100 * r['loss']:5.1f}% longest_gap={r['longest_gap']:3d} "
                  f"foreign={r['foreign']:4d} interferer={rate}", flush=True)
            time.sleep(0.5)
    finally:
        close_boards(boards)


main()
