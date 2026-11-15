"""Owner-side reservation, picking and scoring over real loopback peering."""

from __future__ import annotations

import random
import threading
import time

import pytest

from mapnet import clock, mesh, nodes, report, row, wait_until  # noqa: F401
from mbtools.registry import channelmap as cmod
from mbtools.registry.channelmap import (
    ChannelOutOfRange, ChannelMap, ClaimExpired, Held, NoChannel, NotOwner,
    UnknownClaim,
)

DAY = 86400.0
OWNED = {"gopiv", "vevov", "vevav"}


def fast(**kw):
    kw.setdefault("is_owned", lambda n: n in OWNED)
    kw.setdefault("network", lambda: None)
    kw.setdefault("ack_timeout_s", 0.4)
    kw.setdefault("channel_range", (70, 73))
    kw.setdefault("rng", random.Random(1))
    return kw


def make_mesh(nodes, *hosts, **kw):
    made = [nodes(h, **fast(**kw)).start() for h in hosts]
    for a in made:
        for b in made:
            if a is not b:
                a.link_to(b)
    return made


def test_not_owner_is_refused(nodes):
    a, = make_mesh(nodes, "alpha")
    with pytest.raises(NotOwner) as err:
        a.cm.reserve("other")
    assert err.value.code == "not_owner"
    with pytest.raises(NotOwner):
        a.cm.clear("other")


def test_reserve_and_commit_replicates_row(nodes):
    a, b = make_mesh(nodes, "alpha", "beta")
    got = a.cm.reserve("gopiv")
    assert got["channel"] in range(70, 74) and got["displaces"] is None
    assert [c.claim_id for c in a.cm.live_claims()] == [got["claim_id"]]
    committed = a.cm.commit(got["claim_id"])
    assert committed["kind"] == "reserved" and committed["channel"] == got["channel"]
    assert a.cm.live_claims() == []
    assert wait_until(
        lambda: (b.cs.get_row("gopiv") or {}).get("channel") == got["channel"]
    )


def test_commit_unknown_and_expired_claims(nodes, clock):
    a, = make_mesh(nodes, "alpha")
    with pytest.raises(UnknownClaim) as err:
        a.cm.commit("nope")
    assert err.value.code == "unknown_claim"
    got = a.cm.reserve("gopiv")
    clock.t += 31
    with pytest.raises(ClaimExpired) as err:
        a.cm.commit(got["claim_id"])
    assert err.value.code == "claim_expired"


def test_release_drops_claim_everywhere(nodes):
    a, b = make_mesh(nodes, "alpha", "beta")
    got = a.cm.reserve("gopiv", 71)
    assert wait_until(lambda: [c.claim_id for c in b.cm.live_claims()] == [got["claim_id"]])
    assert a.cm.release(got["claim_id"]) is True
    assert a.cm.release(got["claim_id"]) is False
    assert wait_until(lambda: b.cm.live_claims() == [])
    with pytest.raises(UnknownClaim):
        a.cm.commit(got["claim_id"])


def test_named_channel_held_is_refused(nodes):
    a, b = make_mesh(nodes, "alpha", "beta")
    b.cm.is_owned = lambda n: True
    b.cm.commit(b.cm.reserve("vevov", 72)["claim_id"])
    assert wait_until(lambda: a.cs.get_row("vevov") is not None)
    with pytest.raises(Held) as err:
        a.cm.reserve("gopiv", 72)
    assert err.value.code == "held" and err.value.holder == "vevov"
    assert a.cm.live_claims() == []


def test_named_channel_held_only_at_peer_is_refused_by_nack(nodes):
    a, b = make_mesh(nodes, "alpha", "beta")
    b.cs.commit_row("vevov", 72)
    with pytest.raises(Held):
        a.cm.reserve("gopiv", 72)
    assert wait_until(lambda: b.cm.live_claims() == [])


def test_out_of_range(nodes):
    a, = make_mesh(nodes, "alpha")
    with pytest.raises(ChannelOutOfRange) as err:
        a.cm.reserve("gopiv", 5)
    assert err.value.code == "channel_out_of_range"


def test_simultaneous_same_channel_exactly_one_commits(nodes):
    a, b = make_mesh(nodes, "alpha", "beta", channel_range=(70, 71))
    a.cm.rng, b.cm.rng = random.Random(7), random.Random(7)
    b.cm.is_owned = lambda n: n == "vevov"
    a.cm.is_owned = lambda n: n == "gopiv"
    results = {}

    def go(node, name):
        results[name] = node.cm.reserve(name)

    threads = [threading.Thread(target=go, args=(a, "gopiv")),
               threading.Thread(target=go, args=(b, "vevov"))]
    for t in threads:
        t.start()
    for t in threads:
        t.join(20)
    assert set(results) == {"gopiv", "vevov"}
    assert results["gopiv"]["channel"] != results["vevov"]["channel"]
    a.cm.commit(results["gopiv"]["claim_id"])
    b.cm.commit(results["vevov"]["claim_id"])
    assert wait_until(lambda: a.cs.get_row("vevov") and b.cs.get_row("gopiv"))
    assert not any(r["conflict"] for r in a.cs.marked_rows())


