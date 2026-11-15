"""scripts/radio: no IP literals, and the mapdrive.py driver against a loopback registry."""

from __future__ import annotations

import importlib.util
import json
import re
import sys
from pathlib import Path

import pytest

from maprig import MAC, Rig
from mapnet import clock  # noqa: F401

RADIO = Path(__file__).resolve().parents[3] / "scripts" / "radio"
IPV4 = re.compile(r"(?<![\w.])(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})(?![\w.])")


def load(name: str):
    spec = importlib.util.spec_from_file_location(f"radio_{name}", RADIO / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


mapdrive = load("mapdrive")


def test_no_ipv4_literals_outside_loopback():
    offenders = []
    for path in sorted(RADIO.rglob("*")):
        if not path.is_file() or path.suffix not in {".py", ".md", ".json", ".txt", ".yaml", ".yml"}:
            continue
        for n, line in enumerate(path.read_text().splitlines(), 1):
            for m in IPV4.finditer(line):
                if m[1] != "127":
                    offenders.append(f"{path.name}:{n}: {m[0]}")
    assert not offenders, offenders


def test_radiolab_has_no_board_table():
    text = (RADIO / "radiolab.py").read_text()
    assert "BOARDS" not in text and "HOSTS" not in text


@pytest.fixture
def rig(tmp_path, clock):
    r = Rig(tmp_path, clock)
    yield r
    r.close()


@pytest.fixture(params=["local", "remote"])
def via(request, rig):
    if request.param == "local":
        return ["--socket", str(rig.local.socket_path)]
    return ["--host", f"127.0.0.1:{rig.remote.bound_port}"]


def drive(via, *args):
    return mapdrive.main([*via, "--json", *args])


def out(capsys):
    return json.loads(capsys.readouterr().out)


def test_report_scores_reports(via, capsys):
    assert drive(via, "report", "72", "3.5", "40", "1", "60", "--robot", "gopiv",
                 "--relay", "r1", "--network-mac", MAC) == 0
    stored = out(capsys)
    assert stored["channel"] == 72 and stored["loss_pct"] == 3.5
    assert drive(via, "scores", "--network-mac", MAC) == 0
    scores = {s["channel"]: s for s in out(capsys)}
    assert scores[72]["reports"] == 1
    assert drive(via, "reports", "--network-mac", MAC, "--channel", "72") == 0
    assert [r["report_id"] for r in out(capsys)] == [stored["report_id"]]


def test_reserve_commit_list_free_clear(via, capsys):
    assert drive(via, "free") == 0
    free = out(capsys)
    assert free and all(70 <= c <= 73 for c in free)
    assert drive(via, "reserve-commit", "gopiv") == 0
    both = out(capsys)
    assert both["reserve"]["claim_id"] and both["commit"]["name"] == "gopiv"
    assert both["commit"]["channel"] == both["reserve"]["channel"]
    assert drive(via, "list") == 0
    assert [r["name"] for r in out(capsys)] == ["gopiv"]
    assert drive(via, "clear", "gopiv") == 0
    assert out(capsys)["kind"] == "none"


def test_reserve_then_release_and_seen(via, capsys):
    assert drive(via, "reserve", "vevov", "--channel", "71") == 0
    claim = out(capsys)["claim_id"]
    assert drive(via, "release", claim) == 0
    assert out(capsys) == {"released": True}
    assert drive(via, "seen", "vevov", "72") == 0
    assert out(capsys)["seen_channel"] == 72


def test_error_prints_code_and_exits_nonzero(via, capsys):
    assert drive(via, "reserve", "someone-else") == 2
    cap = capsys.readouterr()
    assert "not_owner" in cap.err and cap.out == ""


def test_unavailable_registry_exits_three(tmp_path, capsys):
    assert mapdrive.main(["--socket", str(tmp_path / "none.sock"), "list"]) == 3


def test_plain_output_is_not_json(via, capsys):
    assert mapdrive.main([*via, "free"]) == 0
    assert capsys.readouterr().out.split()[0].isdigit()


def sweep_file(tmp_path):
    rows = [
        {"channel": 72, "tx": "gopiv", "untuned": [], "window_s": 1.5, "rx": {
            "vevov": {"got": 90, "sent": 100, "loss": 0.1, "dupes": 0},
            "vevav": {"got": 100, "sent": 100, "loss": 0.0, "dupes": 0}}},
        {"channel": 73, "tx": "gopiv", "untuned": ["vevav"], "rx": {
            "vevov": {"got": 50, "sent": 100, "loss": 0.5, "dupes": 0},
            "vevav": {"got": 0, "sent": 100, "loss": 1.0, "dupes": 0}}},
    ]
    path = tmp_path / "sweep.json"
    path.write_text(json.dumps(rows))
    return path


def test_import_sweep_submits_one_report_per_channel_per_receiver(via, capsys, tmp_path):
    path = sweep_file(tmp_path)
    assert drive(via, "import-sweep", str(path), "--network-mac", MAC) == 0
    assert out(capsys)["submitted"] == 3
    assert drive(via, "reports", "--network-mac", MAC) == 0
    reports = out(capsys)
    got = {(r["channel"], r["robot"]): r for r in reports}
    assert set(got) == {(72, "vevov"), (72, "vevav"), (73, "vevov")}
    r = got[(72, "vevov")]
    assert r["loss_pct"] == 10.0 and r["polls_sent"] == 100 and r["polls_lost"] == 10
    assert r["relay"] == "gopiv" and r["window_s"] == 1.5
    assert got[(73, "vevov")]["window_s"] == pytest.approx(1.5)
    assert drive(via, "scores", "--network-mac", MAC) == 0
    scores = {s["channel"]: s for s in out(capsys)}
    assert scores[73]["score"] == 50.0


def test_import_sweep_twice_stores_once(via, capsys, tmp_path):
    path = sweep_file(tmp_path)
    for _ in range(2):
        assert drive(via, "import-sweep", str(path), "--network-mac", MAC) == 0
        capsys.readouterr()
    assert drive(via, "reports", "--network-mac", MAC) == 0
    assert len(out(capsys)) == 3


def test_import_sweep_dry_run_submits_nothing(via, capsys, tmp_path):
    path = sweep_file(tmp_path)
    assert drive(via, "import-sweep", str(path), "--dry-run") == 0
    assert len(out(capsys)["reports"]) == 3
    assert drive(via, "reports", "--network-mac", MAC) == 0
    assert out(capsys) == []


class FakeRegistry:
    def __init__(self, *a, **k):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass

    def list(self):
        return [
            {"uid": "aa11", "device_name": "pugit", "host": None, "endpoint": None},
            {"uid": "bb22", "device_name": "vevav", "host": "hodr", "endpoint": "hodr.example:7440"},
            {"uid": "cc33", "device_name": "gitev", "host": "meili", "endpoint": None},
            {"uid": "dd44", "device_name": None, "host": None, "endpoint": None},
        ]


def test_boards_resolve_by_name_through_the_registry(monkeypatch):
    radiolab = load("radiolab")
    monkeypatch.setattr(radiolab, "RegistryClient", FakeRegistry)
    monkeypatch.setattr(radiolab, "_directory", None)
    assert radiolab.directory() == {
        "pugit": ("localhost", 7440, "aa11"),
        "vevav": ("hodr.example", 7440, "bb22"),
        "gitev": ("meili", 7440, "cc33"),
    }
    board = radiolab.Board("vevav")
    assert (board.host, board.uid) == ("hodr.example", "bb22")
    with pytest.raises(LookupError):
        radiolab.Board("togov")


def test_missing_board_is_skipped_with_a_message(monkeypatch, capsys):
    radiolab = load("radiolab")
    monkeypatch.setattr(radiolab, "RegistryClient", FakeRegistry)
    monkeypatch.setattr(radiolab, "_directory", None)
    assert radiolab.open_boards(["togov"]) == {}
    assert "togov: cannot open: not in the registry" in capsys.readouterr().out
