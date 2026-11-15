"""One board transmits on each channel in turn while every other board counts.

usage: sweep.py <tx> <out.json> [count] [size] [interval_ms] [channels e.g. 0-83 or 5,12,40]
"""

import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor

from radiolab import NAMES, close_boards, count_rx, open_boards, send_burst

GROUP = 77


def parse_channels(spec: str) -> list[int]:
    out: list[int] = []
    for part in spec.split(","):
        if "-" in part:
            a, b = part.split("-")
            out.extend(range(int(a), int(b) + 1))
        else:
            out.append(int(part))
    return out


def main():
    tx_name, out_path = sys.argv[1], sys.argv[2]
    count = int(sys.argv[3]) if len(sys.argv) > 3 else 100
    size = int(sys.argv[4]) if len(sys.argv) > 4 else 20
    interval = (int(sys.argv[5]) if len(sys.argv) > 5 else 15) / 1000
    channels = parse_channels(sys.argv[6] if len(sys.argv) > 6 else "0-83")
    names = [n for n in NAMES if n != "gapit"]
    boards = open_boards(names)
    if tx_name not in boards:
        sys.exit(f"{tx_name} not available")
    rx_names = [n for n in boards if n != tx_name]
    results = []
    pool = ThreadPoolExecutor(len(boards))
    print(f"tx={tx_name} count={count} size={size} interval={interval * 1000:.0f}ms")
    print("ch   " + " ".join(f"{n:>6s}" for n in rx_names))
    try:
        for ch in channels:
            ok = list(pool.map(lambda b: b.tune(ch, GROUP), boards.values()))
            untuned = [n for n, good in zip(boards, ok) if not good]
            for b in boards.values():
                b.take()
            tag = f"c{ch:02d}"
            send_burst(boards[tx_name], tag, count, size, interval)
            time.sleep(0.5)
            row = {"channel": ch, "tx": tx_name, "untuned": untuned, "window_s": count * interval, "rx": {}}
            for n in rx_names:
                row["rx"][n] = count_rx(boards[n].take(), tag, count, size)
            results.append(row)
            cells = " ".join(
                f"{'  --  ' if n in untuned else format(100 * row['rx'][n]['loss'], '5.0f') + '%'}"
                for n in rx_names
            )
            print(f"{ch:2d}   {cells}" + (f"   untuned={untuned}" if untuned else ""), flush=True)
            with open(out_path, "w") as f:
                json.dump(results, f)
    finally:
        close_boards(boards)


main()
