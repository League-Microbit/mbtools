"""Drive several RADIOBRIDGE relays at once through mbregistry remote streams.

Run on a garage host with mbtools installed (Torture: /opt/mbtools/bin/python).
"""

from __future__ import annotations

import re
import threading
import time

from mbtools.registry.client import RegistryClient, find_local_api_address
from mbtools.registry.remote_client import DEFAULT_REMOTE_PORT, RemoteRegistryClient

NAMES = ["pugit", "gipeg", "gopiv", "gapit", "vevav", "gitev", "vitut", "togov"]

_directory: dict[str, tuple[str, int, str]] | None = None


def directory() -> dict[str, tuple[str, int, str]]:
    """Board name -> (remote API host, port, uid), from the local registry's list."""
    global _directory
    if _directory is None:
        with RegistryClient(find_local_api_address(None)) as local:
            devices = local.list()
        found: dict[str, tuple[str, int, str]] = {}
        for d in devices:
            name = d.get("device_name")
            if not name:
                continue
            if d.get("host") is None:
                found[name] = ("localhost", DEFAULT_REMOTE_PORT, d["uid"])
            elif d.get("endpoint"):
                host, _, port = d["endpoint"].rpartition(":")
                found[name] = (host, int(port), d["uid"])
            else:
                found[name] = (d["host"], DEFAULT_REMOTE_PORT, d["uid"])
        _directory = found
    return _directory


BANNER = re.compile(rb"DEVICE:(\w+):(\w+):(\w+):(\w+)|device (\w+) (\w+) (\w+) (\w+)")
CONFIG = re.compile(rb"# channel: (\d+) group: (\d+) mode: (\S+) power: (\d+)")
RSSI = re.compile(rb"len=(\d+) rssi=(-?\d+)")


class Board:
    def __init__(self, name: str) -> None:
        self.name = name
        try:
            self.host, self.port, self.uid = directory()[name]
        except KeyError:
            raise LookupError("not in the registry") from None
        self.stream = None
        self.lines: list[tuple[float, bytes]] = []
        self.rx_bytes = 0
        self._partial = b""
        self._cond = threading.Condition()
        self._closed = False
        self.error: BaseException | None = None

    def open(self) -> "Board":
        client = RemoteRegistryClient(self.host, self.port)
        client.connect()
        client.lock(self.uid, "relay")
        self.stream = client.open_stream(self.uid)
        threading.Thread(target=self._pump, daemon=True).start()
        return self

    def _pump(self) -> None:
        while not self._closed:
            try:
                data = self.stream.read()
            except Exception as exc:
                self.error = exc
                break
            if data is None:
                break
            if not data:
                continue
            now = time.monotonic()
            with self._cond:
                self.rx_bytes += len(data)
                parts = (self._partial + data).split(b"\n")
                self._partial = parts.pop()
                for p in parts:
                    self.lines.append((now, p.rstrip(b"\r")))
                self._cond.notify_all()

    def close(self) -> None:
        self._closed = True
        try:
            self.stream.close()
        except Exception:
            pass

    def write(self, data: bytes) -> None:
        self.stream.write(data)

    def clear(self) -> None:
        with self._cond:
            self.lines = []
            self._partial = b""
            self.rx_bytes = 0

    def take(self) -> list[tuple[float, bytes]]:
        with self._cond:
            out, self.lines = self.lines, []
            return out

    def wait(self, pattern: "re.Pattern[bytes]", timeout: float, start: int = 0):
        deadline = time.monotonic() + timeout
        idx = start
        with self._cond:
            while True:
                while idx < len(self.lines):
                    m = pattern.search(self.lines[idx][1])
                    if m:
                        return m
                    idx += 1
                left = deadline - time.monotonic()
                if left <= 0:
                    return None
                self._cond.wait(left)

    def cmd(self, line: str, pattern: "re.Pattern[bytes] | bytes" = rb"^#", timeout: float = 1.5):
        if isinstance(pattern, bytes):
            pattern = re.compile(pattern)
        with self._cond:
            start = len(self.lines)
        self.write(line.encode() + b"\n")
        return self.wait(pattern, timeout, start)

    def reset(self) -> "re.Match[bytes] | None":
        """Break-reset the board and confirm who answers. Returns the banner match."""
        for _ in range(3):
            self.stream.send_break()
            time.sleep(1.6)
            self.clear()
            for _ in range(4):
                m = self.cmd("HELLO", BANNER, 1.0)
                if m:
                    return m
        return None

    def config(self):
        m = self.cmd("?", CONFIG, 1.5)
        if not m:
            return None
        return int(m[1]), int(m[2]), m[3].decode(), int(m[4])

    def tune(self, channel: int, group: int) -> bool:
        """Transient retune: nothing is written to flash."""
        pat = re.compile(rb"# channel: %d group: %d " % (channel, group))
        for _ in range(3):
            if self.cmd(f"!CGT {channel} {group}", pat, 1.5):
                return True
        return False

    def power(self, level: int) -> bool:
        return bool(self.cmd(f"!P {level}", re.compile(rb"power: %d" % level), 1.5))

    def debug(self, on: bool) -> None:
        self.cmd("!DEBUG ON" if on else "!DEBUG OFF", rb"# debug", 1.0)

    def go(self) -> bool:
        return bool(self.cmd("!GO", rb"entering data plane", 2.0))


