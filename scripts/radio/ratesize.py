"""Packet-size and send-rate limits of one link.

usage: ratesize.py <tx> <rx> <channel> [size|rate|stream|all] [count]
"""

import sys
import time

from radiolab import close_boards, count_rx, open_boards, send_burst

GROUP = 77


def size_sweep(tx, rx, count):
    for size in (10, 20, 50, 100, 150, 200, 240):
        rx.take()
        send_burst(tx, "ss", count, size, 0.035)
        time.sleep(0.5)
        r = count_rx(rx.take(), "ss", count, size)
        print(f"  size={size:3d} loss={100 * r['loss']:5.1f}% corrupt={r['corrupt']} gaps={r['gaps']} longest={r['longest_gap']}", flush=True)


def rate_sweep(tx, rx, count):
    for size in (20, 100, 240):
        for interval in (0.05, 0.03, 0.02, 0.012, 0.008, 0.004, 0.0):
            rx.take()
            dur = send_burst(tx, "rr", count, size, interval)
            time.sleep(1.0)
            r = count_rx(rx.take(), "rr", count, size)
            print(f"  size={size:3d} asked={interval * 1000:4.0f}ms achieved={count / dur:6.1f} pkt/s "
                  f"({count * (size + 3) / dur / 1000:5.1f} kB/s in) loss={100 * r['loss']:5.1f}% "
                  f"gaps={r['gaps']} longest={r['longest_gap']}", flush=True)


def stream(tx, rx, total):
    """Both boards in the data plane: push `total` bytes of numbered lines flat out."""
    if not (tx.go() and rx.go()):
        print("  could not enter data plane")
        return
    time.sleep(0.3)
    for chunk, pause in ((4096, 0.0), (240, 0.0), (240, 0.025), (60, 0.006), (60, 0.012)):
        rx.take()
        lines = [b"L%06d" % i + b"y" * 52 + b"\n" for i in range(total // 60)]
        blob = b"".join(lines)
        t0 = time.monotonic()
        for off in range(0, len(blob), chunk):
            tx.write(blob[off:off + chunk])
            if pause:
                time.sleep(pause)
        dur = time.monotonic() - t0
        time.sleep(2.5)
        got = rx.take()
        good = {line for _, line in got if len(line) == 59 and line.startswith(b"L")}
        print(f"  stream write={chunk:4d}B pause={pause * 1000:3.0f}ms offered={len(blob) / dur / 1000:6.1f} kB/s "
              f"lines sent={len(lines)} intact={len(good)} ({100 * len(good) / len(lines):5.1f}%) "
              f"other={len(got) - len(good)}", flush=True)


def main():
    tx_name, rx_name, ch = sys.argv[1], sys.argv[2], int(sys.argv[3])
    mode = sys.argv[4] if len(sys.argv) > 4 else "all"
    count = int(sys.argv[5]) if len(sys.argv) > 5 else 200
    boards = open_boards([tx_name, rx_name])
    if len(boards) < 2:
        sys.exit("missing boards")
    tx, rx = boards[tx_name], boards[rx_name]
    try:
        tx.tune(ch, GROUP)
        rx.tune(ch, GROUP)
        print(f"{tx_name}->{rx_name} ch {ch}")
        if mode in ("size", "all"):
            size_sweep(tx, rx, count)
        if mode in ("rate", "all"):
            rate_sweep(tx, rx, count)
        if mode in ("stream", "all"):
            stream(tx, rx, 12000)
    finally:
        close_boards(boards)


main()
