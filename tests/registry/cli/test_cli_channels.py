"""mbregistry map, map check and channels against a real local socket."""

from __future__ import annotations

import json
import shutil
import tempfile
import time

import pytest

from mapnet import report
from mbtools.common import EXIT_ERROR, EXIT_NO_DAEMON, EXIT_OK
from mbtools.registry.api import RegistryAPIServer
from mbtools.registry.channelmap import ChannelMap
from mbtools.registry.channelstore import ChannelStore
from mbtools.registry.cli import main
from mbtools.registry.flash import FlashOp
from mbtools.registry.locks import LockManager
from mbtools.registry.store import Store

MAC = "aa:bb:cc:dd:ee:01"
OWNED = {"vevov", "gopiv", "zuvat"}


@pytest.fixture
def rig(tmp_path):
    d = tempfile.mkdtemp(prefix="mbregistry-cli-chan-")
    store = Store(tmp_path / "chan.db")
    cm = ChannelMap(
        ChannelStore(store, host="alpha"), host="alpha",
        is_owned=lambda n: n in OWNED, network=lambda: MAC,
        channel_range=(70, 73), ack_timeout_s=0.3,
    )
    locks = LockManager()
    srv = RegistryAPIServer(
        socket_path=f"{d}/api.sock", store=store, locks=locks,
        flash_op=FlashOp(locks=locks, store=store), sweep_interval_s=100.0,
    )
    srv.channel_map = cm
    srv.start()
    yield srv, cm
    srv.stop()
    store.close()
    shutil.rmtree(d, ignore_errors=True)


def reserve(cm, name, channel):
    cm.commit(cm.reserve(name, channel)["claim_id"])


COUNTER = iter(range(1, 10_000))


def add_loss(cm, channel, loss, n=1, **kw):
    now = time.time()
    for i in range(n):
        cm.add_report(report(
            next(COUNTER), network_mac=MAC, channel=channel, loss_pct=loss,
            polls_lost=int(30 * loss / 100), measured_at=now - 60 * (i + 1),
            robot=kw.get("robot"), relay="RELAY1", reporter_host="alpha",
        ))


def run(srv, capsys, *argv):
    with pytest.raises(SystemExit) as exc:
        main([*argv, "--socket", str(srv.socket_path)])
    out = capsys.readouterr()
    return exc.value.code, out.out, out.err


def run_json(srv, capsys, *argv):
    code, out, _ = run(srv, capsys, *argv)
    return code, json.loads(out)


@pytest.mark.requires_af_unix
def test_map_table_and_json(rig, capsys):
    srv, cm = rig
    reserve(cm, "vevov", 71)
    cm.seen("gopiv", 40, time.time())
    code, out, _ = run(srv, capsys, "map")
    assert code == EXIT_OK
    assert out.splitlines()[0].split() == ["NAME", "CHANNEL", "GROUP", "KIND", "OWNER", "LAST", "SEEN", "STATUS"]
    assert "vevov" in out and "reserved" in out
    code, rows = run_json(srv, capsys, "map", "--json")
    assert code == EXIT_OK
    assert {r["name"]: r["channel"] for r in rows}["vevov"] == 71
    assert all("conflict" in r and "mismatch" in r for r in rows)


@pytest.mark.requires_af_unix
def test_map_shows_mismatch_marker(rig, capsys):
    srv, cm = rig
    reserve(cm, "vevov", 71)
    cm.seen("vevov", 75, time.time())
    _, out, _ = run(srv, capsys, "map")
    assert "MISMATCH (heard on 75)" in out


@pytest.mark.requires_af_unix
def test_map_check_clean_exits_zero(rig, capsys):
    srv, cm = rig
    reserve(cm, "vevov", 71)
    add_loss(cm, 71, 2.0)
    code, out, _ = run(srv, capsys, "map", "check")
    assert code == EXIT_OK
    assert out.strip() == "channel map ok: no conflicts, mismatches or poor channels"


@pytest.mark.requires_af_unix
def test_map_check_unmeasured_channel_is_not_a_problem(rig, capsys):
    srv, cm = rig
    reserve(cm, "vevov", 71)
    code, _, _ = run(srv, capsys, "map", "check")
    assert code == EXIT_OK


@pytest.mark.requires_af_unix
def test_map_check_flags_a_mismatch(rig, capsys):
    srv, cm = rig
    reserve(cm, "vevov", 71)
    cm.seen("vevov", 75, time.time())
    code, out, _ = run(srv, capsys, "map", "check")
    assert code == EXIT_ERROR
    assert "mismatch: vevov is on channel 71 but was heard on 75" in out