def open_boards(names: list[str], reset: bool = True) -> dict[str, Board]:
    boards: dict[str, Board] = {}
    for n in names:
        try:
            b = Board(n).open()
        except Exception as exc:
            print(f"!! {n}: cannot open: {exc}")
            continue
        if reset:
            try:
                m = b.reset()
            except Exception as exc:
                print(f"!! {n}: stream failed: {exc}")
                m = None
            if not m:
                print(f"!! {n}: no banner after break")
                try:
                    b.close()
                except Exception:
                    pass
                continue
        boards[n] = b
    return boards


def close_boards(boards: dict[str, Board], reset: bool = True) -> None:
    for b in boards.values():
        try:
            if reset:
                b.reset()
        finally:
            b.close()


def payload(tag: str, seq: int, size: int) -> bytes:
    head = f"{tag}{seq:05d}".encode()
    return head + b"x" * max(0, size - len(head))


def send_burst(tx: Board, tag: str, count: int, size: int, interval: float) -> float:
    """Send `count` command-plane packets; returns the achieved duration."""
    t0 = time.monotonic()
    for i in range(count):
        tx.write(b"> " + payload(tag, i, size) + b"\n")
        target = t0 + (i + 1) * interval
        delay = target - time.monotonic()
        if delay > 0:
            time.sleep(delay)
    return time.monotonic() - t0


def count_rx(lines: list[tuple[float, bytes]], tag: str, count: int, size: int) -> dict:
    """Score the '< ' lines a receiver printed against what was sent."""
    pat = re.compile(rb"^< %s(\d{5})(x*)$" % tag.encode())
    seen: set[int] = set()
    dupes = corrupt = foreign = 0
    rssi: list[int] = []
    for _, line in lines:
        if line.startswith(b"# DBG"):
            m = RSSI.search(line)
            if m:
                rssi.append(int(m[2]))
            continue
        if not line.startswith(b"< "):
            continue
        m = pat.match(line)
        if not m:
            if tag.encode() in line:
                corrupt += 1
            else:
                foreign += 1
            continue
        seq = int(m[1])
        if len(line) - 2 != max(size, len(tag) + 5):
            corrupt += 1
            continue
        if seq in seen:
            dupes += 1
        seen.add(seq)
    missing = sorted(set(range(count)) - seen)
    runs: list[int] = []
    run = 0
    prev = None
    for s in missing:
        run = run + 1 if prev is not None and s == prev + 1 else 1
        if run == 1:
            runs.append(1)
        else:
            runs[-1] = run
        prev = s
    return {
        "got": len(seen),
        "sent": count,
        "loss": 1 - len(seen) / count if count else 0.0,
        "dupes": dupes,
        "corrupt": corrupt,
        "foreign": foreign,
        "longest_gap": max(runs) if runs else 0,
        "gaps": len(runs),
        "rssi": (sum(rssi) / len(rssi)) if rssi else None,
    }
