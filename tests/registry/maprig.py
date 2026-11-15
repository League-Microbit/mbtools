"""A loopback registry with a channel map on a local socket and a remote API."""

from __future__ import annotations

import json
import shutil
import socket
import tempfile

from mapnet import Clock  # noqa: F401
from mbtools.registry.api import RegistryAPIServer
from mbtools.registry.channelmap import ChannelMap
from mbtools.registry.channelops import attach_watch
from mbtools.registry.channelstore import ChannelStore
from mbtools.registry.client import RegistryClient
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
