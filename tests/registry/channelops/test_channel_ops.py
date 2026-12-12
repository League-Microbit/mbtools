"""Channel map client operations on the local socket and the remote API."""

from __future__ import annotations

import json
import shutil
import socket
import tempfile
import threading
import time

import pytest

from mapnet import Clock, Node, _ports, _ZcModule, report as peer_report  # noqa: F401
from mapnet import clock, nodes, wait_until  # noqa: F401
from mbtools.registry import channelmap as cmod
from mbtools.registry.api import RegistryAPIServer
from mbtools.registry.channelmap import ChannelMap, ChannelMapError, device_owner_check
from mbtools.registry.channelops import CHANNEL_OPS, attach_watch
from mbtools.registry.channelstore import ChannelStore
from mbtools.registry.client import ChannelMapClientError, InvalidRequestError, RegistryClient
from mbtools.registry.eventbus import EventBus
from mbtools.registry.flash import FlashOp
from mbtools.registry.locks import LockManager
from mbtools.registry.remote_api import RemoteAPIServer
from mbtools.registry.remote_client import RemoteRegistryClient
from mbtools.registry.store import Store

OWNED = {"gopiv", "vevov", "vevav"}
MAC = "aa:bb:cc:dd:ee:01"


class Json:
    def __init__(self, sock: socket.socket) -> None:
        sock.settimeout(10.0)
        self.sock = sock
        self.rfile = sock.makefile("r", encoding="utf-8", newline="\n")

    def request(self, obj: dict) -> dict:
        self.sock.sendall((json.dumps(obj) + "\n").encode())
        return json.loads(self.rfile.readline())

    def recv(self) -> dict:
        return json.loads(self.rfile.readline())

    def close(self) -> None:
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.sock.close()


class Rig:
    def __init__(self, tmp_path, clock, **cm_kwargs) -> None:
        self.dir = tempfile.mkdtemp(prefix="mbregistry-ops-")
        self.store = Store(tmp_path / "ops.db")
        self.clock = clock
        cm_kwargs.setdefault("is_owned", lambda n: n in OWNED)
        cm_kwargs.setdefault("network", lambda: MAC)
        cm_kwargs.setdefault("channel_range", (70, 73))
        cm_kwargs.setdefault("ack_timeout_s", 0.3)
        self.cm = ChannelMap(
            ChannelStore(self.store, clock=clock, host="alpha"), host="alpha",
            **cm_kwargs,
        )
        self.bus = EventBus()
        attach_watch(self.cm, self.bus.publish, "alpha")
        self.locks = LockManager()
        self.local = RegistryAPIServer(
            socket_path=f"{self.dir}/api.sock", store=self.store, locks=self.locks,
            flash_op=FlashOp(locks=self.locks, store=self.store),
            sweep_interval_s=100.0, eventbus=self.bus,
        )
        self.remote = RemoteAPIServer(
            host="127.0.0.1", port=0, store=self.store, locks=self.locks,
            sweep_interval_s=100.0, eventbus=self.bus,
        )
        self.local.channel_map = self.cm
        self.remote.channel_map = self.cm
        self.local.start()
        self.remote.start()

    def local_client(self) -> RegistryClient:
        return RegistryClient(self.local.socket_path)

    def remote_client(self) -> RemoteRegistryClient:
        return RemoteRegistryClient("127.0.0.1", self.remote.bound_port)

    def raw(self, transport: str) -> Json:
        if transport == "local":
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s.connect(str(self.local.socket_path))
        else:
            s = socket.create_connection(("127.0.0.1", self.remote.bound_port))
        return Json(s)

    def close(self) -> None:
        self.local.stop()
        self.remote.stop()
        self.store.close()
        shutil.rmtree(self.dir, ignore_errors=True)


@pytest.fixture
def rig(tmp_path, clock):
    r = Rig(tmp_path, clock)
    yield r
    r.close()


@pytest.fixture(params=["local", "remote"])
def transport(request):
    return request.param


@pytest.fixture
def client(rig, transport):
    c = rig.local_client() if transport == "local" else rig.remote_client()
    yield c
    c.close()


def good_report(**over):
    r = dict(channel=72, loss_pct=3.5, polls_sent=40, polls_lost=1, window_s=60.0,
             network_mac=MAC, network_label="Garage", robot="gopiv", relay="r1")
    r.update(over)
    return r


def test_every_op_is_dispatched():
    assert len(CHANNEL_OPS) == 10