def test_simultaneous_named_claims_one_refused(nodes):
    a, b = make_mesh(nodes, "alpha", "beta")
    a.cm.is_owned = lambda n: n == "gopiv"
    b.cm.is_owned = lambda n: n == "vevov"
    outcome = {}

    def go(node, name):
        try:
            outcome[name] = node.cm.reserve(name, 70)
        except cmod.ChannelMapError as exc:
            outcome[name] = exc

    threads = [threading.Thread(target=go, args=(a, "gopiv")),
               threading.Thread(target=go, args=(b, "vevov"))]
    for t in threads:
        t.start()
    for t in threads:
        t.join(20)
    won = [k for k, v in outcome.items() if isinstance(v, dict)]
    lost = [v for v in outcome.values() if isinstance(v, cmod.Claimed)]
    assert len(won) == 1 and len(lost) == 1


def full_map(node, last_seen):
    for i, ch in enumerate(range(70, 74)):
        node.cs.commit_row(f"r{i}", ch)
        r = node.cs.get_row(f"r{i}")
        r["last_seen"] = last_seen[i]
        node.cs._put(r)
        node.cs._conn.commit()


def test_displaces_oldest_row_over_a_day(nodes, clock):
    a, b = make_mesh(nodes, "alpha", "beta")
    t = clock.t
    full_map(a, [t - 2 * DAY, t - 3 * DAY, t - 1000, t - 5])
    for r in a.cs.map_rows():
        a.cm.publish_row(r)
    assert wait_until(lambda: len(b.cs.map_rows()) == 4)
    got = a.cm.reserve("gopiv")
    assert (got["channel"], got["displaces"]) == (71, "r1")
    committed = a.cm.commit(got["claim_id"])
    assert committed["channel"] == 71
    assert a.cs.get_row("r1")["kind"] == "none"
    assert wait_until(
        lambda: (b.cs.get_row("r1") or {}).get("kind") == "none"
        and (b.cs.get_row("gopiv") or {}).get("channel") == 71
    )


def test_no_channel_when_nothing_is_old_enough(nodes, clock):
    a, b = make_mesh(nodes, "alpha", "beta")
    t = clock.t
    full_map(a, [t - 2 * DAY, t - 3 * DAY, t - 1000, t - 5])
    clock.t = t
    for r in a.cs.map_rows():
        r["last_seen"] = t - 100
        a.cs._put(r)
    a.cs._conn.commit()
    with pytest.raises(NoChannel) as err:
        a.cm.reserve("gopiv")
    assert err.value.code == "no_channel"


def test_peer_refuses_displacing_a_recently_seen_row(nodes, clock):
    a, b = make_mesh(nodes, "alpha", "beta")
    t = clock.t
    full_map(a, [t - 2 * DAY, t - 3 * DAY, t - 1000, t - 5])
    for r in a.cs.map_rows():
        a.cm.publish_row(r)
    assert wait_until(lambda: len(b.cs.map_rows()) == 4)
    seen = b.cs.get_row("r1")
    b.cs.map_seen("r1", seen["channel"], t - 60)
    got = a.cm.reserve("gopiv")
    assert got["displaces"] == "r0"


def test_unnamed_reserve_moves_past_a_peer_held_channel(nodes):
    a, b = make_mesh(nodes, "alpha", "beta")
    b.cs.commit_row("x", 70)
    got = a.cm.reserve("gopiv")
    assert got["channel"] in (71, 72, 73)


def test_retry_gives_up_after_five_attempts(nodes):
    a, b = make_mesh(nodes, "alpha", "beta", channel_range=(70, 90))
    for ch in range(70, 91):
        b.cs.commit_row(f"x{ch}", ch)
    sent = []
    real = a.cm.publisher
    a.cm.publisher = lambda t, p: (sent.append(t), real(t, p))
    with pytest.raises(NoChannel):
        a.cm.reserve("gopiv")
    assert sent.count("map_claim") == 5


def test_silent_peer_does_not_block_beyond_two_rounds(nodes):
    a, = make_mesh(nodes, "alpha", ack_timeout_s=0.3)
    a.cm.reachable_map_peers = lambda: ["ghost"]
    start = time.monotonic()
    got = a.cm.reserve("gopiv")
    took = time.monotonic() - start
    assert got["channel"] in range(70, 74)
    assert 0.55 <= took < 2.0


