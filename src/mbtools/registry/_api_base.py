"""mbtools.registry._api_base — shared per-op JSON dispatch logic for both
the local Unix-socket API server (``api.RegistryAPIServer``) and the
remote TCP control-plane server (``remote_api.RemoteAPIServer``, ticket
006).

Per sprint.md's Architecture and ticket 006's own Description ("Refactor
``api.RegistryAPIServer``'s per-op dispatch methods ... into a shared
base both the existing Unix-socket server and this new TCP server use,
rather than duplicating that logic"), the two servers differ only in
*transport* (``AF_UNIX`` vs ``AF_INET``), *peer-identity extraction*
(``SO_PEERCRED``/``LOCAL_PEERPID`` pid vs. a per-connection session id),
and which extra ops they support (ticket 007's framed binary stream
sub-protocol, ticket 008's remote ``flash`` op) — not in what
``list``/``find``/``lock``/``unlock``/``mark_flashed`` actually do once a
:class:`~mbtools.registry.locks.HolderRef` and a resolved
:class:`~mbtools.registry.store.DeviceRecord` are in hand. This module is
that shared middle: a mixin, :class:`BaseAPIServer`, holding the five ops
plus the ``_write``/``_device_dict``/``_error`` wire-shaping helpers,
parametrized on hooks a concrete subclass supplies:

- :meth:`BaseAPIServer._holder_for_connection`: turn a raw, just-accepted
  connection into this session's lock-holder identity. ``api.py`` reads
  the kernel-verified peer pid (``SO_PEERCRED``/``LOCAL_PEERPID``) and
  wraps it in a local :class:`~mbtools.registry.locks.HolderRef`;
  ``remote_api.py`` mints a random session id and tags it with the
  connecting client's source IP (see that module's own docstring for why
  that was chosen over a client-declared display host).
- :meth:`BaseAPIServer._list_visible_devices` /
  :meth:`BaseAPIServer._device_visible`: which rows this server's
  ``list``/``find`` (and, through :meth:`_resolve_visible`,
  ``lock``/``unlock``/``mark_flashed`` too) may see. ``api.py`` doesn't
  override either — every device, local or remote-owned, exactly as
  before this ticket (the local Unix socket is this registry's own
  operator-facing view of the whole fleet, not just what it physically
  owns). ``remote_api.py`` overrides both to scope a remote client to
  this registry's own (``host IS NULL``) devices only (ticket 006
  acceptance criterion #3) — a remote client resolving a name this
  registry doesn't own gets ``not_found``, exactly as if the device
  didn't exist here; this API never forwards a request to a third host
  (sprint.md Decision 8).

A plain mixin, not an ``abc.ABC`` — every hook already has a sensible
default (see above) except :meth:`_holder_for_connection`, which raises
:class:`NotImplementedError` loudly enough to catch in any real test if a
subclass forgets it, without forcing an ABC + each subclass's own
unrelated base-class needs into an awkward MRO.

Neither ``_op_flash`` (ticket 008: remote flash, with its own
retry/mass-erase semantics `api.RegistryAPIServer` and later
`remote_api.RemoteAPIServer` need in different shapes) nor ``send_hex``
(ticket 008, remote-only hex staging) live here — both are explicitly
out of ticket 006's scope (see that ticket's own Description) and both
change for reasons independent of the five ops this module does own.

**The framed binary stream sub-protocol (sprint 003 ticket 007;
relocated here sprint 008 ticket 004)**: ``_op_stream_precheck``/
``_handle_stream`` originally lived solely in ``remote_api.py`` (the
sub-protocol itself, :mod:`mbtools.registry.stream_frame`, and the
serial-open call, :func:`mbtools.serial.connect.open_no_reboot`, were
already transport-agnostic — only the server loop driving them was tied
to one subclass). Ticket 004 moved both methods here, mechanics
unchanged, so ``api.py`` (the local Unix/Windows-pipe socket) can
dispatch ``stream`` into the same shared implementation
``remote_api.py`` already used, exactly as this module's other five ops
already work. A concrete subclass supplies ``_serial_factory``/
``_stream_baud``/``_stream_settle``/``_break_duration`` (see the
class-level attributes below) — both ``api.py`` and ``remote_api.py``
set all four, unconditionally, in their own ``__init__``.

**Why ``mbtools.serial.connect`` is imported lazily, inside
:meth:`BaseAPIServer._handle_stream`, rather than at module scope**:
``serial.connect`` imports ``registry.client``, which imports
``registry.api`` (for ``DEFAULT_SOCKET_PATH``) — and ``registry.api``
imports *this* module for :class:`BaseAPIServer`. A module-scope import
here would complete that cycle the moment anything imports ``api.py``
(``ImportError: cannot import name 'BaseAPIServer' from partially
initialized module``). Deferring the import into the one method that
actually needs it avoids the cycle the same way ``registry.identity``'s
own local ``from mbtools.registry import claims`` import does.
"""

from __future__ import annotations

import contextlib
import json
import logging
import socket
import threading
import time
from dataclasses import asdict
from typing import Any, Callable

from mbtools.common import (
    CODE_AMBIGUOUS_NAME,
    CODE_INTERNAL_ERROR,
    CODE_INVALID_REQUEST,
    CODE_LOCKED,
    CODE_NOT_FOUND,
    CODE_NOT_LOCKED,
)
from mbtools.registry import channelops
from mbtools.registry.channelmap import ChannelMap
from mbtools.registry.eventbus import EventBus
from mbtools.registry.locks import (
    KIND_FLASH,
    KIND_RELAY,
    KIND_SERIAL,
    LOCK_KINDS,
    HolderRef,
    LockHeldError,
    LockManager,
    LockStatus,
)
from mbtools.registry.store import (
    STATE_DISCONNECTED,
    AmbiguousNameError,
    DeviceRecord,
    Entry,
    Store,
)
from mbtools.registry.virtual import VirtualBoards, is_virtual
from mbtools.registry.stream_frame import (
    FRAME_BREAK,
    FRAME_CLOSE,
    FRAME_DATA,
    FRAME_SET_DTR,
    FRAME_SET_RTS,
    FrameError,
    encode_frame,
    read_frame,
)

# mbtools.serial.connect (ConnectError/open_no_reboot, needed only by
# _handle_stream below) is deliberately NOT imported at module scope --
# see this module's own docstring, "Why mbtools.serial.connect is
# imported lazily" note, for the circular-import reason.