def test_report_scores_reports_round_trip(client, rig):
    stored = client.channels_report(**good_report(measured_at=rig.clock() - 5))
    assert stored["channel"] == 72 and stored["loss_pct"] == 3.5
    assert stored["reporter_host"] == "alpha" and stored["report_id"]
    scores = {s["channel"]: s for s in client.channels_scores()}
    assert scores[72]["score"] == 3.5 and scores[72]["reports"] == 1
    assert scores[71]["score"] is None
    assert set(scores) == {70, 71, 72, 73}
    got = client.channels_reports(channel=72)
    assert [r["report_id"] for r in got] == [stored["report_id"]]
    assert client.channels_reports(channel=71) == []
    assert client.channels_reports(network_mac="aa:bb:cc:dd:ee:02") == []
    assert len(client.channels_reports(limit=1)) == 1


def test_report_fills_in_the_registrys_network(client):
    stored = client.channels_report(
        channel=71, loss_pct=1.0, polls_sent=30, polls_lost=0, window_s=30.0
    )
    assert stored["network_mac"] == MAC


def test_report_without_known_network_is_invalid(tmp_path, clock):
    r = Rig(tmp_path, clock, network=lambda: None)
    try:
        with r.local_client() as c:
            with pytest.raises(InvalidRequestError):
                c.channels_report(
                    channel=71, loss_pct=1.0, polls_sent=30, polls_lost=0, window_s=30.0
                )
    finally:
        r.close()


@pytest.mark.parametrize("over", [
    {"channel": 99}, {"loss_pct": 101.0}, {"polls_sent": 3}, {"channel": "x"},
    {"loss_pct": None},
])
def test_report_invalid_arguments(client, over):
    args = good_report()
    args.update(over)
    with pytest.raises(InvalidRequestError):
        client.channels_report(**args) if args["loss_pct"] is not None else client._request(
            {"op": "channels_report", **{k: v for k, v in args.items() if v is not None}}
        )


def test_reserve_commit_list_free_release_clear(client, rig):
    free = client.map_free()
    assert sorted(free) == [70, 71, 72, 73]
    claim = client.map_reserve("gopiv")
    assert claim["channel"] in free and claim["displaces"] is None
    assert claim["channel"] not in client.map_free()
    row = client.map_commit(claim["claim_id"])
    assert row["name"] == "gopiv" and row["kind"] == "reserved"
    assert row["channel"] == claim["channel"]
    rows = client.map_list()
    assert [(r["name"], r["conflict"], r["mismatch"]) for r in rows] == [
        ("gopiv", False, False)
    ]
    second = client.map_reserve("vevov", 73 if claim["channel"] != 73 else 72)
    assert client.map_release(second["claim_id"]) is True
    assert client.map_release(second["claim_id"]) is False
    cleared = client.map_clear("gopiv")
    assert cleared["kind"] == "none" and cleared["channel"] is None
    assert sorted(client.map_free()) == [70, 71, 72, 73]


def test_map_seen_and_mismatch_marking(client, rig):
    claim = client.map_reserve("gopiv", 70)
    client.map_commit(claim["claim_id"])
    rig.clock.t += 5
    row = client.map_seen("gopiv", 71)
    assert row["seen_channel"] == 71
    assert client.map_list()[0]["mismatch"] is True
    with pytest.raises(InvalidRequestError):
        client.map_seen("gopiv", 200)


def test_conflicts_are_marked(client, rig):
    rig.cm.store.map_row(dict(
        name="a", channel=70, kind="reserved", owner_host="x", set_at=1.0,
        last_seen=1.0, seen_channel=None, version_ts=1.0, version_host="x"))
    rig.cm.store.map_row(dict(
        name="b", channel=70, kind="reserved", owner_host="y", set_at=1.0,
        last_seen=1.0, seen_channel=None, version_ts=1.0, version_host="y"))
    assert [r["conflict"] for r in client.map_list()] == [True, True]


def test_not_owner_on_both_transports(client):
    for call in (
        lambda: client.map_reserve("stranger"),
        lambda: client.map_clear("stranger"),
    ):
        with pytest.raises(ChannelMapClientError) as err:
            call()
        assert err.value.code == "not_owner" and err.value.holder is None


def test_held_carries_the_holder(client):
    client.map_commit(client.map_reserve("gopiv", 70)["claim_id"])
    with pytest.raises(ChannelMapClientError) as err:
        client.map_reserve("vevov", 70)
    assert err.value.code == "held" and err.value.holder == "gopiv"


def test_claimed_carries_the_claimant(client):
    client.map_reserve("gopiv", 71)
    with pytest.raises(ChannelMapClientError) as err:
        client.map_reserve("vevov", 71)
    assert err.value.code == "claimed" and err.value.holder == "gopiv"


