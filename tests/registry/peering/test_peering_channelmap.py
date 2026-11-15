"""Channel map over peering: events, snapshot keys, TXT, peer-side claims."""

from __future__ import annotations

import json
import time

import pytest

from mbtools.registry.channelmap import ChannelMap
from mbtools.registry.channelstore import ChannelStore
from mbtools.registry.peering import PeerDiscovery, _apply_event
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
    def __init__(self, tmp_path, host, clock, with_map=True):
        self.host = host
        self.clock = clock
        self.store = Store(tmp_path / f"{host}.db")
        self.cs = ChannelStore(self.store, clock=clock, host=host)
        self.cm = ChannelMap(self.cs, host=host) if with_map else None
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

    def make(host, with_map=True):
        node = Node(tmp_path, host, clock, with_map)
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


def test_report_replicates_live_and_via_snapshot(nodes):
    a, b = mesh(nodes, "alpha", "beta")
    a.cs.store_report(report(1))
    a.cm.publish_report(a.cs.reports()[0])
    assert wait_until(lambda: [r["report_id"] for r in b.cs.reports()] == ["r1"])
    c = nodes("gamma").start()
    c.link_to(a)
    assert wait_until(lambda: [r["report_id"] for r in c.cs.reports()] == ["r1"])


def test_invalid_peer_report_is_dropped(nodes):
    a, b = mesh(nodes, "alpha", "beta")
    a.cm.publish("channel_report", report(9, polls_sent=3))
    a.cm.publish_report(report(10))
    assert wait_until(lambda: [r["report_id"] for r in b.cs.reports()] == ["r10"])


def test_row_and_seen_replicate_live(nodes):
    a, b = mesh(nodes, "alpha", "beta")
    rows = a.cs.commit_row("gopiv", 70)
    a.cm.publish_row(rows[0])
    assert wait_until(lambda: (b.cs.get_row("gopiv") or {}).get("channel") == 70)
    a.cm.publish_seen("vevov", 20, 1_000_005.0)
    assert wait_until(lambda: b.cs.get_row("vevov") is not None)
    assert b.cs.get_row("vevov")["seen_channel"] == 20


def test_stopped_registry_rejoins_with_newer_row(nodes, clock):
    a, b = mesh(nodes, "alpha", "beta")
    a.cm.publish_row(a.cs.commit_row("gopiv", 70)[0])
    assert wait_until(lambda: (b.cs.get_row("gopiv") or {}).get("channel") == 70)
    b.stop()
    clock.t += 10
    a.cm.publish_row(a.cs.commit_row("gopiv", 71)[0])
    b.restart().link_to(a)
    assert wait_until(lambda: b.cs.get_row("gopiv")["channel"] == 71)


def test_old_format_snapshot_still_applies(nodes):
    a = nodes("alpha").start()
    a.cm.apply_snapshot("old", {"devices": [], "names": []})
    old = nodes("oldpeer", with_map=False).start()
    a.link_to(old, advertises_map=False)
    old.link_to(a)
    assert a.store.get_peer("oldpeer").reachable


def test_snapshot_reply_carries_map_and_reports(nodes):
    a = nodes("alpha").start()
    a.cs.commit_row("gopiv", 70)
    for i in range(25):
        a.cs.store_report(report(i))
    reply = a.cm.snapshot_payload()
    assert [r["name"] for r in reply["map"]] == ["gopiv"]
    assert len(reply["reports"]) == 20
    json.dumps(reply)


def test_old_peer_drops_map_events_and_is_never_waited_on(nodes):
    a = nodes("alpha").start()
    old = nodes("oldpeer", with_map=False).start()
    old.link_to(a)
    a.link_to(old, advertises_map=False)
    a.cm.publish_row(a.cs.commit_row("gopiv", 70)[0])
    a.cm.publish_claim(a.cm.add_own_claim("c1", "gopiv", 70, 1.0))
    time.sleep(0.3)
    assert old.store.get_peer("alpha").reachable
    assert a.peering.map_peers() == []
    assert a.peering.reachable_map_peers() == []
    assert txt_of(old.zc.instance.registered[0]).get("map") is None


def test_map_peers_follow_txt_and_reachability(nodes):
    a, b = mesh(nodes, "alpha", "beta")
    assert a.peering.map_peers() == ["beta"]
    assert a.cm.reachable_map_peers() == ["beta"]
    a.store.mark_peer_unreachable("beta")
    assert a.peering.reachable_map_peers() == []
    a.peering.note_peer_txt("beta", {})
    assert a.peering.map_peers() == []


def test_listener_reports_peer_txt(nodes):
    a = nodes("alpha").start()
    info = _Info("t", "n", addresses=[], port=1, server="x",
                 properties={b"map": b"1", b"remote_port": b"7440"})
    a.peering._listener._record("zeta._mbregistry._tcp.local.", info)
    assert a.peering.map_peers() == ["zeta"]