try:  # pyserial is a declared dependency, but keep this importable without
    # a real port available (mirrors serial.connect's own optional import;
    # relocated here from remote_api.py, ticket 004).
    import serial as _pyserial  # type: ignore
except Exception:  # pragma: no cover
    _pyserial = None  # type: ignore

__all__ = ["BaseAPIServer", "EVENT_DEVICE_REMOVED", "EVENT_PEER_REMOVED"]

logger = logging.getLogger(__name__)

#: Sentinel ``_dispatch_line`` return value (both ``api.py`` and
#: ``remote_api.py``) for a successfully-accepted ``watch`` -- distinct
#: from ``None`` (every ordinary op) and from a real ``DeviceRecord`` (a
#: successfully-accepted ``stream``), so the caller (``_handle_connection``)
#: can tell the three apart and hand the connection to the right handler.
#: Relocated here from ``remote_api.py`` (ticket 004) so both concrete
#: subclasses share the one sentinel instead of each minting its own.
_WATCH = object()

#: Sprint 010 ticket 002's own two new local-``EventBus`` event types,
#: fired by :meth:`BaseAPIServer._op_rescan` for every row
#: :meth:`~mbtools.registry.store.Store.purge` actually removes.
#: Deliberately distinct from ``registry.peering``'s ``EVENT_*``
#: constants (``EVENT_ATTACH``/``EVENT_DETACH``/...): those are wire
#: events a ``PeerDiscovery`` PUB socket may also replicate to other
#: hosts, while these two are published only on this host's own local
#: ``self._eventbus`` -- never over that cross-host PUB channel (see
#: sprint.md's Design Rationale, "purge-removal events are published
#: only on the local EventBus").
EVENT_DEVICE_REMOVED = "device_removed"
EVENT_PEER_REMOVED = "peer_removed"

#: How often an open stream re-checks that its board is still attached on
#: the same port (:meth:`BaseAPIServer._stream_still_valid`).
_STREAM_ATTACH_CHECK_S = 1.0


#: Seconds allowed to connect to, and handshake with, a registered
#: board's endpoint (``lock``/``stream``/``send_hex`` acks).
_ENDPOINT_HANDSHAKE_TIMEOUT_S = 10.0
#: Seconds one read of a registered board's ``flash`` output may block.
_ENDPOINT_FLASH_READ_TIMEOUT_S = 600.0


class _EndpointError(Exception):
    """A registered board's endpoint was unreachable, hung up, or spoke
    nonsense (as opposed to answering ``{"ok": false, ...}``, which is
    relayed verbatim)."""


class _EndpointConn:
    """One JSON-lines connection to a registered board's endpoint.

    ``buf`` holds any bytes read past the last newline -- after a
    ``stream`` ack those are already raw stream bytes and must be
    forwarded to the client, never dropped.
    """

    def __init__(self, sock: socket.socket) -> None:
        self.sock = sock
        self.buf = b""

    @classmethod
    def dial(cls, endpoint: tuple[str, int]) -> "_EndpointConn":
        try:
            sock = socket.create_connection(
                endpoint, timeout=_ENDPOINT_HANDSHAKE_TIMEOUT_S
            )
        except OSError as exc:
            raise _EndpointError(
                f"cannot reach the board's endpoint {endpoint[0]}:{endpoint[1]}: {exc}"
            ) from exc
        return cls(sock)

    def send(self, req: dict[str, Any]) -> None:
        try:
            self.sock.sendall((json.dumps(req) + "\n").encode("utf-8"))
        except OSError as exc:
            raise _EndpointError(f"board endpoint write failed: {exc}") from exc

    def read(self) -> dict[str, Any]:
        """Read one JSON line (blocking per the socket's timeout)."""
        while b"\n" not in self.buf:
            try:
                chunk = self.sock.recv(65536)
            except OSError as exc:
                raise _EndpointError(f"board endpoint read failed: {exc}") from exc
            if not chunk:
                raise _EndpointError("board endpoint closed the connection")
            self.buf += chunk
        line, _, self.buf = self.buf.partition(b"\n")
        try:
            msg = json.loads(line)
        except json.JSONDecodeError as exc:
            raise _EndpointError("board endpoint sent a malformed line") from exc
        if not isinstance(msg, dict):
            raise _EndpointError("board endpoint sent a non-object line")
        return msg

    def call(self, req: dict[str, Any]) -> dict[str, Any]:
        self.send(req)
        return self.read()

    def close(self) -> None:
        with contextlib.suppress(OSError):
            self.sock.close()


def _entry_dict(entry: Entry) -> dict[str, Any]:
    """Wire-shape one ``name_registry`` :class:`~mbtools.registry.store.Entry`
    for a ``names_get``/``names_set``/``names_list`` response -- every
    dataclass field, ``conflict``/``channel_conflict`` as plain lists
    (JSON has no tuple type).
    """
    return {
        "name": entry.name,
        "channel": entry.channel,
        "group": entry.group,
        "source": entry.source,
        "updated": entry.updated,
        "conflict": list(entry.conflict),
        "channel_conflict": list(entry.channel_conflict),
    }