def test_out_of_range_unknown_and_expired_claims(client, rig):
    with pytest.raises(ChannelMapClientError) as err:
        client.map_reserve("gopiv", 12)
    assert err.value.code == "channel_out_of_range"
    with pytest.raises(ChannelMapClientError) as err:
        client.map_commit("nope")
    assert err.value.code == "unknown_claim"
    claim = client.map_reserve("gopiv", 70)
    rig.clock.t += 31
    with pytest.raises(ChannelMapClientError) as err:
        client.map_commit(claim["claim_id"])
    assert err.value.code == "claim_expired"


def test_no_channel_when_everything_is_taken_and_recent(client, rig):
    for i, ch in enumerate(range(70, 74)):
        rig.cm.store.map_row(dict(
            name=f"r{i}", channel=ch, kind="reserved", owner_host="x",
            set_at=rig.clock(), last_seen=rig.clock(), seen_channel=None,
            version_ts=rig.clock(), version_host="x"))
    with pytest.raises(ChannelMapClientError) as err:
        client.map_reserve("gopiv")
    assert err.value.code == "no_channel"


@pytest.mark.parametrize("exc", [
    cmod.NotOwner, cmod.NoChannel, cmod.Held, cmod.Claimed, cmod.Recent,
    cmod.ClaimExpired, cmod.UnknownClaim, cmod.ChannelOutOfRange,
])
def test_every_error_code_reaches_the_client(client, rig, exc):
    def boom(*a, **k):
        raise exc("nope", "someone")

    rig.cm.reserve = boom
    with pytest.raises(ChannelMapClientError) as err:
        client.map_reserve("gopiv")
    assert err.value.code == exc.code and err.value.holder == "someone"
    assert isinstance(err.value, ChannelMapClientError)


@pytest.mark.parametrize("op,args", [
    ("map_reserve", {}), ("map_commit", {}), ("map_release", {}), ("map_clear", {}),
    ("map_seen", {"name": "x"}), ("map_reserve", {"name": "gopiv", "channel": "70"}),
    ("map_reserve", {"name": "gopiv", "channel": 70.5}),
    ("channels_reports", {"limit": -1}), ("channels_reports", {"channel": True}),
])
def test_invalid_arguments(rig, transport, op, args):
    c = rig.raw(transport)
    try:
        resp = c.request({"op": op, **args})
        assert resp["ok"] is False and resp["code"] == "invalid_request"
    finally:
        c.close()


def test_no_channel_map_is_a_clear_error(rig, transport):
    rig.local.channel_map = None
    rig.remote.channel_map = None
    c = rig.raw(transport)
    try:
        resp = c.request({"op": "map_list"})
        assert resp["ok"] is False and resp["code"] == "no_channel_map"
        assert c.request({"op": "list"})["ok"] is True
    finally:
        c.close()


def test_raw_requests_and_responses(rig, transport):
    c = rig.raw(transport)
    try:
        r = c.request({"op": "channels_report", **good_report(measured_at=rig.clock())})
        assert r["ok"] and r["stored"] is True and r["report"]["channel"] == 72
        r = c.request({"op": "channels_scores", "network_mac": MAC})
        assert r["network_mac"] == MAC and len(r["scores"]) == 4
        r = c.request({"op": "channels_reports", "channel": 72, "limit": 5})
        assert len(r["reports"]) == 1
        assert c.request({"op": "map_free"})["channels"]
        res = c.request({"op": "map_reserve", "name": "gopiv", "channel": 70})
        assert set(res) == {"ok", "claim_id", "channel", "displaces"}
        r = c.request({"op": "map_commit", "claim_id": res["claim_id"]})
        assert r["ok"] and r["row"]["channel"] == 70
        assert c.request({"op": "map_seen", "name": "gopiv", "channel": 70})["row"]
        assert c.request({"op": "map_list"})["rows"][0]["name"] == "gopiv"
        res = c.request({"op": "map_reserve", "name": "vevov"})
        assert c.request({"op": "map_release", "claim_id": res["claim_id"]}) == {
            "ok": True, "released": True}
        r = c.request({"op": "map_clear", "name": "gopiv"})
        assert r["row"]["kind"] == "none"
        err = c.request({"op": "map_reserve", "name": "vevov", "channel": 12})
        assert err["ok"] is False and err["code"] == "channel_out_of_range"
        assert "error" in err
    finally:
        c.close()