def test_txt_carries_map_keys_and_refreshes_on_rev_change(nodes):
    a = nodes("alpha").start()
    first = txt_of(a.zc.instance.registered[0])
    assert (first["map"], first["map_rev"]) == ("1", "0")
    a.cs.commit_row("gopiv", 70)
    a.cs.commit_row("vevov", 71)
    a.cm.notify_changed()
    assert wait_until(lambda: a.zc.instance.updated)
    txt = txt_of(a.zc.instance.updated[-1])
    assert (txt["map_rev"], txt["ch.gopiv"], txt["ch.vevov"]) == ("2", "70", "71")
    assert a.peering.refresh_map_txt() is False


def test_txt_caps_reserved_rows_at_forty(nodes):
    a = nodes("alpha")
    for i in range(45):
        a.cs.commit_row(f"r{i:02d}", 11 + i)
    txt = a.peering._map_txt()
    assert len([k for k in txt if k.startswith("ch.")]) == 40


def test_unknown_type_without_channel_map_is_dropped(tmp_path, caplog):
    store = Store(tmp_path / "x.db")
    _apply_event(store, "h", {"type": "map_row", **row("gopiv", 70)})
    assert "unknown event type" in caplog.text
    store.close()


def test_live_row_event_is_applied_through_apply_event(nodes):
    a = nodes("alpha")
    _apply_event(a.store, "h", {"type": "map_row", **row("gopiv", 70)}, a.cm)
    assert a.cs.get_row("gopiv")["channel"] == 70
    _apply_event(a.store, "h", {"type": "map_row", "name": "x"}, a.cm)


# -- peer-side claim handling (direct) ---------------------------------


@pytest.fixture
def solo(nodes):
    node = nodes("beta")
    sent = []
    node.cm.publisher = lambda t, p: sent.append((t, p))
    node.sent = sent
    return node


def last(node):
    return node.sent[-1]


def test_claim_on_free_channel_is_acked_and_remembered(solo, clock):
    solo.cm.handle_event("alpha", claim("c1", "gopiv", 70, clock.t))
    assert last(solo) == ("map_ack", {"claim_id": "c1"})
    assert [c.claim_id for c in solo.cm.live_claims()] == ["c1"]
    clock.t += 31
    assert solo.cm.live_claims() == []


def test_claim_nack_held_by_other_robot(solo, clock):
    solo.cs.commit_row("vevov", 70)
    solo.cm.handle_event("alpha", claim("c1", "gopiv", 70, clock.t))
    assert last(solo)[0] == "map_nack"
    assert last(solo)[1]["reason"] == "held"
    assert last(solo)[1]["holder"] == "vevov"
    solo.cs.map_seen("gopiv", 12, clock.t)
    solo.cm.handle_event("alpha", claim("c2", "x", 12, clock.t))
    assert last(solo)[1]["reason"] == "held"


def test_claim_on_own_robot_channel_is_not_held(solo, clock):
    solo.cs.commit_row("gopiv", 70)
    solo.cm.handle_event("alpha", claim("c1", "gopiv", 70, clock.t))
    assert last(solo)[0] == "map_ack"


def test_tombstone_occupies_nothing(solo, clock):
    solo.cs.commit_row("vevov", 70)
    solo.cs.clear_row("vevov")
    solo.cm.handle_event("alpha", claim("c1", "gopiv", 70, clock.t))
    assert last(solo)[0] == "map_ack"


def test_claim_displacing_a_row_acks_only_when_old(solo, clock):
    solo.cs.commit_row("vevov", 70)
    solo.cm.handle_event("alpha", claim("c1", "gopiv", 70, clock.t, "vevov"))
    assert last(solo)[1]["reason"] == "recent"
    assert last(solo)[1]["holder"] == "vevov"
    clock.t += 86401
    solo.cm.handle_event("alpha", claim("c2", "gopiv", 70, clock.t, "vevov"))
    assert last(solo) == ("map_ack", {"claim_id": "c2"})


def test_displacing_does_not_cover_a_second_occupant(solo, clock):
    solo.cs.commit_row("vevov", 70)
    solo.cs.map_row(row("other", 70, ts=clock.t, host="z"))
    clock.t += 86401
    solo.cm.handle_event("alpha", claim("c1", "gopiv", 70, clock.t, "vevov"))
    assert last(solo)[1]["reason"] == "held"


def test_claim_nack_claimed_earlier_claim_wins(solo, clock):
    solo.cm.handle_event("alpha", claim("c1", "gopiv", 70, 100.0))
    solo.cm.handle_event("gamma", claim("c2", "vevov", 70, 101.0))
    assert last(solo)[1]["reason"] == "claimed"
    assert last(solo)[1]["holder"] == "gopiv"


def test_claim_tie_on_time_broken_by_lower_host(solo, clock):
    solo.cm.handle_event("gamma", claim("c1", "gopiv", 70, 100.0))
    solo.cm.handle_event("alpha", claim("c2", "vevov", 70, 100.0))
    assert last(solo) == ("map_ack", {"claim_id": "c2"})
    assert [c.claim_id for c in solo.cm.live_claims()] == ["c2"]
    solo.cm.handle_event("gamma", claim("c3", "zz", 70, 100.0))
    assert last(solo)[1]["reason"] == "claimed"


