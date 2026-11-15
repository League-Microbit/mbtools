"""Identify the current network by its default gateway MAC address."""

from __future__ import annotations

import re
import subprocess
import sys
from typing import Callable

Runner = Callable[[list[str]], str]

_MAC = re.compile(r"\b([0-9a-fA-F]{1,2}(?::[0-9a-fA-F]{1,2}){5})\b")


def _run(cmd: list[str]) -> str:
    try:
        done = subprocess.run(
            cmd, capture_output=True, text=True, timeout=3, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return done.stdout if done.returncode == 0 else ""


def normalize_mac(text: str) -> str:
    return ":".join(p.zfill(2) for p in text.lower().split(":"))


def _gateway(run: Runner, platform: str) -> str | None:
    if platform == "darwin":
        m = re.search(r"gateway:\s*(\S+)", run(["route", "-n", "get", "default"]))
    else:
        m = re.search(r"\bdefault\s+via\s+(\S+)", run(["ip", "route", "show", "default"]))
    return m.group(1) if m else None


def _neighbour_mac(run: Runner, platform: str, gateway: str) -> str | None:
    if platform == "darwin":
        out = run(["arp", "-n", gateway])
    else:
        out = run(["ip", "neigh", "show", gateway])
        if "lladdr" not in out:
            out = run(["arp", "-n", gateway])
    m = re.search(r"lladdr\s+(\S+)", out) or _MAC.search(out)
    if not m:
        return None
    mac = m.group(1)
    return normalize_mac(mac) if _MAC.fullmatch(mac) else None


def current_network(
    run: Runner | None = None, platform: str | None = None
) -> str | None:
    """Default gateway MAC (lower case), or None; never raises."""
    platform = platform or sys.platform
    if platform.startswith("win"):
        return None
    run = run or _run
    try:
        if platform != "darwin":
            platform = "linux"
        gateway = _gateway(run, platform)
        if gateway is None:
            return None
        return _neighbour_mac(run, platform, gateway)
    except Exception:
        return None


def wifi_label(
    run: Runner | None = None, platform: str | None = None
) -> str | None:
    """Wi-Fi name when cheaply available, else None; never raises."""
    platform = platform or sys.platform
    run = run or _run
    try:
        if platform == "darwin":
            out = run(["networksetup", "-getairportnetwork", "en0"])
            m = re.search(r"Current Wi-Fi Network:\s*(.+)", out)
            return m.group(1).strip() if m else None
        if platform.startswith("linux"):
            return run(["iwgetid", "-r"]).strip() or None
    except Exception:
        return None
    return None
