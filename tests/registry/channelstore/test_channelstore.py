from __future__ import annotations

import sqlite3

import pytest

from mbtools.registry.channelstore import ChannelStore
from mbtools.registry.store import Store
from mbtools.relay.naming import name_to_radio

NAME = "gopiv"
DERIVED = name_to_radio(NAME)[0]


class Clock:
    def __init__(self, t: float = 1_000_000.0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def cs(tmp_path, clock):
    store = Store(tmp_path / "devices.db")
    yield ChannelStore(store, clock=clock, host="host-b")
    store.close()


def report(i=0, **kw):
    r = dict(
        report_id=f"r{i}", network_mac="aa:bb", network_label=None, channel=20,
        loss_pct=5.0, polls_sent=20, polls_lost=1, window_s=60.0, robot=None,
        relay=None, reporter_host="h", measured_at=1_000_000.0 - i,
    )
    r.update(kw)
    return r


def row(name, channel, kind, ts, host="host-a", **kw):
    r = dict(
        name=name, channel=channel, kind=kind, owner_host=None, set_at=ts,
        last_seen=ts, seen_channel=None, version_ts=ts, version_host=host,
    )
    r.update(kw)
    return r


def test_tables_idempotent_and_others_untouched(tmp_path):
    path = tmp_path / "devices.db"
    Store(path).close()
    Store(path).close()
    con = sqlite3.connect(path)
    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master")}
    assert {"device", "peer", "name_registry", "channel_map", "channel_report",
            "channel_meta", "channel_report_recent"} <= tables


@pytest.mark.parametrize("kw", [
    {"channel": 84}, {"channel": -1}, {"loss_pct": 101}, {"loss_pct": -1},
    {"polls_sent": 19},
])
def test_report_rejected(cs, kw):
    with pytest.raises(ValueError):
        cs.store_report(report(**kw))
    assert cs.reports() == []


def test_report_boundaries_accepted(cs):
    assert cs.store_report(report(0, channel=0, loss_pct=0))
    assert cs.store_report(report(1, channel=83, loss_pct=100))


def test_report_duplicate_ignored(cs):
    assert cs.store_report(report(1)) is True
    assert cs.store_report(report(1, loss_pct=50)) is False
    assert [r["loss_pct"] for r in cs.reports()] == [5.0]


def test_report_skew_replaced_by_received_at(cs, clock):
    cs.store_report(report(1, measured_at=clock.t + 301))
    cs.store_report(report(2, measured_at=clock.t + 299))
    by_id = {r["report_id"]: r for r in cs.reports()}
    assert by_id["r1"]["measured_at"] == clock.t
    assert by_id["r2"]["measured_at"] == clock.t + 299


def test_report_trim_500_newest(cs):
    for i in range(505):
        cs.store_report(report(i))
    rows = cs.reports(network_mac="aa:bb", channel=20)
    assert len(rows) == 500
    assert {r["report_id"] for r in rows} == {f"r{i}" for i in range(500)}
    cs.store_report(report(600, channel=21))
    assert len(cs.reports(channel=21)) == 1


def test_newest_reports_per_network_channel(cs):
    for i in range(25):
        cs.store_report(report(i))
        cs.store_report(report(100 + i, network_mac="cc:dd"))
    rows = cs.newest_reports(20)
    assert len(rows) == 40
    assert "rn" not in rows[0]
    assert cs.reports(limit=3)[0]["report_id"] in ("r0", "r100")


def test_seen_new_derived_is_default(cs):
    r = cs.map_seen(NAME, DERIVED, 10.0)
    assert (r["kind"], r["channel"], r["set_at"], r["last_seen"],
            r["version_ts"], r["version_host"]) == ("default", DERIVED, 10.0, 10.0, 10.0, "host-b")
    assert cs.map_rev() == 1


def test_seen_new_other_channel_is_none(cs):
    r = cs.map_seen(NAME, 60, 10.0)
    assert (r["kind"], r["channel"], r["seen_channel"]) == ("none", None, 60)


def test_seen_merge_last_seen_keeps_version(cs):
    cs.map_seen(NAME, DERIVED, 10.0)
    rev = cs.map_rev()
    r = cs.map_seen(NAME, 70, 20.0)
    assert (r["last_seen"], r["seen_channel"], r["version_ts"]) == (20.0, 70, 10.0)
    r = cs.map_seen(NAME, 71, 15.0)
    assert (r["last_seen"], r["seen_channel"]) == (20.0, 70)
    assert cs.map_rev() == rev


def test_seen_none_becomes_default_on_derived(cs):
    cs.map_seen(NAME, 60, 10.0)
    r = cs.map_seen(NAME, DERIVED, 20.0)
    assert (r["kind"], r["channel"]) == ("default", DERIVED)
    assert cs.map_rev() == 2


def test_seen_never_moves_reserved_channel(cs):
    cs.map_row(row(NAME, 70, "reserved", 5.0))
    r = cs.map_seen(NAME, 30, 50.0)
    assert (r["channel"], r["kind"], r["seen_channel"], r["version_ts"]) == (70, "reserved", 30, 5.0)


def test_map_row_newer_replaces_and_bumps(cs):
    assert cs.map_row(row(NAME, 70, "reserved", 5.0, set_at=5.0))
    assert cs.map_rev() == 1
    assert cs.map_row(row(NAME, 71, "reserved", 6.0, owner_host="x"))
    r = cs.get_row(NAME)
    assert (r["channel"], r["owner_host"], r["version_ts"]) == (71, "x", 6.0)
    assert cs.map_rev() == 2


def test_map_row_older_or_equal_keeps(cs):
    cs.map_row(row(NAME, 70, "reserved", 5.0))
    assert not cs.map_row(row(NAME, 71, "reserved", 4.0))
    assert not cs.map_row(row(NAME, 71, "reserved", 5.0, host="host-a"))
    assert cs.get_row(NAME)["channel"] == 70


def test_map_row_tie_broken_by_host(cs):
    cs.map_row(row(NAME, 70, "reserved", 5.0, host="host-a"))
    assert cs.map_row(row(NAME, 71, "reserved", 5.0, host="host-b"))
    assert not cs.map_row(row(NAME, 72, "reserved", 5.0, host="host-a"))
    assert cs.get_row(NAME)["channel"] == 71


def test_map_row_merges_last_seen_without_rev_bump(cs):
    cs.map_row(row(NAME, 70, "reserved", 5.0, last_seen=100.0, seen_channel=70))
    rev = cs.map_rev()
    cs.map_row(row(NAME, 70, "reserved", 6.0, last_seen=50.0, seen_channel=33))
    r = cs.get_row(NAME)
    assert (r["last_seen"], r["seen_channel"], r["version_ts"]) == (100.0, 70, 6.0)
    assert cs.map_rev() == rev


def test_commit_row_and_displace(cs, clock):
    cs.map_row(row("old", 70, "default", 1.0, last_seen=1.0))
    clock.t = 500.0
    rows = cs.commit_row(NAME, 70, displaces="old")
    assert [(r["name"], r["kind"], r["channel"]) for r in rows] == [
        (NAME, "reserved", 70), ("old", "none", None)]
    assert rows[0]["owner_host"] == "host-b"
    assert all(r["version_host"] == "host-b" and r["version_ts"] >= 500.0 for r in rows)
    assert cs.occupied_channels() == {70: [NAME]}


def test_commit_forgets_old_seen_channel_and_later_seen_mismatches(cs, clock):
    cs.map_seen(NAME, 12, 100.0)
    clock.t = 200.0
    cs.commit_row(NAME, 70)
    row = cs.get_row(NAME)
    assert (row["channel"], row["seen_channel"], row["last_seen"]) == (70, None, 200.0)
    assert not any(r["mismatch"] for r in cs.marked_rows())
    cs.map_seen(NAME, 40, 300.0)
    assert [r["mismatch"] for r in cs.marked_rows()] == [True]


def test_clear_and_displace_forget_seen_channel(cs, clock):
    cs.map_seen(NAME, 12, 100.0)
    cs.map_seen("old", 13, 100.0)
    clock.t = 200.0
    cleared = cs.clear_row(NAME)
    assert (cleared["kind"], cleared["seen_channel"], cleared["last_seen"]) == ("none", None, 100.0)
    assert cs.displace("old")["seen_channel"] is None
    assert not any(r["mismatch"] for r in cs.marked_rows())
    cs.map_seen(NAME, 40, 300.0)
    assert {r["name"]: r["mismatch"] for r in cs.marked_rows()}[NAME] is True


def test_seen_on_derived_channel_after_clear_makes_default(cs, clock):
    cs.commit_row(NAME, 70)
    cs.clear_row(NAME)
    cs.map_seen(NAME, 12, clock.t + 5)
    r = cs.get_row(NAME)
    assert (r["kind"], r["channel"]) == ("default", 12)


def test_commit_sets_last_seen_to_now(cs, clock):
    cs.map_seen(NAME, 12, 100.0)
    clock.t = 5000.0
    assert cs.commit_row(NAME, 70)[0]["last_seen"] == 5000.0


def test_new_version_always_newer(cs, clock):
    cs.map_row(row(NAME, 70, "reserved", clock.t + 1000, host="host-z"))
    r = cs.clear_row(NAME)
    assert r["version_ts"] > clock.t + 1000
    assert (r["kind"], r["channel"]) == ("none", None)
    assert cs.get_row(NAME)["kind"] == "none"


def test_clear_row_new_name_and_displace(cs):
    assert cs.displace("ghost")["kind"] == "none"


def test_rev_only_on_channel_or_kind_change(cs):
    cs.commit_row(NAME, 70)
    rev = cs.map_rev()
    cs.commit_row(NAME, 70)
    assert cs.map_rev() == rev
    cs.commit_row(NAME, 71)
    assert cs.map_rev() == rev + 1


def test_conflict_and_mismatch_marking(cs):
    cs.map_row(row("a", 70, "reserved", 1.0))
    cs.map_row(row("b", 70, "default", 1.0))
    cs.map_row(row("c", 71, "reserved", 1.0, seen_channel=40))
    cs.map_row(row("d", None, "none", 1.0, seen_channel=40))
    cs.map_row(row("e", None, "none", 1.0))
    cs.map_row(row("f", 72, "reserved", 1.0, seen_channel=72))
    m = {r["name"]: (r["conflict"], r["mismatch"]) for r in cs.marked_rows()}
    assert m == {"a": (True, False), "b": (True, False), "c": (False, True),
                 "d": (False, True), "e": (False, False), "f": (False, False)}
    assert cs.occupied_channels() == {70: ["a", "b"], 71: ["c"], 72: ["f"]}


def test_injected_clock_drives_time(cs, clock):
    clock.t = 42.0
    assert cs.commit_row(NAME, 70)[0]["set_at"] == 42.0
    cs.store_report(report(1, measured_at=10.0))
    assert cs.reports()[0]["received_at"] == 42.0


def test_no_time_time_call():
    import pathlib
    src = pathlib.Path(__file__).parents[3] / "src/mbtools/registry/channelstore.py"
    code = [l for l in src.read_text().splitlines() if "time.time" in l]
    assert code == ["        clock: Callable[[], float] = time.time,"]


def test_map_row_losing_version_still_raises_last_seen(cs):
    cs.map_row(row(NAME, 70, "reserved", 5.0, last_seen=5.0))
    rev = cs.map_rev()
    assert not cs.map_row(
        row(NAME, 71, "reserved", 4.0, last_seen=9.0, seen_channel=33)
    )
    stored = cs.get_row(NAME)
    assert (stored["channel"], stored["version_ts"]) == (70, 5.0)
    assert (stored["last_seen"], stored["seen_channel"]) == (9.0, 33)
    assert cs.map_rev() == rev
    assert not cs.map_row(row(NAME, 71, "reserved", 4.0, last_seen=8.0, seen_channel=1))
    assert cs.get_row(NAME)["seen_channel"] == 33


def test_group_is_kept_with_the_reservation_and_the_sighting(cs, clock):
    cs.commit_row(NAME, 40, group=180)
    assert cs.get_row(NAME)["radio_group"] == 180
    clock.t += 1
    seen = cs.map_seen(NAME, 40, clock.t, 180)
    assert (seen["seen_channel"], seen["seen_group"]) == (40, 180)
    assert not cs.marked_rows()[0]["mismatch"]


def test_a_sighting_in_another_group_is_a_mismatch(cs, clock):
    cs.commit_row(NAME, 40, group=180)
    cs.map_seen(NAME, 40, clock.t + 1, 10)
    assert cs.marked_rows()[0]["mismatch"]


def test_a_sighting_without_a_group_keeps_it_only_on_the_same_channel(cs, clock):
    cs.map_seen(NAME, 40, clock.t, 180)
    assert cs.map_seen(NAME, 40, clock.t + 1)["seen_group"] == 180
    assert cs.map_seen(NAME, 41, clock.t + 2)["seen_group"] is None


def test_row_from_an_older_registry_has_no_group(cs):
    assert cs.map_row(row(NAME, 40, "reserved", 5.0))
    assert cs.get_row(NAME)["radio_group"] is None


def test_group_columns_are_added_to_an_existing_map(tmp_path):
    path = tmp_path / "devices.db"
    con = sqlite3.connect(path)
    con.execute(
        "CREATE TABLE channel_map (name TEXT PRIMARY KEY, channel INTEGER, "
        "kind TEXT NOT NULL, owner_host TEXT, set_at REAL, last_seen REAL NOT NULL, "
        "seen_channel INTEGER, version_ts REAL NOT NULL, version_host TEXT NOT NULL)"
    )
    con.execute("INSERT INTO channel_map VALUES ('gopiv', 40, 'reserved', 'h', 1, 1, 40, 1, 'h')")
    con.commit()
    con.close()
    store = Store(path)
    kept = ChannelStore(store).get_row("gopiv")
    store.close()
    assert (kept["channel"], kept["radio_group"], kept["seen_group"]) == (40, None, None)
