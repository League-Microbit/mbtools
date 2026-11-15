"""docs/design/channel-map.md: every JSON example is run against a live registry."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from maprig import MAC, Rig
from mapnet import Clock, Node, clock, nodes  # noqa: F401
from mbtools.registry import netident, render
from mbtools.registry.channelmap import ChannelMap
from mbtools.registry.channelstore import ChannelStore
from mbtools.registry.client import CHANNEL_MAP_CODES
from mbtools.registry.channelops import CHANNEL_OPS
from mbtools.registry.store import Store

ROOT = Path(__file__).resolve().parents[3]
DOC = ROOT / "docs" / "design" / "channel-map.md"
BLOCK = re.compile(r"```(\w+) ([^\n]+)\n(.*?)```", re.S)

SEQUENCE = [
    "report_loss", "err_invalid", "report_assoc", "scores", "reports", "free",
    "reserve", "commit", "list", "err_held", "reserve_named", "err_claimed",
    "release_named", "err_not_owner", "err_range", "release",
    "err_unknown_claim", "reserve_for_expiry", "err_expired", "clear",
    "err_no_map",
]
ID_KEYS = ("claim_id", "report_id")


def blocks() -> list[tuple[str, list[str], dict]]:
    out = []
    for lang, info, body in BLOCK.findall(DOC.read_text()):
        tokens = info.split()
        value = json.loads(body) if lang in ("json",) and tokens[0] in (
            "request", "answer", "peer", "snapshot", "txt", "event"
        ) else body
        out.append((tokens[0], tokens[1:], value))
    return out


def by_kind(kind: str) -> dict[str, tuple[list[str], object]]:
    return {t[0]: (t[1:], v) for k, t, v in blocks() if k == kind}


def same_shape(doc, actual, path="$"):
    if doc is None or actual is None:
        return
    if isinstance(doc, bool) or isinstance(actual, bool):
        assert isinstance(doc, bool) and isinstance(actual, bool), path
    elif isinstance(doc, (int, float)):
        assert isinstance(actual, (int, float)), f"{path}: {doc!r} vs {actual!r}"
    elif isinstance(doc, dict):
        assert isinstance(actual, dict), path
        assert set(doc) == set(actual), f"{path}: keys {sorted(doc)} vs {sorted(actual)}"
        for key in doc:
            same_shape(doc[key], actual[key], f"{path}.{key}")
    elif isinstance(doc, list):
        assert isinstance(actual, list), path
        if actual:
            for i, item in enumerate(doc):
                same_shape(item, actual[min(i, len(actual) - 1)], f"{path}[{i}]")
    else:
        assert type(doc) is type(actual), f"{path}: {doc!r} vs {actual!r}"


def substitute(value, mapping):
    if isinstance(value, str):
        return mapping.get(value, value)
    if isinstance(value, dict):
        return {k: substitute(v, mapping) for k, v in value.items()}
    if isinstance(value, list):
        return [substitute(v, mapping) for v in value]
    return value


def learn(doc, actual, mapping):
    if isinstance(doc, dict) and isinstance(actual, dict):
        for key, value in doc.items():
            if key in ID_KEYS and isinstance(value, str) and isinstance(actual.get(key), str):
                mapping[value] = actual[key]
            elif key in actual:
                learn(value, actual[key], mapping)
    elif isinstance(doc, list) and isinstance(actual, list):
        for d, a in zip(doc, actual):
            learn(d, a, mapping)


@pytest.fixture(autouse=True)
def no_wifi_label(monkeypatch):
    monkeypatch.setattr(netident, "wifi_label", lambda *a, **k: None)


@pytest.fixture
def rig(tmp_path, clock):
    r = Rig(tmp_path, clock, channel_range=(11, 83))
    yield r
    r.close()


def test_every_operation_and_error_code_is_documented():
    requests = by_kind("request")
    ops = {v["op"] for _, v in requests.values()}
    assert CHANNEL_OPS <= ops
    text = DOC.read_text()
    for code in CHANNEL_MAP_CODES | {"invalid_request", "unauthorized"}:
        assert f"`{code}`" in text, code
    assert set(SEQUENCE) <= set(requests)
    assert {i for i in requests if i not in SEQUENCE} == {"watch"}
    for ident in requests:
        assert ident in by_kind("answer"), ident


@pytest.mark.parametrize("transport", ["local", "remote"])
def test_documented_requests_get_documented_answers(rig, clock, transport):
    requests, answers = by_kind("request"), by_kind("answer")
    events = by_kind("event")
    watcher = rig.raw(transport)
    assert watcher.request(requests["watch"][1]) == answers["watch"][1]
    conn = rig.raw(transport)
    mapping: dict[str, str] = {}
    for ident in SEQUENCE:
        flags, request = requests[ident]
        doc_answer = answers[ident][1]
        for flag in flags:
            if flag.startswith("advance="):
                clock.t += float(flag.split("=")[1])
        if "nomap" in flags:
            rig.local.channel_map = rig.remote.channel_map = None
        actual = conn.request(substitute(request, mapping))
        assert actual["ok"] == doc_answer["ok"], (ident, actual)
        if not doc_answer["ok"]:
            assert actual["code"] == doc_answer["code"], (ident, actual)
            if "holder" in doc_answer:
                assert actual["holder"] == doc_answer["holder"], ident
        same_shape(doc_answer, actual, ident)
        learn(doc_answer, actual, mapping)
        if ident in ("release", "release_named"):
            assert actual["released"] == doc_answer["released"], ident
    first = watcher.recv()
    same_shape(events["watch_event"][1], first, "watch_event")
    assert first["type"] == "map_row" and first["name"] == "gopiv"
    watcher.close()
    conn.close()


def make_map(tmp_path, clock, host, sent, owned=("gopiv", "vevov")):
    cm = ChannelMap(
        ChannelStore(Store(tmp_path / f"{host}.db"), clock=clock, host=host),
        host=host, is_owned=lambda n: n in owned, network=lambda: MAC,
        channel_range=(11, 83), ack_timeout_s=0.2,
        publisher=lambda t, p: sent.append({"type": t, "host": host, **p}),
        reachable_map_peers=lambda: ["beta"],
    )
    return cm


def demo(tmp_path, clock):
    sent: list[dict] = []
    alpha = make_map(tmp_path, clock, "alpha", sent)
    base = alpha.publisher

    def publish(t, p):
        base(t, p)
        if t == "map_claim":
            alpha.handle_event("beta", {"type": "map_ack", "claim_id": p["claim_id"]})

    alpha.publisher = publish
    report = {
        "report_id": "0b7a3c5f1d2e4a68b9c0d1e2f3a4b5c6", "network_mac": MAC,
        "network_label": None, "channel": 63, "loss_pct": 2.5, "polls_sent": 120,
        "polls_lost": 3, "window_s": 300.0, "robot": "gopiv", "relay": "pugit",
        "reporter_host": "alpha", "measured_at": clock.t,
    }
    alpha.add_report(report)
    alpha.seen("gopiv", 12, clock.t - 1)
    granted = alpha.reserve("gopiv", 63)
    alpha.commit(granted["claim_id"])
    alpha.seen("gopiv", 12, clock.t + 1)
    granted = alpha.reserve("vevov", 64)
    alpha.release(granted["claim_id"])
    return alpha, sent, report


def test_peer_messages(tmp_path, clock):
    alpha, sent, report = demo(tmp_path, clock)
    docs = by_kind("peer")
    seen = {}
    for event in sent:
        seen.setdefault(event["type"], event)

    beta_sent: list[dict] = []
    beta = make_map(tmp_path, clock, "beta", beta_sent)
    claim = {"type": "map_claim", "claim_id": "c1", "name": "vevov", "channel": 70,
             "claimed_at": clock.t, "displaces": None}
    beta.handle_event("alpha", claim)
    beta.store.commit_row("gopiv", 63)
    beta.handle_event("alpha", {**claim, "claim_id": "c2", "channel": 63})
    seen["map_ack"], seen["map_nack"] = beta_sent[0], beta_sent[1]
    assert seen["map_nack"]["reason"] == "held" and seen["map_nack"]["holder"] == "gopiv"
    for kind in ("channel_report", "map_seen", "map_claim", "map_ack", "map_nack",
                 "map_release", "map_row"):
        same_shape(docs[kind][1], seen[kind], kind)
        assert docs[kind][1]["type"] == kind
    assert set(docs) == {"channel_report", "map_seen", "map_claim", "map_ack",
                         "map_nack", "map_release", "map_row"}
    snapshot = by_kind("snapshot")["map_snapshot"][1]
    same_shape(snapshot, alpha.snapshot_payload(), "snapshot")


def test_txt_record(nodes, clock):
    node = nodes("alpha", is_owned=lambda n: True, network=lambda: MAC)
    node.cm.store.commit_row("gopiv", 63)
    node.cm.notify_changed()
    txt = node.peering._map_txt()
    doc = by_kind("txt")["txt_record"][1]
    assert set(doc) == set(txt)
    assert all(isinstance(v, str) for v in txt.values())
    assert txt["map"] == "1" and txt["ch.gopiv"] == "63"


def test_cli_samples(tmp_path, clock):
    alpha, _, _ = demo(tmp_path, clock)
    now = clock.t + 7201
    samples = {k: v[1] for k, v in by_kind("cli").items() if v}
    rows = alpha.store.marked_rows()
    assert samples["map"].rstrip("\n") == render.render_map(rows, now=now)
    assert samples["check"].strip().splitlines() == [
        p for p in render.map_problems(rows, alpha.scores()) if p.startswith("mismatch")
    ]
    scores = render.render_scores(alpha.scores(), now=now).splitlines()
    for line in samples["scores"].rstrip("\n").splitlines():
        assert line in scores, line
    assert samples["reports"].rstrip("\n") == render.render_reports(
        alpha.store.reports(), now=now
    )


def test_document_has_no_ip_addresses():
    text = DOC.read_text()
    allowed = ("127.", "192.0.2.", "198.51.100.", "203.0.113.")
    found = [
        m[0] for m in re.finditer(r"(?<![\w.])\d{1,3}(?:\.\d{1,3}){3}(?![\w.])", text)
        if not m[0].startswith(allowed)
    ]
    assert not found, found


def test_other_documents_point_at_the_reference():
    for name in ("registry-api.md", "robot-console-integration.md"):
        assert "channel-map.md" in (ROOT / "docs" / "design" / name).read_text(), name