def test_slow_reserve_does_not_block_other_connections(rig, transport):
    gate = threading.Event()
    started = threading.Event()
    real = rig.cm.reserve

    def slow(name, channel=None, group=None):
        started.set()
        gate.wait(10)
        return real(name, channel, group)

    rig.cm.reserve = slow
    result = {}

    def work():
        c = rig.local_client() if transport == "local" else rig.remote_client()
        with c:
            result["claim"] = c.map_reserve("gopiv")

    t = threading.Thread(target=work)
    t.start()
    assert started.wait(5)
    other = rig.raw(transport)
    try:
        t0 = time.monotonic()
        assert other.request({"op": "list"})["ok"] is True
        assert other.request({"op": "map_list"})["ok"] is True
        assert time.monotonic() - t0 < 2.0
    finally:
        other.close()
    gate.set()
    t.join(10)
    assert result["claim"]["channel"] in range(70, 74)


def _watch(rig, transport):
    c = rig.raw(transport)
    assert c.request({"op": "watch"}) == {"ok": True}
    events: list[dict] = []

    def reader():
        try:
            while True:
                events.append(c.recv())
        except Exception:
            pass

    threading.Thread(target=reader, daemon=True).start()
    return c, events


def test_watch_sees_local_commit_displacement_and_clear(rig, transport):
    old = rig.clock() - 2 * 86400
    rig.cm.store.map_row(dict(
        name="stale", channel=70, kind="reserved", owner_host="x", set_at=old,
        last_seen=old, seen_channel=None, version_ts=old, version_host="x"))
    rig.cm.channel_range = (70, 70)
    w, events = _watch(rig, transport)
    try:
        with rig.local_client() as c:
            claim = c.map_reserve("gopiv")
            assert claim["displaces"] == "stale"
            c.map_commit(claim["claim_id"])
            assert wait_until(lambda: {e["name"] for e in events} == {"gopiv", "stale"})
            c.map_clear("gopiv")
            assert wait_until(lambda: any(
                e["name"] == "gopiv" and e["kind"] == "none" for e in events))
        ev = next(e for e in events if e["name"] == "gopiv")
        assert ev["type"] == "map_row" and ev["host"] == "alpha"
        assert ev["kind"] == "reserved" and ev["channel"] == 70
        assert ev["conflict"] is False and ev["mismatch"] is False
    finally:
        w.close()


def test_watch_sees_map_seen_changes_only(rig, transport):
    w, events = _watch(rig, transport)
    try:
        with rig.local_client() as c:
            c.map_seen("newbot", 60)
            assert wait_until(lambda: len(events) == 1)
            rig.clock.t += 5
            c.map_seen("newbot", 60)
            time.sleep(0.2)
            assert len(events) == 1
            rig.clock.t += 5
            c.map_seen("newbot", 61)
            assert wait_until(lambda: len(events) == 2)
        assert events[1]["seen_channel"] == 61
    finally:
        w.close()


def test_watch_sees_a_peers_commit(tmp_path, nodes, clock):
    a = nodes("alpha", is_owned=lambda n: n == "gopiv", network=lambda: MAC,
              channel_range=(70, 73), ack_timeout_s=0.4).start()
    b = nodes("beta", is_owned=lambda n: n == "vevov", network=lambda: MAC,
              channel_range=(70, 73), ack_timeout_s=0.4).start()
    a.link_to(b)
    b.link_to(a)
    bus = EventBus()
    attach_watch(a.cm, bus.publish, "alpha")
    q = bus.subscribe()
    claim = b.cm.reserve("vevov")
    b.cm.commit(claim["claim_id"])
    deadline = time.monotonic() + 5
    got = None
    while time.monotonic() < deadline and got is None:
        try:
            ev = q.get(timeout=0.2)
        except Exception:
            continue
        if ev["name"] == "vevov":
            got = ev
    assert got is not None
    assert got["type"] == "map_row" and got["channel"] == claim["channel"]
    assert got["owner_host"] == "beta" and got["host"] == "alpha"


def test_registered_virtual_board_satisfies_the_owner_check(tmp_path, clock):
    r = Rig(tmp_path, clock, is_owned=None)
    r.cm.is_owned = device_owner_check(r.store)
    try:
        w = r.raw("local")
        with r.local_client() as c:
            with pytest.raises(ChannelMapClientError) as err:
                c.map_reserve("tinybot")
            assert err.value.code == "not_owner"
        reg = r.raw("local")
        ack = reg.request({
            "op": "register_board", "name": "tinybot", "endpoint": "127.0.0.1:9",
            "role": "NEZHA2", "serial": "1198504156", "simulated": True,
        })
        assert ack["ok"] is True
        with r.local_client() as c:
            claim = c.map_reserve("tinybot")
            row = c.map_commit(claim["claim_id"])
            assert row["name"] == "tinybot" and row["channel"] == claim["channel"]
        with r.remote_client() as rc:
            assert rc.map_clear("tinybot")["kind"] == "none"
        reg.close()
        w.close()
    finally:
        r.close()