def test_peer_without_map_is_not_waited_on(nodes):
    a, = make_mesh(nodes, "alpha", ack_timeout_s=5.0)
    old = nodes("oldpeer", with_map=False).start()
    old.link_to(a)
    a.link_to(old, advertises_map=False)
    start = time.monotonic()
    a.cm.reserve("gopiv")
    assert time.monotonic() - start < 2.0


def test_answers_end_the_wait_early(nodes):
    a, b = make_mesh(nodes, "alpha", "beta", ack_timeout_s=5.0)
    start = time.monotonic()
    a.cm.reserve("gopiv")
    assert time.monotonic() - start < 2.0


def test_clear_writes_tombstone_and_replicates(nodes):
    a, b = make_mesh(nodes, "alpha", "beta")
    a.cm.commit(a.cm.reserve("gopiv", 70)["claim_id"])
    assert wait_until(lambda: b.cs.get_row("gopiv") is not None)
    row_ = a.cm.clear("gopiv")
    assert row_["kind"] == "none"
    assert wait_until(lambda: b.cs.get_row("gopiv")["kind"] == "none")


# -- picking and scoring (no peers needed) -----------------------------


def picker(nodes, scores_for, rng_seed=3, lo=70, hi=75):
    n = nodes("solo", **fast(network=lambda: "aa:bb", channel_range=(lo, hi),
                              rng=random.Random(rng_seed)))
    i = 0
    for ch, losses in scores_for.items():
        for loss in losses:
            i += 1
            n.cs.store_report(report(i, channel=ch, loss_pct=loss, network_mac="aa:bb"))
    return n


def test_order_good_then_unmeasured_then_rest(nodes):
    n = picker(nodes, {70: [20.0], 71: [1.0], 72: [3.0], 73: [50.0]})
    order = n.cm.free_channels()
    assert order[:2] == [71, 72]
    assert sorted(order[2:4]) == [74, 75]
    assert order[4:] == [70, 73]


def test_unmeasured_order_uses_the_injected_rng(nodes):
    a = picker(nodes, {}, rng_seed=5).cm.free_channels()
    b = picker(nodes, {}, rng_seed=5).cm.free_channels()
    assert a == b and sorted(a) == list(range(70, 76))


def test_score_is_mean_of_five_newest_reports(nodes):
    n = picker(nodes, {})
    for i, loss in enumerate([0, 0, 0, 0, 0, 60, 60]):
        n.cs.store_report(report(100 + i, channel=70, loss_pct=loss,
                                 network_mac="aa:bb", measured_at=1_000_000.0 - 100 + i))
    s = {r["channel"]: r for r in n.cm.scores()}
    assert s[70]["score"] == 24.0 and s[70]["reports"] == 5


def test_other_networks_do_not_count_and_no_network_is_unmeasured(nodes):
    n = picker(nodes, {})
    n.cs.store_report(report(1, channel=70, loss_pct=1.0, network_mac="zz:zz"))
    assert all(r["score"] is None for r in n.cm.scores())
    n.cm.network = lambda: "zz:zz"
    assert n.cm.free_channels()[0] == 70
    n.cm.network = lambda: None
    assert all(r["score"] is None for r in n.cm.scores())


def test_free_excludes_occupied_and_claimed_and_tombstones(nodes):
    n = picker(nodes, {})
    n.cs.commit_row("x", 70)
    n.cs.clear_row("y")
    n.cm.add_own_claim("c", "z", 71, 1.0)
    assert 70 not in n.cm.free_channels() and 71 not in n.cm.free_channels()
    assert 72 in n.cm.free_channels()


def test_channel_range_env(monkeypatch, nodes):
    monkeypatch.setenv("MBREGISTRY_CHANNEL_RANGE", "20-22")
    n = nodes("e")
    assert list(n.cm.assignable()) == [20, 21, 22]
    monkeypatch.setenv("MBREGISTRY_CHANNEL_RANGE", "junk")
    assert list(nodes("f").cm.assignable()) == list(range(11, 84))


def test_device_owner_check_counts_connected_local_and_virtual_boards(tmp_path):
    from mbtools.registry.channelmap import device_owner_check
    from mbtools.registry.store import Store

    store = Store(tmp_path / "o.db")
    owned = device_owner_check(store)
    assert not owned("vevov")
    store.upsert_virtual("sim-vevov", "vevov", "robot", "s")
    assert owned("vevov") and owned("VEVOV") and not owned("gopiv")
    store.close()