@pytest.mark.requires_af_unix
def test_map_check_flags_a_conflict(rig, capsys):
    srv, cm = rig
    reserve(cm, "vevov", 71)
    cm.store.map_row({
        "name": "gopiv", "channel": 71, "kind": "default", "owner_host": None,
        "set_at": 1.0, "last_seen": 1.0, "seen_channel": 71,
        "version_ts": 1.0, "version_host": "alpha",
    })
    code, out, _ = run(srv, capsys, "map", "check")
    assert code == EXIT_ERROR
    assert "conflict: vevov shares channel 71" in out
    assert "conflict: gopiv shares channel 71" in out


@pytest.mark.requires_af_unix
@pytest.mark.parametrize("loss,expected", [(9.9, EXIT_OK), (10.0, EXIT_ERROR), (40.0, EXIT_ERROR)])
def test_map_check_poor_channel_threshold(rig, capsys, loss, expected):
    srv, cm = rig
    reserve(cm, "vevov", 71)
    add_loss(cm, 71, loss)
    code, out, _ = run(srv, capsys, "map", "check")
    assert code == expected
    if expected:
        assert f"poor channel: vevov is on channel 71, {loss:.1f}% loss" in out


@pytest.mark.requires_af_unix
def test_map_check_json_and_flag_before_subcommand(rig, capsys):
    srv, cm = rig
    reserve(cm, "vevov", 71)
    cm.seen("vevov", 75, time.time())
    code, data = run_json(srv, capsys, "map", "check", "--json")
    assert code == EXIT_ERROR and data["ok"] is False and len(data["problems"]) == 1
    code, data = run_json(srv, capsys, "map", "--json", "check")
    assert data["ok"] is False


@pytest.mark.requires_af_unix
def test_channels_scores_text_and_json(rig, capsys):
    srv, cm = rig
    reserve(cm, "vevov", 71)
    add_loss(cm, 71, 4.0, n=3)
    code, out, _ = run(srv, capsys, "channels")
    assert code == EXIT_OK
    lines = out.splitlines()
    assert lines[0].split() == ["CHANNEL", "LOSS", "REPORTS", "NEWEST", "OCCUPANT"]
    row71 = next(l for l in lines if l.startswith("71"))
    assert row71.split()[:3] == ["71", "4.0%", "3"] and row71.split()[-1] == "vevov"
    row70 = next(l for l in lines if l.startswith("70"))
    assert "unknown" in row70 and "0" in row70.split()
    code, data = run_json(srv, capsys, "channels", "--json")
    by = {s["channel"]: s for s in data}
    assert by[71]["score"] == 4.0 and by[71]["reports"] == 3 and by[71]["occupant"] == "vevov"
    assert by[70]["score"] is None


@pytest.mark.requires_af_unix
def test_channels_reports_filter_limit_and_order(rig, capsys):
    srv, cm = rig
    add_loss(cm, 71, 3.0, n=3, robot="vevov")
    add_loss(cm, 72, 8.0, n=2, robot="gopiv")
    code, data = run_json(srv, capsys, "channels", "--reports", "--json")
    assert len(data) == 5
    times = [r["measured_at"] for r in data]
    assert times == sorted(times, reverse=True)
    _, data = run_json(srv, capsys, "channels", "--reports", "--channel", "72", "--json")
    assert {r["channel"] for r in data} == {72}
    _, data = run_json(srv, capsys, "channels", "--reports", "--limit", "2", "--json")
    assert len(data) == 2
    code, out, _ = run(srv, capsys, "channels", "--reports", "--channel", "72")
    assert out.splitlines()[0].split()[:3] == ["MEASURED", "CHANNEL", "LOSS"]
    assert "gopiv" in out and "RELAY1" in out


@pytest.mark.requires_af_unix
def test_channels_reports_empty(rig, capsys):
    srv, _ = rig
    _, out, _ = run(srv, capsys, "channels", "--reports")
    assert out.strip() == "no reports"


@pytest.mark.parametrize("argv", [["map"], ["map", "check"], ["channels"], ["channels", "--reports"]])
def test_no_daemon_is_a_clear_error(tmp_path, capsys, argv):
    with pytest.raises(SystemExit) as exc:
        main([*argv, "--socket", str(tmp_path / "nope.sock")])
    assert exc.value.code == EXIT_NO_DAEMON
    assert "is the daemon running" in capsys.readouterr().err


@pytest.mark.requires_af_unix
def test_no_map_on_the_daemon_is_a_clear_error(rig, capsys):
    srv, _ = rig
    srv.channel_map = None
    code, _, err = run(srv, capsys, "map")
    assert code != EXIT_OK
    assert err.startswith("mbregistry:")
