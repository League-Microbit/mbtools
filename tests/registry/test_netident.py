"""Default gateway MAC detection on canned command output."""

from __future__ import annotations

from mbtools.registry import netident

LINUX = {
    ("ip", "route", "show", "default"): "default via 127.0.0.9 dev eth0 proto dhcp\n",
    ("ip", "neigh", "show", "127.0.0.9"): "127.0.0.9 dev eth0 lladdr AA:BB:CC:00:11:22 REACHABLE\n",
}
MAC = {
    ("route", "-n", "get", "default"): "   route to: default\n    gateway: 127.0.0.9\n  interface: en0\n",
    ("arp", "-n", "127.0.0.9"): "? (127.0.0.9) at a:b:c:0:1:2 on en0 ifscope [ethernet]\n",
}


def runner(table):
    return lambda cmd: table.get(tuple(cmd), "")


def test_linux_gateway_mac_lower_case():
    assert netident.current_network(runner(LINUX), "linux") == "aa:bb:cc:00:11:22"


def test_macos_gateway_mac_zero_padded():
    assert netident.current_network(runner(MAC), "darwin") == "0a:0b:0c:00:01:02"


def test_linux_falls_back_to_arp():
    table = dict(LINUX)
    table[("ip", "neigh", "show", "127.0.0.9")] = ""
    table[("arp", "-n", "127.0.0.9")] = (
        "Address HWtype HWaddress Flags Mask Iface\n"
        "127.0.0.9 ether 11:22:33:44:55:66 C eth0\n"
    )
    assert netident.current_network(runner(table), "linux") == "11:22:33:44:55:66"


def test_windows_and_missing_gateway_are_none():
    assert netident.current_network(runner(LINUX), "win32") is None
    assert netident.current_network(runner({}), "linux") is None
    assert netident.current_network(runner({}), "darwin") is None


def test_failure_never_raises():
    def boom(cmd):
        raise RuntimeError("x")
    assert netident.current_network(boom, "linux") is None
    assert netident.wifi_label(boom, "linux") is None


def test_wifi_label():
    assert netident.wifi_label(
        runner({("iwgetid", "-r"): "Home\n"}), "linux") == "Home"
    assert netident.wifi_label(
        runner({("networksetup", "-getairportnetwork", "en0"):
                "Current Wi-Fi Network: Lab\n"}), "darwin") == "Lab"
    assert netident.wifi_label(runner({}), "win32") is None
