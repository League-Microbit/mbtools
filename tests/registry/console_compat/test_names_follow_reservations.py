"""names_get, GET /names, names_list and mbrelay connect follow channel-map reservations."""

from __future__ import annotations

import http.client
import json
import shutil
import tempfile

import pytest

from mapnet import Clock
from mbtools.registry.api import RegistryAPIServer
from mbtools.registry.channelmap import ChannelMap
from mbtools.registry.channelstore import ChannelStore
from mbtools.registry.client import RegistryClient
from mbtools.registry.console_compat.names_api import NamesAPI
from mbtools.registry.flash import FlashOp
from mbtools.registry.locks import LockManager
from mbtools.registry.store import Store
from mbtools.relay import cli as relay_cli
from mbtools.relay import naming

ROBOT = "vevov"
OTHER = "gopiv"
MAC = "aa:bb:cc:dd:ee:01"
RESERVED = 71


class Rig:
    def __init__(self, tmp_path) -> None:
        self.dir = tempfile.mkdtemp(prefix="mbregistry-names-")
        self.store = Store(tmp_path / "names.db")
        self.cm = ChannelMap(
            ChannelStore(self.store, clock=Clock(), host="alpha"),
            host="alpha",
            is_owned=lambda n: n in {ROBOT, OTHER},
            network=lambda: MAC,
            channel_range=(70, 73),
            ack_timeout_s=0.3,
        )
        locks = LockManager()
        self.api = RegistryAPIServer(
            socket_path=f"{self.dir}/api.sock", store=self.store, locks=locks,
            flash_op=FlashOp(locks=locks, store=self.store), sweep_interval_s=100.0,
        )
        self.api.channel_map = self.cm
        self.http = NamesAPI(store=self.store, host="127.0.0.1", port=0, channel_map=self.cm)
        self.api.start()
        self.http.start()

    def client(self) -> RegistryClient:
        return RegistryClient(self.api.socket_path)

    def get(self, name: str) -> dict:
        conn = http.client.HTTPConnection("127.0.0.1", self.http.bound_port, timeout=5)
        try:
            conn.request("GET", f"/names/{name}")
            resp = conn.getresponse()
            assert resp.status == 200
            return json.loads(resp.read())
        finally:
            conn.close()

    def reserve(self, name: str, channel: int = RESERVED) -> None:
        claim = self.cm.reserve(name, channel)
        self.cm.commit(claim["claim_id"])

    def close(self) -> None:
        self.http.stop()
        self.api.stop()
        self.store.close()
        shutil.rmtree(self.dir, ignore_errors=True)


@pytest.fixture
def rig(tmp_path):
    r = Rig(tmp_path)
    yield r
    r.close()


def test_reserved_robot_answers_reserved_channel_with_derived_group(rig):
    rig.reserve(ROBOT)
    group = naming.name_to_radio(ROBOT)[1]
    assert rig.get(ROBOT) == {"channel": RESERVED, "group": group, "source": "registry"}
    entry = rig.client().names_get(ROBOT)
    assert (entry["channel"], entry["group"], entry["source"]) == (RESERVED, group, "registry")
    assert rig.store.get_name(ROBOT) is None


def test_reservation_overrides_an_explicit_registry_row(rig):
    rig.client().names_set(ROBOT, 20, 30)
    rig.reserve(ROBOT)
    group = naming.name_to_radio(ROBOT)[1]
    assert rig.get(ROBOT) == {"channel": RESERVED, "group": group, "source": "registry"}
    assert rig.client().names_get(ROBOT)["channel"] == RESERVED
    assert rig.store.get_name(ROBOT).channel == 20


def test_connect_resolution_uses_the_reserved_channel(rig):
    rig.reserve(ROBOT)
    entry = relay_cli.resolve_entry(rig.client(), ROBOT)
    assert entry["channel"] == RESERVED
    assert entry["group"] == naming.name_to_radio(ROBOT)[1]


def test_unreserved_robot_behaves_as_before(rig):
    derived = naming.name_to_radio(ROBOT)
    assert rig.client().names_get(ROBOT) is None
    assert relay_cli.resolve_entry(rig.client(), ROBOT)["source"] == "derived"
    assert rig.get(ROBOT) == {"channel": derived[0], "group": derived[1], "source": "derived"}
    assert rig.store.get_name(ROBOT) is not None
    rig.client().names_set(OTHER, 20, 30)
    assert rig.get(OTHER) == {"channel": 20, "group": 30, "source": "registry"}


@pytest.mark.parametrize("kind", ["default", "none"])
def test_default_and_none_rows_change_nothing(rig, kind):
    derived = naming.name_to_radio(ROBOT)
    seen = derived[0] if kind == "default" else derived[0] + 1
    assert rig.cm.seen(ROBOT, seen, 1.0)["kind"] == kind
    assert rig.get(ROBOT) == {"channel": derived[0], "group": derived[1], "source": "derived"}
    assert rig.client().names_get(ROBOT)["channel"] == derived[0]


def test_clearing_the_row_returns_to_previous_behaviour(rig):
    rig.client().names_set(ROBOT, 20, 30)
    rig.reserve(ROBOT)
    rig.cm.clear(ROBOT)
    assert rig.get(ROBOT) == {"channel": 20, "group": 30, "source": "registry"}
    assert rig.client().names_get(ROBOT)["channel"] == 20


def test_names_list_shows_the_reserved_channel(rig):
    rig.client().names_set(OTHER, 20, 30)
    rig.client().names_set(ROBOT, 25, 35)
    rig.reserve(ROBOT)
    rows = {e["name"]: e for e in rig.client().names_list()}
    assert rows[ROBOT]["channel"] == RESERVED and rows[ROBOT]["source"] == "registry"
    assert rows[OTHER]["channel"] == 20


def test_names_set_and_clear_are_unchanged(rig):
    rig.reserve(ROBOT)
    rig.client().names_set(ROBOT, 22, 33)
    assert rig.store.get_name(ROBOT).channel == 22
    rig.client().names_clear(ROBOT)
    assert rig.store.get_name(ROBOT) is None


def test_reserved_group_is_answered_when_one_was_given(rig):
    claim = rig.cm.reserve(ROBOT, RESERVED, 180)
    rig.cm.commit(claim["claim_id"])
    assert rig.get(ROBOT) == {"channel": RESERVED, "group": 180, "source": "registry"}
