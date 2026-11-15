"""Shared loopback-peering harness for the channel map tests."""

from __future__ import annotations

import time

import pytest

from mbtools.registry.channelmap import ChannelMap
from mbtools.registry.channelstore import ChannelStore
from mbtools.registry.peering import PeerDiscovery
from mbtools.registry.store import Store


class Clock:
    def __init__(self, t: float = 1_000_000.0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


class _Info:
    def __init__(self, type_, name, *, addresses, port, properties, server):
        self.type_, self.name, self.addresses = type_, name, addresses
        self.port, self.properties, self.server = port, properties, server


class _Zc:
    def __init__(self):
        self.registered = []
        self.updated = []

    def register_service(self, info, allow_name_change=False):
        self.registered.append(info)

    def unregister_service(self, info):
        pass

    def update_service(self, info):
        self.updated.append(info)

    def close(self):
        pass


class _Browser:
    def __init__(self, zc, type_, listener=None):
        pass

    def cancel(self):
        pass


class _ZcModule:
    ServiceInfo = staticmethod(_Info)
    ServiceBrowser = staticmethod(_Browser)

    def __init__(self):
        self.instance = _Zc()

    def Zeroconf(self):
        return self.instance


def wait_until(pred, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.03)
    return pred()


def txt_of(info):
    return {k.decode(): v.decode() for k, v in info.properties.items()}


_ports = iter(range(18100, 19900, 10))


class Node:
    def __init__(self, tmp_path, host, clock, with_map=True, **cm_kwargs):
        self.host = host
        self.clock = clock
        self.store = Store(tmp_path / f"{host}.db")
        self.cs = ChannelStore(self.store, clock=clock, host=host)
        self.cm = ChannelMap(self.cs, host=host, **cm_kwargs) if with_map else None
        base = next(_ports)
        self.pub, self.snap = base, base + 1
        self.zc = _ZcModule()
        self.answers: list[tuple[str, dict]] = []
        if self.cm is not None:
            self.cm.on_answer = lambda h, e: self.answers.append((h, e))
        self.peering = PeerDiscovery(
            store=self.store, host=host, advertise_address="127.0.0.1",
            remote_port=base + 1000, pub_port=self.pub, snapshot_port=self.snap,
            zeroconf=self.zc, channel_map=self.cm,
        )

    def start(self):
        self.peering.start()
        return self

    def stop(self):
        self.peering.stop()

    def close(self):
        self.stop()
        self.store.close()

    def link_to(self, other, advertises_map=True):
        self.store.record_peer_seen(other.host, f"127.0.0.1:{other.pub + 1000}")
        self.peering.note_peer_txt(other.host, {"map": "1"} if advertises_map else {})
        self.peering.connect_peer(other.host, "127.0.0.1", other.pub, other.snap)
        assert wait_until(lambda: self.store.get_peer(other.host).reachable)
        time.sleep(0.4)

    def restart(self):
        self.peering = PeerDiscovery(
            store=self.store, host=self.host, advertise_address="127.0.0.1",
            remote_port=self.pub + 1000, pub_port=self.pub,
            snapshot_port=self.snap, zeroconf=_ZcModule(), channel_map=self.cm,
        )
        return self.start()


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def nodes(tmp_path, clock):
    made: list[Node] = []

    def make(host, with_map=True, **cm_kwargs):
        node = Node(tmp_path, host, clock, with_map, **cm_kwargs)
        made.append(node)
        return node

    yield make
    for n in made:
        n.close()


def report(i, **kw):
    r = dict(
        report_id=f"r{i}", network_mac="aa:bb", network_label=None, channel=60,
        loss_pct=2.0, polls_sent=30, polls_lost=1, window_s=60.0, robot=None,
        relay=None, reporter_host="x", measured_at=1_000_000.0 - i,
    )
    r.update(kw)
    return r


def row(name, channel, kind="reserved", ts=1_000_000.0, host="a", **kw):
    r = dict(
        name=name, channel=channel, kind=kind, owner_host=host, set_at=ts,
        last_seen=ts, seen_channel=None, version_ts=ts, version_host=host,
    )
    r.update(kw)
    return r


def claim(cid, name, channel, at, displaces=None):
    return dict(type="map_claim", claim_id=cid, name=name, channel=channel,
                claimed_at=at, displaces=displaces)


def mesh(nodes, *names):
    made = [nodes(n).start() for n in names]
    for a in made:
        for b in made:
            if a is not b:
                a.link_to(b)
    return made