def test_remembered_claim_losing_to_later_winner_is_dropped(solo, clock):
    solo.cm.handle_event("gamma", claim("c1", "gopiv", 70, 100.0))
    solo.cm.handle_event("alpha", claim("c2", "vevov", 70, 99.0))
    assert [c.claim_id for c in solo.cm.live_claims()] == ["c2"]


def test_other_channel_claims_do_not_conflict(solo, clock):
    solo.cm.handle_event("alpha", claim("c1", "gopiv", 70, 100.0))
    solo.cm.handle_event("gamma", claim("c2", "vevov", 71, 101.0))
    assert last(solo)[0] == "map_ack"
    assert len(solo.cm.live_claims()) == 2


def test_republished_claim_is_acked_again(solo, clock):
    solo.cm.handle_event("alpha", claim("c1", "gopiv", 70, 100.0))
    solo.cm.handle_event("alpha", claim("c1", "gopiv", 70, 100.0))
    assert [t for t, _ in solo.sent] == ["map_ack", "map_ack"]
    assert len(solo.cm.live_claims()) == 1


def test_release_and_row_forget_remembered_claim(solo, clock):
    solo.cm.handle_event("alpha", claim("c1", "gopiv", 70, 100.0))
    solo.cm.handle_event("alpha", {"type": "map_release", "claim_id": "c1"})
    assert solo.cm.live_claims() == []
    solo.cm.handle_event("alpha", claim("c2", "gopiv", 70, 100.0))
    solo.cm.handle_event("alpha", {"type": "map_row", **row("gopiv", 70)})
    assert solo.cm.live_claims() == []


def test_release_from_another_host_is_ignored(solo, clock):
    solo.cm.handle_event("alpha", claim("c1", "gopiv", 70, 100.0))
    solo.cm.handle_event("gamma", {"type": "map_release", "claim_id": "c1"})
    assert len(solo.cm.live_claims()) == 1


def test_own_claim_beats_later_claim_and_loses_to_earlier(solo, clock):
    solo.cm.add_own_claim("mine", "gopiv", 70, 100.0)
    solo.cm.handle_event("alpha", claim("c1", "vevov", 70, 101.0))
    assert last(solo)[1]["reason"] == "claimed"
    solo.cm.handle_event("alpha", claim("c2", "vevov", 70, 99.0))
    assert last(solo) == ("map_ack", {"claim_id": "c2"})
    assert any(c.claim_id == "mine" for c in solo.cm.live_claims())


def test_malformed_claim_dropped(solo):
    assert solo.cm.handle_event("alpha", {"type": "map_claim", "claim_id": "c"})
    assert solo.sent == []


def test_ack_and_nack_reach_the_answer_handler(solo):
    solo.cm.handle_event("alpha", {"type": "map_ack", "claim_id": "c1"})
    solo.cm.handle_event(
        "gamma", {"type": "map_nack", "claim_id": "c1", "reason": "held", "holder": "v"}
    )
    assert [(h, e["type"]) for h, e in solo.answers] == [
        ("alpha", "map_ack"), ("gamma", "map_nack")]


# -- integration over loopback ZeroMQ ----------------------------------


def test_claim_ack_and_each_nack_reason_over_the_wire(nodes, clock):
    a, b = mesh(nodes, "alpha", "beta")
    b.cs.commit_row("vevov", 70)
    a.cm.publish_claim(a.cm.add_own_claim("free", "gopiv", 71, clock.t))
    a.cm.publish_claim(a.cm.add_own_claim("held", "gopiv", 70, clock.t))
    a.cm.publish_claim(a.cm.add_own_claim("recent", "gopiv", 70, clock.t, "vevov"))
    assert wait_until(lambda: len(a.answers) == 3)
    got = {e["claim_id"]: e for _, e in a.answers}
    assert got["free"]["type"] == "map_ack"
    assert got["held"]["reason"] == "held"
    assert got["recent"]["reason"] == "recent"


def test_simultaneous_opposing_claims_resolve_by_tie_break(nodes, clock):
    a, b, c = mesh(nodes, "alpha", "beta", "gamma")
    ca = a.cm.add_own_claim("ca", "gopiv", 70, 100.0)
    cb = b.cm.add_own_claim("cb", "vevov", 70, 100.0)
    a.cm.publish_claim(ca)
    b.cm.publish_claim(cb)
    assert wait_until(lambda: any(e["claim_id"] == "cb" and e["type"] == "map_nack"
                                  for _, e in b.answers))
    assert wait_until(lambda: any(e["claim_id"] == "ca" and e["type"] == "map_ack"
                                  for h, e in a.answers if h == "gamma"))
    assert not any(e["claim_id"] == "ca" and e["type"] == "map_nack" for _, e in a.answers)
    assert any(e["claim_id"] == "cb" and e["reason"] == "claimed"
               for _, e in b.answers if e["type"] == "map_nack")