def _error(code: str, message: str, **extra: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {"ok": False, "code": code, "error": message}
    payload.update(extra)
    return payload


def _holder_wire_dict(status: LockStatus) -> dict[str, Any]:
    """Wire-shape a lock's current holder for a ``locked`` response's
    ``holder`` field.

    Local holder: the ``{"kind", "pid"}`` shape from before this ticket,
    plus (sprint 008, ticket 002) ``label``/``since`` — every existing
    Unix-socket caller/test predates :class:`HolderRef` and asserts the
    original 2-key shape (ticket 006 acceptance criterion #1: zero
    observable behavior change for any existing Unix-socket caller), so
    the two new keys are strictly additive, exactly like ``origin``/
    ``host`` below. Remote holder: an additive superset (ticket 006
    acceptance criterion #8) — ``pid`` stays present (``None``, since "a
    PID means nothing across hosts") and ``origin``/``host`` are added,
    never replacing or renaming the local shape's two keys.

    ``label`` is ``None`` (never omitted -- ticket 002 acceptance
    criterion #2 allows either "absent" or "null"; this module always
    includes the key) when the lock was acquired with no label. ``since``
    is always the real acquisition timestamp once a lock exists — there
    is no "unset" case for a resolved :class:`LockStatus`.
    """
    wire: dict[str, Any] = {
        "kind": status.kind,
        "pid": status.pid,
        "label": status.label,
        "since": status.since,
    }
    if status.holder.origin == "remote":
        wire["origin"] = status.holder.origin
        wire["host"] = status.holder.host
    return wire


class BaseAPIServer:
    """Mixin: the five JSON ops both ``api.RegistryAPIServer`` and
    ``remote_api.RemoteAPIServer`` share, plus their wire-shaping
    helpers.

    Expects a concrete subclass to already have set ``self._store``
    (:class:`~mbtools.registry.store.Store`), ``self._locks``
    (:class:`~mbtools.registry.locks.LockManager`), and ``self._lock`` (a
    ``threading.RLock``, possibly shared with a
    :class:`~mbtools.registry.daemon.Daemon` — see
    ``api.RegistryAPIServer``'s own docstring) before any op method below
    is called. This mixin never constructs any of the three itself,
    mirroring the "don't construct a second ``LockManager``" contract
    every other module in this package already follows.
    """

    _store: Store
    _locks: LockManager
    # A threading.RLock, typed loosely here (this mixin never annotates
    # it directly — every op below just does ``with self._lock:``).

    #: Fired (outside ``self._lock``, after a successful write) by
    #: ``_op_names_set``/``_op_names_clear`` -- sprint 004 ticket 005's
    #: replication wiring. ``None`` by default (every pre-ticket-005
    #: subclass, and any subclass that never opts in, is unaffected); a
    #: concrete subclass that wants ``name_registry`` writes replicated
    #: sets these per-instance in its own ``__init__`` (see
    #: ``api.RegistryAPIServer``'s own docstring for why this mirrors
    #: ``Daemon``/``LockManager`` owning their own callbacks rather than
    #: ``Store`` owning one itself).
    _name_set_callback: "Callable[[Entry], None] | None" = None
    _name_clear_callback: "Callable[[str], None] | None" = None

    #: Sprint 010, ticket 002: :meth:`_op_rescan`'s own two optional
    #: trigger hooks -- "force an immediate poll" / "ask every reachable
    #: peer to resync", fired once purge/event-publish complete. Mirrors
    #: :attr:`_name_set_callback`/:attr:`_name_clear_callback`'s exact
    #: "assembly module wires two otherwise-decoupled modules together"
    #: convention (sprint.md's Design Rationale) rather than a new import
    #: from this module into ``daemon.py``/``peering.py``. ``None`` by
    #: default (every pre-ticket-010-002 subclass, and any subclass that
    #: never opts in, is unaffected) -- a concrete subclass that wants
    #: rescan to actually trigger a poll/peer-resync sets these
    #: per-instance in its own ``__init__`` (``api.RegistryAPIServer``'s/
    #: ``api_windows.WindowsPipeAPIServer``'s own ``poll_callback``/
    #: ``peer_resync_callback`` constructor parameters; ``cli.
    #: assemble_registry`` wires ``daemon.run_once``/``peer_discovery.
    #: resync_reachable_peers``).
    _poll_callback: "Callable[[], None] | None" = None
    _peer_resync_callback: "Callable[[], None] | None" = None

    #: Sprint 008 ticket 001: the always-present event fan-out ``watch``
    #: subscribes to (see :meth:`_op_watch`/:meth:`_handle_watch`). Every
    #: concrete subclass constructs one (``api.RegistryAPIServer``/
    #: ``remote_api.RemoteAPIServer``'s own ``eventbus`` constructor
    #: parameter, defaulting to a private instance of its own when
    #: omitted, mirroring this mixin's existing ``lock``-parameter
    #: convention) -- no default here, since unlike
    #: ``_name_set_callback``/``_name_clear_callback`` (optional
    #: replication hooks that are fine to leave unwired), ``watch`` has
    #: nothing to dispatch into without a real bus.
    _eventbus: EventBus

    #: Sprint 003 ticket 007's stream sub-protocol configuration knobs,
    #: relocated here (ticket 004) with the methods that read them -- how
    #: :meth:`_handle_stream` opens and resets the local port for a
    #: ``stream`` session. No class-level numeric default (unlike most of
    #: this mixin's other per-instance knobs) because the real defaults
    #: live in ``mbtools.serial.connect``, which cannot be imported at
    #: this module's own scope (see the module docstring's "Why
    #: mbtools.serial.connect is imported lazily" note) -- mirrors
    #: :attr:`_eventbus`'s existing "no default, every concrete subclass
    #: sets it" convention instead. Both ``api.RegistryAPIServer`` and
    #: ``remote_api.RemoteAPIServer`` set all four, unconditionally, in
    #: their own ``__init__`` from their own constructor parameters
    #: (test-only escape hatches -- a test passes a callable returning
    #: ``mbtools.testing.fakes.FakeSerial`` and ``stream_settle_s=0`` to
    #: skip the real-hardware settle delay), resolving ``serial.connect``'s
    #: real ``BAUD_RATE``/``OPEN_SETTLE``/``BREAK_DURATION`` themselves
    #: (each also via its own lazy, function-local import, for the same
    #: circular-import reason) whenever a caller omits the corresponding
    #: parameter.
    _serial_factory: "Callable[..., Any] | None" = None

    #: Registered virtual boards (nezsim sprint 015 ticket 001): the live
    #: registration table, set only by the local socket server
    #: (``api.RegistryAPIServer``); ``None`` on the remote TCP server,
    #: which never sees a virtual row (``_device_visible``).
    _virtual: "VirtualBoards | None" = None
    #: thread id -> the endpoint connection :meth:`_op_stream_precheck`
    #: opened for a virtual-board ``stream``, picked up by
    #: :meth:`_handle_stream` on the same connection-handler thread.
    _virtual_streams: "dict[int, _EndpointConn]"
    _stream_baud: int
    _stream_settle: float
    _break_duration: float

    # -- hooks a concrete subclass provides -------------------------------

    def _holder_for_connection(self, conn: Any) -> HolderRef:
        """Turn a just-accepted connection into this session's
        :class:`HolderRef`. Must be overridden — see the module
        docstring."""
        raise NotImplementedError

    def _list_visible_devices(self) -> list[DeviceRecord]:
        """Every device this server's ``list`` may return.

        Default: every device (``api.RegistryAPIServer``'s pre-ticket-006
        behavior, unchanged). Override to scope a remote client's view.
        """
        return self._store.list_devices()

    def _device_visible(self, record: DeviceRecord) -> bool:
        """Is ``record`` in scope for this server's
        ``find``/``lock``/``unlock``/``mark_flashed``?

        Default: always (unchanged local behavior). Override to scope a
        remote client's view.
        """
        return True

    # -- wire-shaping helpers ----------------------------------------------

    @staticmethod
    def _write(wfile: Any, message: dict[str, Any]) -> None:
        wfile.write(json.dumps(message))
        wfile.write("\n")
        wfile.flush()

    def _device_dict(self, record: DeviceRecord) -> dict[str, Any]:
        """A device record, with its current lock status (kind + pid)
        folded in — ``list``/``get``/``find``'s acceptance criterion, so
        a STATE column never needs a second round-trip. Callers hold
        ``self._lock`` already.

        ``record.host is None`` (a locally-owned device): ``lock_kind``/
        ``lock_pid`` come from a live :meth:`LockManager.status` call, as
        before this ticket. ``record.host is not None`` (peer-owned, per
        sprint.md Decision 3): there is no live call to make for a device
        this registry doesn't own, so ``lock_kind``/``lock_pid`` stay
        ``None`` (``registry.render``, ticket 010, reads the record's own
        ``remote_lock_kind``/``remote_lock_display`` cache columns for
        that case instead — already present via ``asdict(record)``
        below). Two more fields are folded in for a remote-owned row,
        looked up from ``store``'s ``peer`` table by ``record.host``:
        ``endpoint`` (``host:remote_api_port``, what ticket 011/012/013's
        remote-client code needs to know where to connect — ``None`` for
        a local row) and ``peer_reachable`` (``store.PeerRecord.reachable``,
        what ``registry.render``'s "peer unreachable" rendering keys off
        — ``True`` for a local row, since there is no peer link to lose;
        ``False`` if ``host`` names a peer this store has no ``peer`` row
        for at all, treated the same as "known unreachable" since
        reachability can't be confirmed either way).

        ``lock_label``/``lock_since`` (sprint 008, ticket 002) fold in
        the same way ``lock_kind``/``lock_pid`` do — a live
        :class:`~mbtools.registry.locks.LockStatus` lookup for a local
        row, ``None`` for a peer-owned one (per that ticket's Design
        Rationale Decision 2, a peer-owned row's label/since text rides
        inside the existing ``remote_lock_display`` string instead —
        never a separate structured field for a remote row).
        """
        d = asdict(record)
        if record.host is None:
            holder = self._locks.status(record.uid)
            d["lock_kind"] = holder.kind if holder is not None else None
            d["lock_pid"] = holder.pid if holder is not None else None
            d["lock_label"] = holder.label if holder is not None else None
            d["lock_since"] = holder.since if holder is not None else None
            d["endpoint"] = None
            d["peer_reachable"] = True
        else:
            d["lock_kind"] = None
            d["lock_pid"] = None
            d["lock_label"] = None
            d["lock_since"] = None
            peer = self._store.get_peer(record.host)
            d["endpoint"] = peer.endpoint if peer is not None else None
            d["peer_reachable"] = peer.reachable if peer is not None else False
        # Additive (nezsim sprint 015 ticket 001): true only for a
        # registered virtual board.
        d["simulated"] = is_virtual(record)
        return d

    def _resolve_visible(
        self, token: str
    ) -> tuple[DeviceRecord | None, dict[str, Any] | None]:
        """Resolve ``token`` via ``store.find``, applying this server's
        visibility scope (:meth:`_device_visible`) and translating a
        :class:`~mbtools.registry.store.AmbiguousNameError` into a wire
        error — ticket 001 deliberately left that translation undone
        ("no ``CODE_*`` constant was added in this ticket since nothing
        yet calls ``find()`` from the API layer with error-code
        translation"); this ticket, ``find()``'s first real API-layer
        caller, is where it was always meant to land.

        Returns ``(record, None)`` on success, or ``(None, error_dict)``
        — every caller below returns ``error_dict`` directly on the
        second case.
        """
        try:
            record = self._store.find(token)
        except AmbiguousNameError as exc:
            return None, _error(CODE_AMBIGUOUS_NAME, str(exc), hosts=list(exc.hosts))
        if record is None or not self._device_visible(record):
            return None, _error(CODE_NOT_FOUND, f"no such device: {token!r}")
        return record, None

    @staticmethod
    def _detached_error(record: DeviceRecord) -> dict[str, Any] | None:
        """``not_found`` for a locally-owned device that is no longer
        attached. Its row keeps its last port, and that port may now
        belong to a different board, so a lock, stream or flash on it
        must never fall through to the port path. ``None`` when the
        device is attached, or owned by a peer (the owning host makes its
        own check).
        """
        if record.host is None and record.state == STATE_DISCONNECTED:
            return _error(
                CODE_NOT_FOUND,
                f"{record.uid} is not attached (last seen on {record.port or '?'})",
            )
        return None

    def _stream_still_valid(self, uid: str, port: str) -> bool:
        """Is ``uid`` still attached on ``port``? Checked periodically by
        an open stream so a detached board's session closes instead of
        carrying whatever board is plugged into that port next."""
        with self._lock:
            record = self._store.get(uid)
        return (
            record is not None
            and record.state != STATE_DISCONNECTED
            and record.port == port
        )

    # -- shared ops ----------------------------------------------------------

    def _op_list(self) -> dict[str, Any]:
        with self._lock:
            devices = [self._device_dict(r) for r in self._list_visible_devices()]
        return {"ok": True, "devices": devices}

    def _op_find(self, req: dict[str, Any]) -> dict[str, Any]:
        token = req.get("uid") or req.get("token")
        if not token:
            return _error(CODE_INVALID_REQUEST, "'get'/'find' requires 'uid'")
        with self._lock:
            record, err = self._resolve_visible(str(token))
            if err is not None:
                return err
            assert record is not None
            return {"ok": True, "device": self._device_dict(record)}

    def _op_watch(self) -> dict[str, Any]:
        """``watch()`` (sprint 008 ticket 001): the request/ack half only
        -- no precondition to check (unlike ``lock``/``unlock``, every
        connection may watch), so this always succeeds. A concrete
        subclass's dispatch writes this response, then hands the
        connection to :meth:`_handle_watch` instead of returning to read
        further request lines, exactly the way ``remote_api
        .RemoteAPIServer``'s ``stream`` op already switches a connection
        out of ordinary request/response dispatch (see that module's own
        "Protocol synchronization note").
        """
        return {"ok": True}

    def _handle_watch(self, wfile: Any) -> None:
        """``watch``'s data half: subscribe to :attr:`_eventbus` and
        write every event it produces to ``wfile``, one JSON line each,
        until the connection breaks or is closed from the other end.

        Change-only, per the stakeholder decision recorded in
        sprint.md's Open Questions -- no snapshot is sent on subscribe,
        only events published *after* this call subscribes (``list`` is
        this protocol's own point-in-time snapshot call; a client that
        wants both calls ``list`` first, then ``watch``, per
        ``docs/design/robot-console-integration.md`` §3.1's own two-step
        sequence).

        Always unsubscribes in a ``finally``, whether this method exits
        because writing to ``wfile`` failed (the client disconnected) or
        because of some other I/O error -- an ``EventBus`` subscriber
        that a broken connection never explicitly removes is exactly the
        "leaked queue" this ticket's acceptance criteria rule out.
        """
        q = self._eventbus.subscribe()
        try:
            while True:
                event = q.get()
                self._write(wfile, event)
        except (OSError, ConnectionError):
            pass
        finally:
            self._eventbus.unsubscribe(q)

    def _op_lock(
        self, req: dict[str, Any], holder: HolderRef, acquired_uids: set[str]
    ) -> dict[str, Any]:
        token = req.get("uid")
        kind = req.get("kind")
        if not token or not kind:
            return _error(CODE_INVALID_REQUEST, "'lock' requires 'uid' and 'kind'")
        if kind not in LOCK_KINDS:
            return _error(CODE_INVALID_REQUEST, f"unknown lock kind {kind!r}")
        # Sprint 008, ticket 002: an optional, display-only label -- never
        # used for holder identity/matching (see LockManager.acquire's own
        # docstring). Omitting it behaves exactly as before this ticket.
        label = req.get("label")
        with self._lock:
            record, err = self._resolve_visible(str(token))
            if err is not None:
                return err
            assert record is not None
            detached = self._detached_error(record)
            if detached is not None:
                return detached
            try:
                self._locks.acquire(record.uid, kind, holder, label=label)
            except LockHeldError as exc:
                return _error(
                    CODE_LOCKED,
                    str(exc),
                    holder=_holder_wire_dict(exc.holder),
                )
            acquired_uids.add(record.uid)
            return {"ok": True}

    def _op_unlock(
        self, req: dict[str, Any], holder: HolderRef, acquired_uids: set[str]
    ) -> dict[str, Any]:
        token = req.get("uid")
        if not token:
            return _error(CODE_INVALID_REQUEST, "'unlock' requires 'uid'")
        with self._lock:
            record, err = self._resolve_visible(str(token))
            if err is not None:
                return err
            assert record is not None
            released = self._locks.release(record.uid, holder)
            acquired_uids.discard(record.uid)
            return {"ok": True, "released": released}

    def _op_mark_flashed(self, req: dict[str, Any], holder: HolderRef) -> dict[str, Any]:
        token = req.get("uid")
        if not token:
            return _error(CODE_INVALID_REQUEST, "'mark_flashed' requires 'uid'")
        with self._lock:
            record, err = self._resolve_visible(str(token))
            if err is not None:
                return err
            assert record is not None
            uid = record.uid
            status = self._locks.status(uid)
            if status is None or status.kind != KIND_FLASH or status.holder != holder:
                return _error(
                    CODE_NOT_LOCKED,
                    f"{uid}: mark_flashed requires a flash-kind lock held by "
                    "this connection (call 'lock' first)",
                )
            self._store.increment_flash_count(uid)
            return {"ok": True}

    def _op_rescan(self, req: dict[str, Any]) -> dict[str, Any]:
        """``rescan([dry_run])`` (sprint 010, ticket 002): the local-only
        purge of demonstrably-stale device/peer rows -- gone local
        devices, every row owned by a currently-unreachable peer, and a
        reachable peer's stale ``disconnected`` mirror -- followed by an
        immediate re-scan so anything actually still alive reappears
        right away. See sprint.md's Architecture (Steps 3-6) for the
        full design this method implements; not dispatched by
        ``remote_api.RemoteAPIServer`` (that class's own ``_dispatch_line``
        simply never adds the branch, the same precedent ``force_unlock``
        already sets for a local-socket-only op -- see this module's own
        docstring).

        Candidates come from :meth:`~mbtools.registry.store.Store.
        candidates_for_purge` (read-only). ``store`` itself has no notion
        of locks (see that module's own docstring), so excluding a
        currently-locked candidate uid is this op's own job, done before
        :meth:`~mbtools.registry.store.Store.purge` is ever called -- an
        excluded uid is never passed to ``purge`` and is reported back in
        the response's ``skipped_locked`` list instead.

        ``dry_run`` (default ``False``) reports the same candidate/skip
        sets a real call would act on, without calling ``purge``,
        publishing any event, or firing either trigger callback below.

        A real (non-``dry_run``) call: purges the locked-filtered uid/host
        sets, then publishes one ``device_removed``/``peer_removed`` event
        per row :meth:`~mbtools.registry.store.Store.purge` actually
        removed (a uid/host asked for but left alone by ``purge``'s own
        mid-reattach/reconnect race check is never published, since
        nothing actually changed for it) on :attr:`_eventbus` -- looked up
        via ``getattr(self, "_eventbus", None)`` rather than a direct
        attribute read, since ``WindowsPipeAPIServer`` never sets one
        (eventbus support was deliberately scoped out of the Windows pipe
        transport -- see ``api_windows``'s own module docstring); a
        subclass without one simply never publishes, rather than raising
        ``AttributeError``. Every event's payload follows
        ``daemon_event_payload``'s existing "uid + whatever changed"
        shape: ``{"uid": ..., "host": ...}`` for a device (the device's
        own ``host`` -- ``None`` for a locally-owned row, the owning
        peer's hostname otherwise -- captured *before* ``purge`` deletes
        the row, since there is nothing left to look up afterwards), and
        ``{"host": ...}`` for a peer. Published only on this local bus,
        never over ``PeerDiscovery``'s cross-host PUB socket -- see this
        module's own ``EVENT_DEVICE_REMOVED``/``EVENT_PEER_REMOVED``
        comment and sprint.md's Design Rationale.

        Finally, unless ``dry_run``, :attr:`_poll_callback` and
        :attr:`_peer_resync_callback` are each called exactly once, if not
        ``None`` -- both fired outside ``self._lock``, mirroring
        :meth:`_op_names_set`'s own "the shared lock only guards the short
        bookkeeping" note: a full poll cycle/peer-resync dispatch is not
        sqlite bookkeeping and must not hold up every other connection's
        ``list``/``lock``/... while it runs.
        """
        dry_run = bool(req.get("dry_run", False))
        with self._lock:
            candidates = self._store.candidates_for_purge()
            locked_uids = sorted(
                uid for uid in candidates.device_uids if self._locks.status(uid) is not None
            )
            locked = set(locked_uids)
            device_uids = [uid for uid in candidates.device_uids if uid not in locked]
            peer_hosts = list(candidates.unreachable_peers)

            if dry_run:
                return {
                    "ok": True,
                    "removed": {"devices": device_uids, "peers": peer_hosts},
                    "skipped_locked": locked_uids,
                    "dry_run": True,
                }

            # Captured before purge() deletes these rows -- there is
            # nothing left to look up afterwards (see this method's own
            # docstring).
            host_by_uid: dict[str, str | None] = {}
            for uid in device_uids:
                record = self._store.get(uid)
                if record is not None:
                    host_by_uid[uid] = record.host

            result = self._store.purge(device_uids, peer_hosts)

        eventbus = getattr(self, "_eventbus", None)
        if eventbus is not None:
            for uid in result.removed_device_uids:
                eventbus.publish(
                    {"type": EVENT_DEVICE_REMOVED, "uid": uid, "host": host_by_uid.get(uid)}
                )
            for host in result.removed_peer_hosts:
                eventbus.publish({"type": EVENT_PEER_REMOVED, "host": host})

        if self._poll_callback is not None:
            self._poll_callback()
        if self._peer_resync_callback is not None:
            self._peer_resync_callback()

        return {
            "ok": True,
            "removed": {
                "devices": list(result.removed_device_uids),
                "peers": list(result.removed_peer_hosts),
            },
            "skipped_locked": locked_uids,
            "dry_run": False,
        }

    # -- name-registry ops (sprint 004, ticket 005) -----------------------
    #
    # ``name_registry`` rows are not device rows -- no uid, no lock, no
    # per-connection visibility scope (every peer converges on the same
    # fleet-wide table, ticket 002/SUC-004) -- so these four skip
    # ``_resolve_visible`` entirely, unlike every op above. Not wired into
    # ``remote_api.RemoteAPIServer``'s dispatch by this ticket: the one
    # caller that exists so far (``mbrelay``'s CLI, ticket 005) always
    # resolves a name against its own *local* registry connection -- the
    # replicated copy ticket 002 already keeps converged -- never a peer's
    # ``remote_api``, so there is no caller yet to justify that surface.
    # A future ticket adding one extends ``BaseAPIServer`` (these four
    # methods) into ``remote_api.py``'s own dispatch, not a re-port.

    def _op_names_get(self, req: dict[str, Any]) -> dict[str, Any]:
        """``names_get(name)``: the non-creating lookup
        (:meth:`~mbtools.registry.store.Store.get_name`) -- ``entry`` is
        ``null`` (not an error) when ``name`` has no row yet, so a caller
        that wants "is this name registered at all" (``mbrelay connect``'s
        own distinct-error requirement, SUC-001) can tell that apart from
        a real protocol failure.
        """
        name = req.get("name")
        if not name:
            return _error(CODE_INVALID_REQUEST, "'names_get' requires 'name'")
        with self._lock:
            try:
                entry = self._store.get_name(str(name))
            except ValueError as exc:
                return _error(CODE_INVALID_REQUEST, str(exc))
            return {"ok": True, "entry": self._reserved_entry(str(name), entry)}

    def _reserved_entry(self, name: str, entry: Entry | None) -> dict[str, Any] | None:
        link = self.channel_map.reserved_link(name) if self.channel_map is not None else None
        if link is None:
            return _entry_dict(entry) if entry is not None else None
        channel, group, set_at = link
        base = _entry_dict(entry) if entry is not None else {
            "name": name, "updated": set_at, "conflict": [], "channel_conflict": [],
        }
        base.update(channel=channel, group=group, source="registry")
        return base

    def _op_names_set(self, req: dict[str, Any]) -> dict[str, Any]:
        """``names_set(name, channel, group)``: explicit assignment
        (:meth:`~mbtools.registry.store.Store.set`), then -- once the
        local write has committed -- :attr:`_name_set_callback`, if this
        server was given one, publishes it for replication (ticket 002's
        ``PeerDiscovery.publish_name_set``, wired by ``registry.cli``'s
        assembly). Fired outside ``self._lock`` (mirrors ``_op_flash``'s
        own "the shared lock only guards the short bookkeeping" note) --
        a ZMQ publish is not sqlite bookkeeping and must not hold up
        every other connection's ``list``/``lock``/... while it runs.
        """
        name = req.get("name")
        channel = req.get("channel")
        group = req.get("group")
        if not name or channel is None or group is None:
            return _error(
                CODE_INVALID_REQUEST, "'names_set' requires 'name', 'channel', 'group'"
            )
        with self._lock:
            try:
                entry = self._store.set(str(name), int(channel), int(group))
            except (ValueError, TypeError) as exc:
                return _error(CODE_INVALID_REQUEST, str(exc))
        if self._name_set_callback is not None:
            self._name_set_callback(entry)
        return {"ok": True, "entry": _entry_dict(entry)}

    def _op_names_clear(self, req: dict[str, Any]) -> dict[str, Any]:
        """``names_clear(name)``: drop the row
        (:meth:`~mbtools.registry.store.Store.clear`), then publish the
        clear for replication the same way :meth:`_op_names_set` does --
        see that method's own docstring.
        """
        name = req.get("name")
        if not name:
            return _error(CODE_INVALID_REQUEST, "'names_clear' requires 'name'")
        with self._lock:
            try:
                self._store.clear(str(name))
            except ValueError as exc:
                return _error(CODE_INVALID_REQUEST, str(exc))
        if self._name_clear_callback is not None:
            self._name_clear_callback(str(name))
        return {"ok": True}

    def _op_names_list(self, req: dict[str, Any]) -> dict[str, Any]:
        """``names_list()``: every row
        (:meth:`~mbtools.registry.store.Store.listing`), each annotated
        with its own ``conflict``/``channel_conflict`` names -- for
        ``mbrelay names list``'s operator-facing view.
        """
        with self._lock:
            entries = self._store.listing()
        out = [self._reserved_entry(e.name, e) for e in entries]
        if self.channel_map is not None:
            known = {e.name for e in entries}
            for row in self.channel_map.store.map_rows():
                if row["name"] not in known:
                    extra = self._reserved_entry(row["name"], None)
                    if extra is not None and extra["source"] == "registry":
                        out.append(extra)
        return {"ok": True, "entries": out}

    channel_map: "ChannelMap | None" = None

    def _op_channel(self, op: str, req: dict[str, Any]) -> dict[str, Any]:
        return channelops.handle(self.channel_map, op, req)

    # -- stream sub-protocol (sprint 003 ticket 007; relocated here
    # sprint 008 ticket 004 -- see the module docstring's "The framed
    # binary stream sub-protocol" note) ----------------------------------

    def _op_stream_precheck(
        self, req: dict[str, Any], holder: HolderRef
    ) -> tuple[dict[str, Any], DeviceRecord | None]:
        """``stream(uid)``: the JSON-op half only -- resolve ``uid``,
        confirm *this connection's own* :class:`HolderRef` already holds
        a ``serial``- or ``relay``-kind lock on it (the same "this
        connection's own holder, not merely some holder" check
        ``api.RegistryAPIServer._op_flash``/``remote_api.RemoteAPIServer.
        _op_flash`` make for their own ``flash``-kind precondition), and
        confirm the device has a known port to open. Returns
        ``(resp, record)`` -- ``record`` is ``None`` on any failure, or
        the resolved :class:`~mbtools.registry.store.DeviceRecord` on
        success, for the caller (``_handle_connection``) to hand to
        :meth:`_handle_stream`.

        ``relay``-kind was added by ticket 011's real-hardware pass (see
        that ticket's own Implementation Notes and
        ``docs/design/registry-api.md``'s "Stream sub-protocol" section
        for the full story): ``flash``/``debug``-kind locks are
        deliberately still excluded, since neither of those has any
        legitimate reason to open a raw byte stream.

        Held under ``self._lock`` for exactly this bookkeeping, same as
        every other op above -- opening the port itself happens later, in
        :meth:`_handle_stream`, deliberately outside any lock (this
        module's "serial port I/O never happens while holding the shared
        lock" rule, ported unchanged from ``remote_api.py``).
        """
        token = req.get("uid")
        if not token:
            return _error(CODE_INVALID_REQUEST, "'stream' requires 'uid'"), None
        with self._lock:
            record, err = self._resolve_visible(str(token))
            if err is not None:
                return err, None
            assert record is not None
            status = self._locks.status(record.uid)
            if (
                status is None
                or status.kind not in (KIND_SERIAL, KIND_RELAY)
                or status.holder != holder
            ):
                return (
                    _error(
                        CODE_NOT_LOCKED,
                        f"{record.uid}: stream requires a serial- or relay-kind "
                        "lock held by this connection (call 'lock' first)",
                    ),
                    None,
                )
            if not record.port:
                return (
                    _error(CODE_INVALID_REQUEST, f"{record.uid} has no known port to open"),
                    None,
                )
            detached = self._detached_error(record)
            if detached is not None:
                return detached, None
            lock_kind = status.kind
        if is_virtual(record):
            # Dial the board's endpoint before acking, so an endpoint
            # refusal reaches the client as the response to ``stream``.
            return self._virtual_stream_open(record, lock_kind)
        return {"ok": True}, record

    # -- registered virtual boards: routing (nezsim sprint 015 ticket 001) --

    def _virtual_endpoint(self, record: DeviceRecord) -> tuple[str, int] | None:
        """The endpoint a registered board is served from, or ``None`` if
        the registration is gone."""
        if self._virtual is None:
            return None
        reg = self._virtual.by_uid(record.uid)
        return reg.endpoint if reg is not None else None

    def _virtual_stream_open(
        self, record: DeviceRecord, lock_kind: str
    ) -> tuple[dict[str, Any], DeviceRecord | None]:
        """Dial a virtual board's endpoint and perform ``lock`` then
        ``stream`` there. On success the open connection is parked in
        ``_virtual_streams`` (keyed by this thread) for
        :meth:`_handle_stream`; an endpoint ``{"ok": false}`` ack is
        returned to the client verbatim.
        """
        endpoint = self._virtual_endpoint(record)
        if endpoint is None:
            return (
                _error(CODE_NOT_FOUND, f"{record.uid} is not registered any more"),
                None,
            )
        ep: _EndpointConn | None = None
        try:
            ep = _EndpointConn.dial(endpoint)
            ack = ep.call({"op": "lock", "uid": record.uid, "kind": lock_kind})
            if not ack.get("ok"):
                ep.close()
                return ack, None
            ack = ep.call({"op": "stream", "uid": record.uid})
            if not ack.get("ok"):
                ep.close()
                return ack, None
        except _EndpointError as exc:
            if ep is not None:
                ep.close()
            return _error(CODE_INTERNAL_ERROR, str(exc)), None
        ep.sock.settimeout(None)
        self._virtual_streams[threading.get_ident()] = ep
        return {"ok": True}, record

    def _handle_virtual_stream(
        self,
        conn: socket.socket,
        holder: HolderRef,
        acquired_uids: set[str],
        record: DeviceRecord,
        ep: _EndpointConn,
    ) -> None:
        """Splice raw bytes between the client and a virtual board's
        endpoint until either side closes. Frames are not parsed. Always
        releases the stream lock afterwards, like the hardware path."""
        uid = record.uid

        def _pump_endpoint_to_client() -> None:
            try:
                if ep.buf:
                    conn.sendall(ep.buf)
                    ep.buf = b""
                while True:
                    data = ep.sock.recv(65536)
                    if not data:
                        break
                    conn.sendall(data)
            except OSError:
                pass
            finally:
                # Unblock the client->endpoint loop below.
                with contextlib.suppress(OSError):
                    conn.shutdown(socket.SHUT_RDWR)

        reader = threading.Thread(
            target=_pump_endpoint_to_client, name=f"vstream-{uid}", daemon=True
        )
        reader.start()
        try:
            while True:
                data = conn.recv(65536)
                if not data:
                    break
                ep.sock.sendall(data)
        except (ConnectionError, OSError):
            pass
        finally:
            with contextlib.suppress(OSError):
                ep.sock.shutdown(socket.SHUT_RDWR)
            reader.join(timeout=2.0)
            ep.close()
            with self._lock:
                self._locks.release(uid, holder)
            acquired_uids.discard(uid)

    def _handle_stream(
        self,
        conn: socket.socket,
        holder: HolderRef,
        acquired_uids: set[str],
        record: DeviceRecord,
    ) -> None:
        """Run the binary data+control sub-protocol
        (:mod:`mbtools.registry.stream_frame`) for a ``stream`` session
        already accepted by :meth:`_op_stream_precheck`, until ``CLOSE``,
        a malformed frame, or the connection ends.

        Opens the local port with DTR/RTS held low (no reboot), via
        :func:`mbtools.serial.connect.open_no_reboot` -- reused, not
        duplicated -- and, deliberately, entirely outside ``self._lock``
        (the port I/O this method and its reader thread do must never
        happen while holding the shared store/locks lock). A background
        thread mirrors ``serial.connect.interact``'s own reader-thread
        pattern, pumping whatever the port produces back to the client as
        ``DATA`` frames; this method's own loop reads frames from the
        client and applies them (``DATA`` -> port write, ``BREAK`` -> a
        real serial break, ``SET_DTR``/``SET_RTS`` -> the corresponding
        line). On any exit path -- ``CLOSE``, a malformed frame, a port
        failure, or the connection simply going away (including a
        different connection's ``force_unlock`` shutting this one down
        from the server side, sprint 008 ticket 003/004) -- the port is
        closed and ``record.uid``'s lock is released exactly once, the
        same "always release on session end" guarantee
        ``serial.connect.Session.close`` gives a local session.

        ``conn`` is a real ``socket.socket`` either concrete subclass's
        connection handling already accepted -- ``AF_UNIX`` (``api.py``)
        or ``AF_INET`` (``remote_api.py``); nothing below is
        transport-specific.
        """
        # Lazy import -- see the module docstring's "Why
        # mbtools.serial.connect is imported lazily" note; by the time
        # this method actually runs (a real stream session), the whole
        # module graph has long since finished loading, so this import
        # is a cheap sys.modules lookup, not a real re-import.
        from mbtools.serial.connect import ConnectError, open_no_reboot

        if is_virtual(record):
            ep = self._virtual_streams.pop(threading.get_ident(), None)
            if ep is None:  # pragma: no cover - precheck always parks one
                with self._lock:
                    self._locks.release(record.uid, holder)
                acquired_uids.discard(record.uid)
                return
            self._handle_virtual_stream(conn, holder, acquired_uids, record, ep)
            return

        uid = record.uid
        port = record.port
        assert port  # _op_stream_precheck already confirmed this

        factory = self._serial_factory
        if factory is None:
            if _pyserial is None:  # pragma: no cover - pyserial is a dependency
                logger.error(
                    "_api_base: pyserial is not installed; cannot stream %s", uid
                )
                with self._lock:
                    self._locks.release(uid, holder)
                acquired_uids.discard(uid)
                return
            factory = _pyserial.Serial

        try:
            ser = open_no_reboot(factory, port, self._stream_baud, self._stream_settle)
        except ConnectError:
            logger.exception(
                "_api_base: could not open %s for stream %s", port, uid
            )
            with self._lock:
                self._locks.release(uid, holder)
            acquired_uids.discard(uid)
            return

        stop = threading.Event()

        def _pump_port_to_client() -> None:
            next_check = time.monotonic() + _STREAM_ATTACH_CHECK_S
            while not stop.is_set():
                if time.monotonic() >= next_check:
                    next_check = time.monotonic() + _STREAM_ATTACH_CHECK_S
                    if not self._stream_still_valid(uid, port):
                        logger.warning(
                            "_api_base: %s detached from %s; closing its stream",
                            uid,
                            port,
                        )
                        stop.set()
                        with contextlib.suppress(OSError):
                            conn.shutdown(socket.SHUT_RDWR)
                        break
                try:
                    data = ser.read(max(1, ser.in_waiting))
                except Exception:
                    break  # port went away -- the main loop will notice too
                if data:
                    try:
                        conn.sendall(encode_frame(FRAME_DATA, data))
                    except OSError:
                        break

        reader = threading.Thread(
            target=_pump_port_to_client, name=f"stream-{uid}", daemon=True
        )
        reader.start()

        def _read_exact(n: int) -> bytes:
            chunks: list[bytes] = []
            remaining = n
            while remaining > 0:
                chunk = conn.recv(remaining)
                if not chunk:
                    break
                chunks.append(chunk)
                remaining -= len(chunk)
            return b"".join(chunks)

        try:
            while True:
                try:
                    frame = read_frame(_read_exact)
                except FrameError as exc:
                    logger.warning(
                        "_api_base: malformed frame on stream %s (%s); closing", uid, exc
                    )
                    break
                if frame is None:
                    break  # clean EOF -- a plain connection drop
                frame_type, payload = frame
                if frame_type == FRAME_DATA:
                    try:
                        ser.write(payload)
                    except Exception:
                        logger.exception(
                            "_api_base: write to %s failed on stream %s", port, uid
                        )
                        break
                elif frame_type == FRAME_BREAK:
                    try:
                        ser.send_break(self._break_duration)
                    except Exception:
                        logger.exception(
                            "_api_base: BREAK on %s failed on stream %s", port, uid
                        )
                        break
                elif frame_type == FRAME_SET_DTR:
                    if payload:
                        ser.dtr = bool(payload[0])
                elif frame_type == FRAME_SET_RTS:
                    if payload:
                        ser.rts = bool(payload[0])
                elif frame_type == FRAME_CLOSE:
                    break
                else:
                    logger.warning(
                        "_api_base: unknown frame type %#x on stream %s; closing",
                        frame_type,
                        uid,
                    )
                    break
        except (ConnectionError, OSError):
            pass
        finally:
            stop.set()
            reader.join(timeout=2.0)
            with contextlib.suppress(Exception):
                ser.close()
            with self._lock:
                self._locks.release(uid, holder)
            acquired_uids.discard(uid)
