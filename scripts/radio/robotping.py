"""PING a robot through a relay's data plane and report loss and round-trip time.

usage: robotping.py <relay> <channel> <group> [rtt|rate|pair|all] [count]
"""

import re
import statistics
import sys
import time

from radiolab import close_boards, open_boards

PONG = re.compile(rb"^pong \d+")


def pongs(board):
    return sum(1 for _, line in board.take() if PONG.match(line))


def rtt(relay, count, timeout=1.0):
    times, lost, streak, worst = [], 0, 0, 0
    for _ in range(count):
        relay.take()
        t0 = time.monotonic()
        relay.write(b"PING\n")
        if relay.wait(PONG, timeout):
            times.append((time.monotonic() - t0) * 1000)
            streak = 0
        else:
            lost += 1
            streak += 1
            worst = max(worst, streak)
        time.sleep(0.02)
    if times:
        times.sort()
        p95 = times[int(len(times) * 0.95) - 1]
        print(f"  rtt n={count} lost={lost} ({100 * lost / count:.1f}%) worst_streak={worst} "
              f"median={statistics.median(times):.1f}ms p95={p95:.1f}ms max={times[-1]:.1f}ms")
    else:
        print(f"  rtt n={count} lost={lost} (100%)")


def rate(relay, count):
    for interval in (0.2, 0.1, 0.05, 0.03, 0.02, 0.01, 0.005):
        relay.take()
        t0 = time.monotonic()
        for i in range(count):
            relay.write(b"PING\n")
            delay = t0 + (i + 1) * interval - time.monotonic()
            if delay > 0:
                time.sleep(delay)
        time.sleep(0.6)
        got = pongs(relay)
        print(f"  rate interval={interval * 1000:.0f}ms sent={count} pongs={got} loss={100 * (1 - got / count):.1f}%")


def pair(relay, count):
    relay.take()
    for _ in range(count):
        relay.write(b"PING\nPING\n")
        time.sleep(0.15)
    time.sleep(0.5)
    got = pongs(relay)
    print(f"  pair one-write sent={2 * count} pongs={got}")
    for gap in (0.002, 0.006, 0.01, 0.02, 0.03, 0.05):
        relay.take()
        for _ in range(count):
            relay.write(b"PING\n")
            time.sleep(gap)
            relay.write(b"PING\n")
            time.sleep(0.15)
        time.sleep(0.5)
        got = pongs(relay)
        print(f"  pair gap={gap * 1000:.0f}ms sent={2 * count} pongs={got} loss={100 * (1 - got / (2 * count)):.1f}%")


def main():
    name, channel, group = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
    mode = sys.argv[4] if len(sys.argv) > 4 else "all"
    count = int(sys.argv[5]) if len(sys.argv) > 5 else 200
    boards = open_boards([name])
    if name not in boards:
        sys.exit(1)
    relay = boards[name]
    try:
        if not relay.tune(channel, group) or not relay.go():
            sys.exit(f"{name}: could not tune/enter data plane")
        time.sleep(0.3)
        print(f"{name} -> ch {channel} grp {group}")
        if mode in ("rtt", "all"):
            rtt(relay, count)
        if mode in ("rate", "all"):
            rate(relay, count)
        if mode in ("pair", "all"):
            pair(relay, max(20, count // 4))
    finally:
        close_boards(boards)


main()
