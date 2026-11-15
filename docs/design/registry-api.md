# `mbregistry` API — wire protocol

Implemented by `mbtools.registry.api.RegistryAPIServer` (sprint 001, ticket 008)
over a local Unix socket, and, since sprint 003 ticket 006, by
`mbtools.registry.remote_api.RemoteAPIServer` over TCP for the same
`list`/`find`/`lock`/`unlock`/`mark_flashed` ops (see "Remote TCP control
plane" below) — the two share one dispatch implementation
(`mbtools.registry._api_base.BaseAPIServer`), which also now includes a
`stream` op (sprint 003, ticket 007; relocated into this shared base,
and dispatched by both transports, sprint 008 ticket 004) that switches
the connection into a separate binary framed sub-protocol
(`mbtools.registry.stream_frame`) for serial data and out-of-band
control — see "`stream`" below. Local-socket-only as of sprint 004
ticket 005, four name-registry ops (`names_get`/`names_set`/
`names_clear`/`names_list` — see "Name-registry ops" below) that are not
device ops at all; also local-socket-only, sprint 008 ticket 003's
`force_unlock` and sprint 010 ticket 002's `rescan` (see "`rescan`"
below) — unlike `force_unlock`, `rescan` *is* shared in
`_api_base.BaseAPIServer` (so both the Unix socket and the Windows named
pipe get it), it just isn't dispatched by `remote_api.RemoteAPIServer`.
Since sprint 005 ticket 003,
`mbtools.registry.api_windows.WindowsPipeAPIServer` is a third server
sharing that same dispatch implementation, over a Windows named pipe
instead of a Unix socket — the local-socket transport's Windows
counterpart, not a fourth independent protocol (see "Windows named-pipe
transport" below). Written down here — not only in code — per
sprint.md's Open Question #1: this becomes a de facto contract sprint
002's client tools (`mbdeploy`, `mbserial`, and sprint 004's `mbrelay`)
must speak. Except where noted, everything below describes the local
Unix socket; "Remote TCP control plane" and "Windows named-pipe
transport" cover only where those transports differ.

## Transport

A Unix domain socket (`AF_UNIX`, `SOCK_STREAM`), default path
`/run/mbregistry/api.sock` (`mbtools.registry.api.DEFAULT_SOCKET_PATH`; tests
override it to a short `tmp_path`-style directory — `AF_UNIX` socket paths are
limited to ~104-108 bytes, shorter than pytest's own default `tmp_path`
nesting, so tests use their own short temp dir).

One socket connection is one client session. A client may send any number of
requests over one connection before closing it. Closing the connection (or
the process dying without closing it) releases every lock that connection's
peer PID holds — see "Locking and connection lifetime" below.

## Framing

Newline-delimited JSON, one JSON object per line, UTF-8. Every non-streaming
request gets exactly one JSON response line. `flash` is the one exception —
see below.

## Requests

Every request is a JSON object with an `"op"` field:

| op | fields | description |
|---|---|---|
| `list` | — | every device, including `disconnected` ones |
| `get` / `find` | `uid` | resolve a device by uid, short_uid, or device_name (`store.find`'s precedence) — `get` and `find` are aliases for the same op |
| `lock` | `uid`, `kind` | acquire an exclusive lock of `kind` (`serial`/`relay`/`flash`/`debug`) on the device, tied to this connection's peer PID |
| `unlock` | `uid` | release this connection's own lock on the device (a no-op, not an error, if this connection doesn't hold it) |
| `force_unlock` | `uid` | sprint 008, ticket 003: **local Unix socket only** (never dispatched on the remote TCP port) — drop the device's lock regardless of who holds it, and close the holder's own connection so its blocked read observes EOF; see "`force_unlock`" below |
| `rescan` | `dry_run` (optional, default `false`) | sprint 010, ticket 002: **local Unix socket / Windows pipe only** (never dispatched on the remote TCP port) — purge gone/unreachable-peer cruft, then force an immediate USB poll and peer resync; see "`rescan`" below |
| `flash` | `uid`, `hex_path` | flash `hex_path` to the device — requires a `flash`-kind lock already held by this same connection (call `lock` first) |
| `mark_flashed` | `uid` | bookkeeping only: record that `uid` was flashed *outside* this op (sprint 002's `mbdeploy`, which flashes locally by running pyocd directly rather than through `flash`) — same `flash`-kind-lock-held-by-this-connection precondition as `flash`, no pyocd invocation |
| `names_get` | `name` | sprint 004, ticket 005: the name registry's row for `name`, or `entry: null` (not an error) if it has none yet — the non-creating lookup |
| `names_set` | `name`, `channel`, `group` | explicit assignment, `source: "registry"` — overwrites any existing row |
| `names_clear` | `name` | drop `name`'s row, if any (not an error if it has none) |
| `names_list` | — | every `name_registry` row, each annotated with its own `conflict`/`channel_conflict` names |
| `register_board` | `name`, `endpoint`, `role`, `serial`, `simulated` | nezsim sprint 015, ticket 001: **local Unix socket only** (never the remote TCP port, never the Windows pipe) — register a *simulated* board served from an endpoint you provide; the connection is the board's lifetime handle; see "`register_board`" below |
| `watch` | — | sprint 008, ticket 001: no precondition — after `{"ok": true}`, the connection receives one JSON line per subsequent event (change-only, no snapshot) until it closes; see "`watch`" below |

`uid` accepts any of uid / short_uid / device_name for every device op
that takes one, since all of them resolve through `store.find`. The four
`names_*` ops are not device ops — they take a `name` (a micro:bit name,
`mbtools.relay.naming.validate`'d), not a `uid`, and are not scoped by
`lock`/visibility at all (`name_registry` rows are fleet-wide, converged
across every peer — see "Name-registry ops" below).

## Responses

Every non-streaming response is one of:

```jsonc
{"ok": true, ...op-specific fields...}
{"ok": false, "code": "<CODE>", "error": "<human-readable message>", ...extra...}
```

`code` is one of the stable constants in `mbtools.common`:

| code | meaning |
|---|---|
| `not_found` | no device matches the given uid/short_uid/device_name (or, on the remote TCP API, the device exists in this registry's cache but is peer-owned — see "Remote TCP control plane" below) |
| `locked` | `lock` failed — device already held by someone else. The response also carries a `"holder"` object — see "Lock holder wire shape" below |
| `not_locked` | `flash` or `mark_flashed` was requested without this connection already holding a `flash`-kind lock on that device; or `stream` (sprint 003 ticket 007; both transports since sprint 008 ticket 004) was requested without this connection already holding a `serial`- or `relay`-kind lock on that device |
| `invalid_request` | malformed JSON, missing/bad fields, or an unknown `op` |
| `internal_error` | reserved for an unexpected server-side failure (not raised by normal dispatch paths as of this ticket) |
| `ambiguous_name` | sprint 003, ticket 006: a bare device-name token (no `@host` suffix) matches devices on more than one host — `store.find`'s `AmbiguousNameError` (ticket 001), translated here since `list`/`find`/`lock`/`unlock`/`mark_flashed` (both the local Unix API and the remote TCP API — they share one dispatch implementation, `registry._api_base`) are `store.find`'s first real API-layer callers. The response also carries `"hosts": [...]` (`null` for the local/`NULL` host), for a client to build a `name@host` suggestion from. |
| `name_in_use` | nezsim sprint 015, ticket 001, `register_board`: a live registered board already holds that name (case-insensitive) |
| `name_reserved` | nezsim sprint 015, ticket 001, `register_board`: the name matches the real-robot pattern (`mbtools.relay.naming` CVCVC rule, case-insensitive after the firmware's trim/lowercase), so a simulator can never be mistaken for a physical robot |
| `unauthorized` | sprint 003, ticket 006, remote TCP API only: `--auth-token`/`$MBREGISTRY_TOKEN` is configured and this connection's first message didn't carry a matching token |

### Lock holder wire shape

```jsonc
// a local holder, unlabeled (kind/pid unchanged since sprint 001; label/
// since added sprint 008, ticket 002):
"holder": {"kind": "flash", "pid": 4821, "label": null, "since": 1732400000.0}
// a local holder with an operator-supplied label:
"holder": {"kind": "flash", "pid": 4821, "label": "alice-laptop", "since": 1732400000.0}
// a remote (session-tied) holder (sprint 003, ticket 006) -- an additive
// superset, never a breaking change to the local shape above:
"holder": {"kind": "flash", "pid": null, "label": null, "since": 1732400000.0,
           "origin": "remote", "host": "loki"}
```

Since sprint 003 (ticket 002), a device's lock can be held by either a
local (PID-tied) or a remote (session-tied) client — the local Unix API
and the remote TCP API share one `LockManager` table (Decision 2), so a
`locked` response on *either* API can name a holder of *either* origin.
A remote holder adds `origin`/`host` and reports `pid: null` ("a PID
means nothing across hosts") — a client that only ever checked
`holder.kind`/`holder.pid` keeps working unmodified; only a client that
wants to show "locked by loki" instead of "locked by pid 4821" needs to
look at the new keys.

**`label`/`since`** (sprint 008, ticket 002): an optional, display-only
label supplied on `lock` (see below), and the timestamp that acquisition
happened, both added to *every* holder's wire shape regardless of
origin — additive to whatever shape existed before this ticket (the
local holder's shape grew from 2 keys to 4; the remote holder's from 4
to 6). `label` is `null` when the caller omitted it on `lock`; `since`
is always a real timestamp once a lock exists — there is no "unset"
case for a resolved holder. Neither field ever participates in
`unlock`'s holder-matching check — that's still `HolderRef`
(`origin`/`ref`/`pid`/`host`) equality only, untouched by this ticket.

### `list`

```jsonc
// response
{"ok": true, "devices": [
  {"uid": "...", "short_uid": "...", "port": "...", "vid_pid": "...",
   "role": "...", "common_name": "...", "device_name": "...",
   "serial_payload": "...", "raw_announcement": "...",
   "state": "attached_unprobed|connected|attached_no_announce|connected_no_firmware|disconnected",
   "error_note": "...", "flash_count": 0,
   "chip_identity_name": "...", "chip_identity_serial": 0,
   "first_seen": 0.0, "last_seen": 0.0, "last_probe": 0.0,
   "lock_kind": "serial|relay|flash|debug|null", "lock_pid": 1234,
   "lock_label": "alice-laptop|null", "lock_since": 1732400000.0,
   "simulated": false}
]}
```

Every field on the device dict is `store.DeviceRecord`'s own columns
(`dataclasses.asdict`), plus four folded-in lock-status fields
(`lock_kind`/`lock_pid`/`lock_label`/`lock_since`, all `null` when
unlocked, from `locks.status`) so a client building a STATE column
(ticket 009) never needs a second round-trip per device.
`lock_label`/`lock_since` (sprint 008, ticket 002) are `null` for a
peer-owned row too (`host` set) — a remote device's label/since text
rides inside its `remote_lock_display` string instead (Design Rationale
Decision 2), never as its own structured field for a row this registry
doesn't own.

**`state` (sprint 007, ticket 001)**: `connected_no_firmware` narrowed to
mean only "confirmed blank" — a board a flash-triggered re-probe
positively could not get an announcement from after a mass erase/reflash
(`Store.apply_known_blank`). A board that simply never announced (no
flash involved, or a flash whose give-up path hasn't fired) is
`attached_no_announce` instead — a new state, not present before this
sprint. `render.py`'s STATE column renders `attached_no_announce` as
`no-answer` (FIRMWARE cell: `unknown`) and `connected_no_firmware` as
`no-firmware` (FIRMWARE cell: `no firmware`). A pre-sprint-007
`devices.db` row already sitting at `connected_no_firmware` under the old,
broader meaning is not retroactively relabeled — it corrects itself on
its next real probe/attach event, per `docs/service.md`'s own upgrade
note (section 11).

**`chip_identity_name`/`chip_identity_serial`** (sprint 007, ticket 001,
both nullable): a board's identity read directly over SWD (`FICR
DEVICEID1`, via pyOCD, attach-only — see `registry.identity
.read_chip_identity`) when its serial `HELLO` announcement never arrives.
Written at most once per uid (`Store.set_chip_identity` is a no-op on an
already-cached uid) and persists independently of `device_name`, which
can go blank again on a later reflash to non-announcing firmware.
`render_table`'s `NAME` column falls back to `chip_identity_name` when
`device_name` is blank. Not carried over the peering wire (event/snapshot
payloads) as of this sprint — a peer-owned row's `NAME` column shows no
chip-identity fallback, only a locally-probed row's does; flagged as a
known limitation below.

`render_table`'s output no longer appends a free-text line after the
table for a device's `error_note` (sprint 007, ticket 001) — that detail
is only available through this `--json`/`list` response's own
`error_note` field now, not printed after the table.

### `get` / `find`

```jsonc
// request
{"op": "find", "uid": "<uid, short_uid, or device_name>"}
// response
{"ok": true, "device": {...same shape as one list entry...}}
// or
{"ok": false, "code": "not_found", "error": "no such device: '...'"}
```

### `lock`

```jsonc
// request, label optional (sprint 008, ticket 002):
{"op": "lock", "uid": "...", "kind": "serial", "label": "alice-laptop"}
// response
{"ok": true}
// or, already locked by someone else:
{"ok": false, "code": "locked", "error": "...",
 "holder": {"kind": "flash", "pid": 4821, "label": "alice-laptop", "since": 1732400000.0}}
// or, bad kind / missing fields:
{"ok": false, "code": "invalid_request", "error": "..."}
// or:
{"ok": false, "code": "not_found", "error": "..."}
```

The PID recorded as the holder is **never** taken from the request — it is
read from the connection's own kernel-verified peer credentials (see below),
so a client cannot lock, or unlock, on another process's behalf.

`label` (sprint 008, ticket 002) is an optional, free-text, **display-only**
string — omitting it behaves exactly as before this ticket (`label: null` in
every holder shape). It is never used for authorization or holder identity:
`unlock`'s holder-matching check is still `HolderRef` equality only, and a
`label` value is never compared against anything. `since` (always present
once a lock exists, no request-side equivalent — it is stamped server-side
at the moment `lock` succeeds) is the acquisition timestamp; both fields
also appear in `list`'s per-device dict and in a `lock_state` `watch` event
(see below) for the same lock.

### `unlock`

```jsonc
// request
{"op": "unlock", "uid": "..."}
// response
{"ok": true, "released": true}   // or false if this connection didn't hold it -- still ok:true, not an error
```

### `force_unlock` (sprint 008, ticket 003)

**Local Unix socket only** — `mbtools.registry.api.RegistryAPIServer` dispatches this op directly; it is never shared into `_api_base.py` and `remote_api.RemoteAPIServer` never dispatches it (an attempt on the remote TCP port gets the same `{"ok": false, "code": "invalid_request"}` any unrecognized op gets — see "Remote TCP control plane" below). A manual, operator-only override with no automatic pre-emption (sprint.md's Solution/Out of Scope): `mbregistry unlock --force UID|NAME` is its one intended caller.

```jsonc
// request
{"op": "force_unlock", "uid": "..."}
// response, a lock was held (by anyone -- local or remote origin):
{"ok": true, "released": true, "uid": "<resolved uid>", "kind": "flash",
 "holder": {"kind": "flash", "pid": 4821, "label": "alice-laptop", "since": 1732400000.0}}
// response, uid was already unlocked -- not an error:
{"ok": true, "released": false, "uid": "<resolved uid>"}
// or:
{"ok": false, "code": "not_found", "error": "..."}
// or, missing uid:
{"ok": false, "code": "invalid_request", "error": "..."}
```

Drops `uid`'s lock via `LockManager.force_release` — which skips the holder-equality check `unlock`/`release()` enforces, releasing it regardless of who holds it — then, if this server is tracking a connection for that uid (`RegistryAPIServer`'s own per-uid `{uid: connection}` map, populated on a successful `lock` and cleared on release via any path: `unlock`, connection close, the periodic sweep, or this op itself), shuts that connection down from the server side (`socket.shutdown(SHUT_RDWR)`, not a hard close — the holder's own connection-handler thread still runs its normal close/cleanup). The holder's blocked read (an ordinary JSON-lines loop, or a `stream` session's frame reader, ticket 004) then unblocks with an error/EOF and unwinds through its own existing `finally`-block cleanup — a harmless no-op release there, since the lock is already gone. `force_release` funnels through the same shared release mechanics `release`/`sweep` use (flash-release callback, then the lock-display callback), so a forced release fires a `lock_state` `watch` event and updates a peer's replicated display exactly as an ordinary release would.

`"holder"` is the same wire shape `lock`'s own `locked` response carries (including `label`/`since`), so a caller can report what it broke — `mbregistry unlock --force`'s own CLI output does exactly this.

### `rescan` (sprint 010, ticket 002)

**Local Unix socket / Windows pipe only** — never on the remote TCP control plane. Unlike `force_unlock` (implemented directly in `api.py`, Unix-socket-only), `_op_rescan` is shared in `_api_base.BaseAPIServer` so both `mbtools.registry.api.RegistryAPIServer` and `mbtools.registry.api_windows.WindowsPipeAPIServer` dispatch it; `remote_api.RemoteAPIServer`'s own `_dispatch_line` simply never adds the branch, the same precedent `force_unlock` already sets for a local-socket-only op — an attempt on the remote TCP port gets the same `{"ok": false, "code": "invalid_request"}` any unrecognized op gets. A manual, operator-invoked purge of demonstrably-stale rows: `mbregistry rescan [--dry-run] [--json]` is its one intended caller.

```jsonc
// request
{"op": "rescan", "dry_run": false}   // "dry_run" optional, defaults to false
// response
{"ok": true,
 "removed": {"devices": ["<uid>", ...], "peers": ["<host>", ...]},
 "skipped_locked": ["<uid>", ...],
 "dry_run": false}
```

Deletes (per `store.Store.purge`, fed by the read-only `store.Store.candidates_for_purge`): local device rows in `STATE_DISCONNECTED` ("gone"); every device row owned by a currently-unreachable peer, regardless of that row's own state; a *reachable* peer's device rows that are nonetheless `STATE_DISCONNECTED` (stale since sprint 005 ticket 011); and `peer` rows with `reachable = false`. Never touches `name_registry`. A candidate uid currently locked is excluded before `purge` is ever called and reported in `"skipped_locked"` instead — `store` itself has no notion of locks (see its own module docstring), so this exclusion is this op's own job, not `store`'s. Deletion re-checks each row's state at delete time, so a uid that reattaches (or a peer that reconnects) between candidate computation and the actual delete survives untouched — `"removed"` reflects what was *actually* deleted, which can be a subset of what a preceding `--dry-run` reported as a candidate.

`dry_run: true` computes and returns the same candidate/skip sets a real call would act on, without deleting anything, publishing any event, or triggering either callback below — store state, and everything downstream of it, is left byte-for-byte unchanged.

A real (non-`dry_run`) call, after purging: publishes one `device_removed` (`{"type": "device_removed", "uid": "...", "host": "<owning peer, or null for a local row>"}`) or `peer_removed` (`{"type": "peer_removed", "host": "..."}`) event per row actually removed, on this host's own local event bus only (`watch` clients and — via the local bus, not `PeerDiscovery`'s cross-host PUB socket — nothing further; see sprint.md's Design Rationale for why this never replicates to other hosts); then, unless a subclass left them unwired, calls the injected `poll_callback` (`mbtools.registry.daemon.Daemon.run_once`, forcing an immediate USB scan-diff-probe cycle rather than waiting for the next `--interval` tick) and `peer_resync_callback` (`mbtools.registry.peering.PeerDiscovery.resync_reachable_peers`, asking every currently-connected peer link to re-fetch its snapshot right now) — both outside the shared lock, so a full poll/resync cycle never holds up any other connection's `list`/`lock`/... while it runs.

### `flash`

```jsonc
// request
{"op": "flash", "uid": "...", "hex_path": "/path/to/firmware.hex"}
// zero or more, streamed as pyocd produces them:
{"type": "log", "line": "erasing..."}
{"type": "log", "line": "programming..."}
// exactly one, terminal:
{"type": "result", "ok": true, "success": true, "exit_code": 0, "error": null}
```

Every response to a `flash` request — including a precondition failure that
never streamed a single log line (`not_locked`, `not_found`,
`invalid_request`) — carries `"type": "result"` as its last (only, in the
failure case) line. A client's dispatch loop for this one op is always: read
lines; a `"type": "log"` line is progress output; any other line is the
final outcome, stop reading.

`flash` requires the calling connection to already hold a `flash`-kind lock
on the device (call `lock` first) — consistent with
`mbtools.registry.flash.FlashOp.flash_hex`'s own contract, checked again at
this layer because the API additionally requires it be *this connection's*
own PID, not merely *some* holder's. Because `flash_hex` itself never
releases the lock (its own module contract — the caller decides when), the
API releases it here, unconditionally, once the attempt concludes (pyocd
success, pyocd failure, or a hex-validation error) — this release is exactly
what `mbtools.registry.daemon.Daemon`'s flash-triggered re-probe hook is
watching for, so a client never needs a separate `unlock` call after `flash`.

### `mark_flashed`

```jsonc
// request
{"op": "mark_flashed", "uid": "..."}
// response
{"ok": true}
// or, no flash-kind lock held by this connection:
{"ok": false, "code": "not_locked", "error": "..."}
// or:
{"ok": false, "code": "not_found", "error": "..."}
```

Bookkeeping-only op (ticket 003) for a flash that ran *outside* this server's
own `flash` op — sprint 002's `mbdeploy` flashes locally by running pyocd
directly (ticket 007) rather than through `flash`, per sprint.md's Design
Rationale ("a new `mark_flashed` wire-protocol op, rather than reusing
`unlock` or extending `flash`"). Without this op, nothing calls
`store.increment_flash_count` for that path.

Same precondition as `flash`: a `flash`-kind lock already held by *this
connection's own* PID (checked via `LockManager.status`, same check
`_op_flash` makes) — a lock held by a different connection, or no lock at
all, is `not_locked`, same as `flash`. On success, `store.flash_count` for
`uid` is incremented by exactly one. Unlike `flash`, this op never invokes
pyocd and — because it does not touch the lock at all — never releases it,
so it triggers no re-probe of its own; the existing lock-release hook
(`LockManager`'s `flash_release_callback`, fired on any `flash`-kind release
regardless of what ran before it) is what does that, unaffected by this op.

### `watch` (sprint 008, ticket 001)

```jsonc
// request
{"op": "watch"}
// response: one immediate ack, then one JSON line per subsequent event,
// for as long as the connection stays open -- no "final" line, ever.
{"ok": true}
{"type": "attach", "host": "...", "uid": "...", "port": "...", "vid_pid": "..."}
{"type": "lock_state", "host": "...", "uid": "...", "kind": "serial", "display": "...", "label": "alice-laptop", "since": 1732400000.0}
{"type": "detach", "host": "...", "uid": "..."}
// ...
```

Any connection may `watch` — there is no precondition (unlike
`lock`/`unlock`, every connection may watch, regardless of what else it
holds). Once `{"ok": true}` is sent, the connection leaves ordinary
request/response dispatch for the rest of its life: it never reads
another request line, and every subsequent write is one JSON line per
event, until the connection closes (from either end). This is the same
shared mechanism (`_api_base.BaseAPIServer._op_watch`/`_handle_watch`) on
both the local Unix socket (`api.py`) and the remote TCP port
(`remote_api.py`, see "Remote TCP control plane" below) — a Node client
(robot-console) gets change notifications on either transport without
linking `pyzmq` or knowing this registry's PUB port.

**Change-only, no snapshot on connect** (stakeholder decision): a
`watch` client sees only events published *after* it subscribes, never a
replay of current state — `list` is this protocol's own point-in-time
snapshot call; a client that wants both calls `list` first, then
`watch`, per `docs/design/robot-console-integration.md` §3.1's own
two-step sequence. This mirrors the existing ZeroMQ PUB bus, which is
also change-only (a new peer gets a snapshot separately, via the
REQ/REP snapshot exchange, not via the PUB stream).

**Event vocabulary** — exactly the event types the ZeroMQ PUB bus already
emits, plus two new ones this ticket adds:

| `"type"` | Fields | Source |
|---|---|---|
| `attach` | `uid`, `port`, `vid_pid` | `Daemon`'s own attach detection |
| `detach` | `uid` | `Daemon`'s own detach detection |
| `identity` | `uid`, `state`, `role`, `common_name`, `device_name`, `serial_payload`, `raw_announcement` | `Daemon`'s own probe/identify step |
| `lock_state` | `uid`, `kind`, `display`, `label`, `since` (sprint 008 ticket 002; all four `null` on release) | `LockManager.acquire`/`release`/`sweep` |
| `name_set` | `name`, `channel`, `group`, `source`, `updated` | `Store.set`/`Store.resolve` (via `names_set`) |
| `name_clear` | `name` | `Store.clear` (via `names_clear`) |
| `peer_up` | `host` (the peer that became reachable) | `registry.peering`'s own reachability tracking (new this ticket) |
| `peer_down` | `host` (the peer that became unreachable) | `registry.peering`'s own reachability tracking (new this ticket) |

Every event also carries a `"host"` field — the name of the registry
instance that produced it (this instance's own short hostname, or
`--instance` override), the same field the ZeroMQ PUB bus's own messages
already carry — except `peer_up`/`peer_down`, whose `"host"` names the
*peer* whose reachability changed, not this instance.

**Works identically under `--no-peering`**: `watch` is sourced from the
daemon's own event hooks (`Daemon.event_callback`,
`LockManager.lock_display_callback`,
`_api_base.BaseAPIServer._name_set_callback`/`_name_clear_callback`) via
an always-constructed `registry.eventbus.EventBus`, never from a ZeroMQ
subscription — so a `watch` client on a `--no-peering`-spawned instance
still sees `attach`/`detach`/`identity`/`lock_state`/`name_set`/
`name_clear` exactly as it would with peering on. The one thing it never
sees is `peer_up`/`peer_down` — an unpeered instance has no peers to
report on. When peering *is* on, the event bus is additive, not a
replacement for the existing ZeroMQ PUB publish: a peer keeps receiving
everything except `peer_up`/`peer_down` over its own PUB subscription
exactly as before this ticket — `peer_up`/`peer_down` are a purely local
notification (this host's own view of one peer's reachability) and are
never re-published onward over PUB to a third host.

### `stream` (sprint 003, ticket 007; widened sprint 004, ticket 011; available on this transport too, sprint 008 ticket 004)

`{"op": "stream", "uid": "..."}` works identically on the local Unix
socket and the remote TCP port (see "Remote TCP control plane" below) —
same request/ack shape, same precondition, same wire format, dispatched
through the same shared, relocated implementation
(`_api_base.BaseAPIServer._op_stream_precheck`/`_handle_stream`) both
servers use. It is the one JSON-op request that does **not** get an
ordinary JSON response and go on to the next line. It requires the
calling connection to already hold a `serial`- **or `relay`-kind** lock
on `uid` — acquired by *this same connection's* own `lock` call, checked
the same "this connection's own holder, not merely some holder" way
`flash` checks its own `flash`-kind precondition:

```jsonc
// request
{"op": "stream", "uid": "..."}
// response, success:
{"ok": true}
// or, no serial/relay-kind lock held by this connection (or a different kind is held):
{"ok": false, "code": "not_locked", "error": "..."}
// or:
{"ok": false, "code": "not_found", "error": "..."}
// or, missing uid:
{"ok": false, "code": "invalid_request", "error": "..."}
```

`relay`-kind was added during ticket 011's real-hardware acceptance
pass: `relay.channel.RemoteRelayChannel` (ticket 004 of sprint 004) was
always meant to open a remote relay's byte stream this same way, but
this op's precheck only ever accepted `serial`-kind, so every `mbrelay
connect <robot>@<host>` against a *different*-host relay raised an
uncaught `RegistryClientError` server-side ("stream requires a
serial-kind lock held by this connection") — invisible to every
unit/integration test on both sides of that RPC, since they exercise it
against fakes, not each other. `flash`/`debug`-kind locks remain
excluded; neither has any legitimate reason to open a raw byte stream.

On `{"ok": true}`, the connection **permanently** leaves newline-JSON
framing — there is no op after `stream`, and no way back to JSON mode on
this connection. From this point on it speaks the length-prefixed binary
frame format below, for as long as the connection stays open.

**Client synchronization requirement**: the client must not send any
frame bytes before it has received `stream`'s own `{"ok": true}` line.
The server stops reading JSON lines and switches to reading raw bytes off
the socket the moment it dispatches `stream`; bytes sent any earlier than
the ack could already be sitting in the server's line-buffered JSON
reader's own internal decode buffer and would never reach the frame
reader. A client that (like every op above) always waits for a response
before sending its next thing satisfies this automatically.

**Wire format** — sprint.md's Architecture, Decision 1 (sprint 003):

```
+----------+------------------+-----------------+
| 1 byte   | 4 bytes          | length bytes    |
| type     | length (BE u32)  | payload         |
+----------+------------------+-----------------+
```

| type | value | direction | payload |
|---|---|---|---|
| `DATA` | `0x01` | either | raw bytes to write to (or just read from) the serial port |
| `BREAK` | `0x02` | client → server | none — triggers `ser.send_break(duration)` on the server's local port, `duration` fixed server-side (`mbtools.serial.connect.BREAK_DURATION`, matching local `mbserial --reset`'s own Linux BREAK duration) |
| `SET_DTR` | `0x03` | client → server | one byte, `0x00`/`0x01` — sets DTR directly |
| `SET_RTS` | `0x04` | client → server | one byte, `0x00`/`0x01` — sets RTS directly |
| `CLOSE` | `0x05` | either | none — ends the stream (and the connection with it — see below) |

A frame with an empty payload (e.g. a zero-length `DATA` frame) is valid
and is simply a no-op write to the port — not an error. A declared length
over `mbtools.registry.stream_frame.MAX_FRAME_PAYLOAD` (1 MiB), or a
frame truncated by the connection ending mid-header or mid-payload, is
rejected without a wire-level error response (there is no framing left
to carry one) — the server logs it and tears the connection down, the
same way a plain connection drop is handled. An unrecognized type byte is
handled the same way. None of these crash the connection's handler
thread or leak the device's lock.

**Server-side mechanics** (`_api_base.BaseAPIServer._handle_stream`,
shared by both transports since ticket 004 — originally
`RemoteAPIServer`'s own private method, sprint 003 ticket 007): the
local port is opened with DTR/RTS held low — no reboot — by calling
`mbtools.serial.connect.open_no_reboot` (the same function
`serial.connect.connect`'s own local path calls; ticket 007 factored it
out of that module rather than duplicating it), and this happens, along
with every subsequent frame read/write, entirely outside the shared
`store`/`locks` lock — that lock is only ever held for the short
`stream`-request precondition check above, never for any serial port
I/O. A background thread pumps whatever the port produces back to the
client as `DATA` frames (mirrors `serial.connect.interact`'s own
reader-thread pattern); the connection's own thread reads frames from
the client and applies them to the port. `CLOSE`, a malformed frame, a
port failure, or the connection simply going away (including a
*different* connection's `force_unlock`, local-socket only, shutting
this one down from the server side — ticket 003/004) — any of these
closes the local port and releases `uid`'s lock exactly once, the same
"always release on session end" guarantee
`serial.connect.Session.close` gives a local session.

**Why exposing `SET_DTR`/`SET_RTS` as their own frames, not just
`BREAK`**: local `mbserial --reset` picks BREAK (Linux) or a port reopen
(macOS) depending on the *connecting* platform's DAPLink reset semantics
(see "Ported unchanged..." / "Reset semantics" in
`mbtools/serial/connect.py`'s own module docstring). Over the remote
stream, it is the **owning host's** platform that decides which reset
actually works (sprint.md SUC-004) — so the server exposes both
primitives (`BREAK` and `SET_DTR`/`SET_RTS`), and ticket 013's
`serial.remote_connect` composes whichever one the owning host's
platform needs into its own `--reset`, without this module needing a
third, composed RPC. Over the local socket (ticket 004), a client that
wants the same behavior composes it the same way; `mbserial`'s own local
(non-stream) path continues to use BREAK/a port reopen directly, per the
connecting platform's own DAPLink reset semantics, unaffected by any of
this.

**`serial_factory`/`stream_baud`/`stream_settle_s`/`break_duration_s`**
are test-only escape hatches both `api.RegistryAPIServer` and
`remote_api.RemoteAPIServer` expose on their own constructors (a test
passes a callable returning `mbtools.testing.fakes.FakeSerial` and
`stream_settle_s=0` to skip the real-hardware settle delay); production
code on both transports leaves all four at their defaults (real
pyserial, `serial.connect.BAUD_RATE`/`OPEN_SETTLE`/`BREAK_DURATION`).

### Name-registry ops (sprint 004, ticket 005): `names_get` / `names_set` / `names_clear` / `names_list`

```jsonc
// names_get request
{"op": "names_get", "name": "tovez"}
// response -- registered:
{"ok": true, "entry": {"name": "tovez", "channel": 20, "group": 30,
                        "source": "registry", "updated": 1700000000.0,
                        "conflict": [], "channel_conflict": []}}
// response -- not registered (not an error):
{"ok": true, "entry": null}

// names_set request
{"op": "names_set", "name": "tovez", "channel": 20, "group": 30}
// response: {"ok": true, "entry": {...}}

// names_clear request
{"op": "names_clear", "name": "tovez"}
// response: {"ok": true}  -- even if `name` had no row

// names_list request
{"op": "names_list"}
// response: {"ok": true, "entries": [{...}, ...]}
```

Not device ops — no `uid`, no lock, no `_resolve_visible` scope. They
wrap `mbtools.registry.store.Store`'s own `get_name`/`set`/`clear`/
`listing` (sprint 004 ticket 001) directly, unscoped, since every
peered registry converges on the same `name_registry` table (ticket 002)
and there is nothing per-device to restrict a caller's view of.
`names_get` is the **non-creating** lookup (unlike `Store.resolve`,
which derives-and-persists on miss, the semantic `console_compat.
names_api`'s `GET /names/<name>` — sprint 004 ticket 007 — needs for
robot-console's own "write-on-read" expectation): a name with no row
answers `"entry": null`, not an error, so a caller that specifically
wants to tell "unregistered" apart from a protocol failure (`mbrelay
connect`'s own SUC-001 error flow) can do so without catching an
exception. `names_set`/`names_clear` each fire an optional callback
(`RegistryAPIServer`'s `name_set_callback`/`name_clear_callback`
constructor parameters, `None` by default) immediately after their own
write commits, outside the shared store/locks lock — `registry.cli`'s
`assemble_registry` wires these to `PeerDiscovery.publish_name_set`/
`publish_name_clear` (ticket 002), the same "the component that owns
the write fires the callback" shape `Daemon`'s `event_callback`/
`LockManager`'s `lock_display_callback` already use, rather than `Store`
owning a callback of its own. A malformed `name` (`mbtools.relay.
naming.validate` failure) is `invalid_request` on every op that takes
one.

**Local Unix socket only, not yet on the remote TCP control plane**: the
one caller that exists so far (`mbrelay`'s CLI) always resolves a name
against its own *local* registry connection — replication already keeps
every peer's copy converged, so there is no reason for it to ask a
peer's `remote_api` the same question instead. A future ticket adding a
remote caller would wire the same four `BaseAPIServer` methods into
`remote_api.RemoteAPIServer`'s own dispatch, not re-port them.

### Channel map ops (sprint 011)

`channels_report`, `channels_scores`, `channels_reports`, `map_seen`, `map_list`,
`map_free`, `map_reserve`, `map_commit`, `map_release` and `map_clear` are served
on this socket and on the remote TCP API with the same requests and answers, and
`watch` carries a `map_row` event when a map row changes. Their requests,
answers, error codes (`not_owner`, `held`, `claimed`, `recent`, `claim_expired`,
`unknown_claim`, `channel_out_of_range`, `no_channel`, `no_channel_map`), the
peer messages and the storage rules are specified in
[`channel-map.md`](channel-map.md). `names_get` and `GET /names/<name>` answer a
robot's reserved channel when the map has one.

### The other caller: robot-console, over HTTP (sprint 004, ticket 007)

`registry.console_compat.names_api.NamesAPI` serves `GET/PUT/DELETE
/names/<name>` on its own TCP port
(`registry.console_compat.relay_pool.RelayPool.DEFAULT_NAMES_API_PORT`,
`7445` — the same port `RelayPool` advertises in its mDNS TXT
`registry=` key), wired into `mbregistry run`'s assembly alongside
`daemon`/`api`/`remote_api`/`peering`/`relay_pool`, sharing their one
`threading.RLock`. This is a *different* surface from the
`names_get`/`names_set`/`names_clear`/`names_list` ops documented
above — plain HTTP/JSON, not the Unix-socket JSON-line protocol — for
the one external consumer (`packages/host/src/mbrelayRegistry.ts` in
`robot-console`) that has no other way to reach this daemon:

```
GET /names/tovez
-> 200 {"channel": 20, "group": 30, "source": "registry"}
-> 200 {"channel": 41, "group": 187, "source": "derived"}   -- unseen name: derives and persists

PUT /names/tovez
body: {"channel": 20, "group": 30}
-> 200 {"channel": 20, "group": 30, "source": "registry"}
-> 400 {"error": {"code": "bad_request", "message": "..."}}  -- malformed body, or channel/group
                                                                 outside what !CG accepts (0-83 /
                                                                 0-255) -- never silently clamped

DELETE /names/tovez
-> 200 {"channel": 41, "group": 187, "source": "derived"}   -- cleared, then immediately
                                                                 re-derived (legacy mbrelay's own
                                                                 NameRegistry.clear() -> resolve()
                                                                 precedent)
```

Response shape is exactly `{"channel": int, "group": int, "source":
str}` for all three verbs — cross-checked field-by-field against
`mbrelayRegistry.ts`'s own `parseResolvedAddress`, not the fuller
`name`/`updated`/`conflict`/`channel_conflict` shape the Unix-socket ops
above return. `GET` is `Store.resolve`'s own write-on-read semantic
(derives and persists a `source: "derived"` row the first time a
well-formed but unseen name is asked about — there is no non-mutating
"peek" over this route, matching `mbrelayRegistry.ts`'s own documented
understanding of the contract); a repeat `GET` for an already-known name
has no side effect at all, replication included. `PUT`/`DELETE` exist
for parity with legacy `mbrelay`'s own HTTP contract (admin/tooling use)
— `mbrelay names set`/`names clear` themselves still go through the
local Unix-socket ops above, never this HTTP route. Every write here —
a `PUT`, a `DELETE`, or a `GET`'s own derive-on-miss — replicates via
`PeerDiscovery.publish_name_set`/`publish_name_clear`, the exact same
two callables `registry.cli.assemble_registry` already hands to
`RegistryAPIServer` for the Unix-socket ops' own replication. No
`--auth-token` check on this listener, ever — robot-console has no
mechanism to send one (sprint.md's Migration Concerns), matching legacy
`mbrelay`'s own no-auth posture for this exact surface. See
`registry.console_compat.names_api`'s own module docstring for the full
per-request contract.

## Cross-instance board claim (sprint 007, ticket 002)

A third, distinct kind of exclusivity, alongside the per-connection
`lock`/`unlock` API below and `device.remote_lock_kind`'s cross-peer
replicated lock cache above: a same-host, same-process-lifetime claim
that decides *whether an instance may treat a USB-attached board uid as
its own at all* — not part of the wire protocol (no request/response
shape of its own), so it is documented here only for completeness, since
its presence changes what `list` can show.

- **What it gates.** Before `run_once` upserts a newly-seen uid as
  attached (and before any probe/SWD-read opens its port), the daemon
  asks `registry.claims.try_claim(uid)`. An instance that loses the race
  never upserts that uid — the board simply does not appear in that
  instance's own `list` response at all, retried on a later poll cycle,
  not surfaced as an error or a special `state`.
- **Mechanism.** Unix: a non-blocking `flock` on
  `<claims_dir>/<uid>.lock` (`registry.paths.claims_dir_path()` —
  `<tempfile.gettempdir()>/mbtools/claims`, mode `0o1777`, one shared
  location regardless of `--user`/`--system` scope), plus best-effort
  `TIOCEXCL` on the opened serial fd (`registry.identity.probe`).
  Windows: a no-op that always succeeds — COM-port exclusivity is already
  OS-native there. Released explicitly on detach, or automatically by the
  OS when the holding process exits.
- **Not `LockManager`.** `registry.locks.LockManager` (below) is a
  cross-*peer*, per-*connection* lock a client explicitly takes/releases
  over the API, replicated to peers, and visible in `list`'s
  `lock_kind`/`lock_pid`. The claim is neither requested by a client nor
  visible in the wire protocol at all — it is a same-host guard against
  two `mbregistry` *processes* physically opening the same probe, fully
  orthogonal to whether the board is locked. A board can be claimed and
  lock-free, or claimed and locked, exactly as with a single instance.
- **`--only-uid`/`--exclude-uid`** (`mbregistry run`, `docs/service.md`
  section 5) filter which uids an instance will even attempt to claim,
  for deliberate multi-instance partitioning; an excluded/not-included
  uid is treated as never-claimable by that instance and never reaches
  `try_claim` at all.

## Locking and connection lifetime

Per sprint.md's Architecture ASSUMPTION #3 ("the lock releases when the PID
dies *or* the connection closes" — two separate triggers):

- **Connection close** (clean or abrupt): the API releases exactly the locks
  that connection itself acquired (tracked per-connection), by calling
  `locks.release(uid, pid)` for each — never a blanket sweep, so another
  connection's locks are untouched.
- **Periodic liveness sweep**: independently of any one connection, a
  background timer (`sweep_interval_s`, default 5s) calls
  `LockManager.sweep()` against a real `os.kill(pid, 0)`-based liveness
  check. This catches a holder process that died without its socket
  connection observably closing (e.g. a duplicated fd surviving a fork).
  Nothing in sprint 001 wired `LockManager.sweep` before this ticket —
  `daemon` (ticket 006) does not call it.

## Peer-PID identification (`SO_PEERCRED` / `LOCAL_PEERPID`)

The connecting process's PID is read from the kernel on each accepted
connection, never taken from the client:

- **Linux**: `SO_PEERCRED` (`socket.SOL_SOCKET`, `socket.SO_PEERCRED`) —
  `struct ucred { pid_t pid; uid_t uid; gid_t gid; }`.
- **macOS**: `LOCAL_PEERPID` (`SOL_LOCAL` = 0, `LOCAL_PEERPID` = 0x002, from
  `<sys/un.h>`) — not exposed as constants by Python's `socket` module, so
  `mbtools.registry.api` hardcodes the two stable integer values. Confirmed
  against the macOS SDK headers and tested against a real `AF_UNIX` socket
  pair during this ticket's implementation. macOS support matters here
  because braeburn, one of this project's own hardware-acceptance hosts
  (`CLAUDE.md`), is a Mac.
- Any other platform: `default_peer_pid` raises `OSError` rather than
  falling back to a client-supplied (spoofable) PID.

`RegistryAPIServer(peer_pid_fn=...)` is injectable so tests don't depend on
real OS behavior for anything except the one test that specifically asserts
the real mechanism (`pytest.mark.skipif` gated to the right platform, per
sprint.md's Test Strategy — not `xfail`, so it fails loudly if the platform
check is ever wrong).

## Store schema additions for peering (sprint 003, ticket 001)

`mbtools.registry.store.Store` gained the data model
`registry.remote_api` (ticket 006+) will need to describe in its own
`list`/`find` responses — see sprint.md's ERD. Written down here rather
than only in `store.py` so this document stays the one place that
describes what a device dict *can* contain, per this file's own reason
for existing (Open Question #1).

- **`device.host`** (`TEXT`, nullable): `NULL` means this row is a
  locally-owned device (attached to a port on this registry); otherwise
  it is the owning peer's hostname, and the row was written by
  `registry.peering` applying a remote snapshot or event.
- **`device.remote_lock_kind` / `device.remote_lock_display`** (`TEXT`,
  nullable): a display-only cache of a remote-owned row's lock state,
  replicated over the event bus (Decision 3) — never consulted for a
  local row, which always reads live `LockManager` state instead. Set
  only by `Store.apply_remote_lock_state`, never by anything that
  touches `LockManager`. **Sprint 008, ticket 002**: a labeled lock's
  `remote_lock_display` carries label/since text baked in as plain
  prose (e.g. `"pid 4821 (alice-laptop, 12m)"`, via
  `registry.peering.publish_lock_event`/`format_lock_suffix`) —
  `Store.apply_remote_lock_state`'s own signature is unchanged (still
  `(uid, kind, display)`), and no `remote_lock_label`/`remote_lock_since`
  column was added, per that ticket's Design Rationale Decision 2.
- **`peer` table** (new): one row per discovered registry —
  `host` (`TEXT PRIMARY KEY`), `endpoint` (`TEXT`, `host:port` of that
  peer's own `remote_api` listener), `last_seen` (`REAL`), `reachable`
  (`INTEGER`, boolean). A vanished peer is marked `reachable = 0`, never
  deleted (Decision 5) — `registry.render` (ticket 010) is expected to
  render that peer's devices as "peer unreachable" rather than their
  last-known live state.
- **`Store.find(token)`** now accepts an optional `name@host` suffix
  (e.g. `"zavaz@loki"`, case-insensitive on both parts) to resolve a
  device name that collides across hosts. Without a suffix, a
  `device_name` match that is ambiguous across more than one `host`
  value (the local `NULL` host counts as one candidate) raises
  `mbtools.registry.store.AmbiguousNameError` instead of silently
  picking one — translated to the `ambiguous_name` wire code by
  `registry._api_base` (ticket 006), this module's first real caller of
  the ambiguity path. See "Responses" above and "Remote TCP control
  plane" below.

An updated device dict (once `registry.remote_api`/`render` surface it)
is expected to add `host`/`remote_lock_kind`/`remote_lock_display` to
the shape shown above, plus a `reachable` flag derived from the owning
`peer` row for a remote-owned device — none of that wiring exists yet as
of this ticket, which only touches `store.py`.

## Peering snapshot handshake auth (sprint 003, ticket 009)

`registry.peering`'s snapshot REQ/REP exchange (ticket 005) is the one
"handshake" Decision 6 means by "forwarded to both `remote_api` and
`peering`'s handshake" — the live PUB/SUB event stream itself is one-way
and has nothing to attach a token to. When a `PeerDiscovery` is
constructed with `auth_token` set:

```jsonc
// request (replaces ticket 005's bare b"snapshot" wire text)
{"token": "<the configured token>"}
// response, on success: unchanged from ticket 005 -- the snapshot array
[{"uid": "...", ...}, ...]
// response, on a missing/mismatched token:
{"error": "unauthorized"}
```

An unauthorized reply is treated exactly like a request that timed out:
logged, no `on_reachable` callback fires, and the peer's row (if
`connect_peer`'s own `remote_port` argument recorded one -- see below) is
never marked reachable from this exchange. When `auth_token` is unset
(the default), the REP handler never inspects the request body at all —
byte-for-byte the same wire behavior ticket 005 always had.

## `--peer`'s record-before-connect fix (sprint 003, ticket 009)

`PeerDiscovery.connect_peer(host, address, pub_port, snapshot_port)`
(ticket 005) never itself calls `Store.record_peer_seen` — the mDNS path
(`_BrowseListener`, ticket 004) does that *before* calling `connect_peer`
as its `on_peer_ready` hook, from the TXT record's own advertised remote
port. `mbregistry run --peer HOST[:PORT]` (this ticket) has no
`_BrowseListener` doing that for it, so `connect_peer` grew an optional
keyword-only `remote_port` argument: when given, it calls
`record_peer_seen(host, f"{address}:{remote_port}")` itself, before
establishing the link. Omitting it (still `connect_peer`'s default,
preserving every ticket 004/005 test's own pre-recording pattern
unchanged) reproduces the original gap: the link still connects and even
snapshot-syncs, but `store.mark_peer_reachable`'s `KeyError` for a
not-yet-recorded host is caught and logged, so the peer's row never
appears. `cmd_run`'s own `--peer` handling always passes `remote_port`.

## Remote TCP control plane (sprint 003, ticket 006)

Implemented by `mbtools.registry.remote_api.RemoteAPIServer`, sharing the
`list`/`find`/`lock`/`unlock`/`mark_flashed`/`watch`/`stream` dispatch
implementation above with the local Unix-socket `api.RegistryAPIServer`
(`mbtools.registry._api_base.BaseAPIServer`) — everything under
"Framing"/"Requests"/"Responses" above applies unchanged to this
transport too, for the seven ops it shares that way, plus `send_hex`/
`flash` (sprint 003, ticket 008 — see "Remote flash and hex staging"
below), which stay remote-only. **No `force_unlock`** (sprint 008,
ticket 003): that op is local Unix
socket only — this server has no dispatch entry for it at all, so a
`{"op": "force_unlock", ...}` request here gets the same
`{"ok": false, "code": "invalid_request"}` any other unrecognized op
gets, per sprint.md's Solution/Out of Scope ("no equivalent on the
remote TCP port").

### Transport

A TCP socket (`AF_INET`, `SOCK_STREAM`), default port `7440`
(`mbtools.registry.remote_api.DEFAULT_REMOTE_PORT`, sprint.md Decision
7 — configurable). Framing is identical to the Unix socket: one
newline-delimited JSON object per line, UTF-8, one response line per
non-streaming request.

### Scope: this registry's own devices only

`list` and `find` (and, transitively, `lock`/`unlock`/`mark_flashed`,
which resolve through the same visibility check) only ever see rows
where `device.host IS NULL` on *this* registry (`Store.
snapshot_local_devices`) — a token that resolves to a peer-owned row
(this registry's own cached copy of some other host's device, written
by `registry.peering`) gets `not_found`, exactly as if the device didn't
exist here. This server never forwards a request to a third host
(sprint.md Decision 8: "a remote client connects directly to the owning
host's registry") — a client that wants peer B's device must connect to
peer B's own `remote_api`, using the `endpoint` its own local registry's
`find`/`list` response supplies (once `registry.peering`/`render`, later
tickets, surface it).

### Session identity, not PID identity

Each accepted connection is issued a fresh, random session id
(`uuid.uuid4`) rather than a PID — "a PID means nothing across hosts"
(sprint.md brief open decision #3) — wrapped in a remote-origin
`HolderRef(origin="remote", ref=<session id>, host=<client's source IP>)`
(`mbtools.registry.locks`, ticket 002). `host` is the connecting client's
own source IP, read from the kernel (`socket.getpeername()`) — never a
client-declared value, mirroring the local API's own "never a
client-supplied PID" precedent for the same reason: an identity used to
grant or refuse a lock should not be something the client gets to assert
for itself.

`lock`/`unlock` acquire against the *same* `LockManager` instance the
local Unix API and `daemon` already share (ticket 002's `HolderRef`
generalization is what makes this safe) — a local and a remote request
for the same uid correctly conflict through one table, regardless of
which API either client used.

### Locking and session lifetime

Mirrors, without duplicating, the local API's own "PID dies *or* the
connection closes" pattern (ASSUMPTION #3), generalized to sessions:

- **Connection close** (clean or abrupt): this server releases exactly
  the locks that session acquired (tracked per-connection), same as the
  local API.
- **Periodic liveness sweep**: independently, a background timer
  (`sweep_interval_s`, default 5s, same default as the local API's own)
  releases any remote-origin lock whose session id is no longer in this
  server's own live-session set. This is what catches a session that
  vanished without an observable connection close — a network
  partition, not a graceful disconnect.
- **TCP keepalive**: every accepted connection gets `SO_KEEPALIVE`
  enabled, plus a shortened idle/interval/count where the platform
  exposes the knobs (Linux: `TCP_KEEPIDLE`/`TCP_KEEPINTVL`/
  `TCP_KEEPCNT`; macOS: `TCP_KEEPALIVE` for idle time only) — so a
  half-dead session's blocked read eventually errors out and joins the
  normal connection-close release path, instead of hanging forever and
  never reaching the liveness sweep's "session id vanished" check either
  (its connection would otherwise still look "live" from this server's
  own point of view).

### Auth (`--auth-token` / `$MBREGISTRY_TOKEN`, sprint.md Decision 6)

Off by default, matching the local Unix socket's own trust model (no
authentication beyond, there, filesystem permissions). When configured,
a connection's first non-empty line must be:

```jsonc
// request
{"token": "<the configured token>"}
// response, on success:
{"ok": true}
// response, on a missing/mismatched token -- connection is then closed:
{"ok": false, "code": "unauthorized", "error": "..."}
```

No op is ever dispatched for a connection that hasn't sent a matching
token first — a request that packs both `"token"` and `"op"` into that
first line is still treated purely as the auth check; the op field is
ignored (and never acted on) until authentication succeeds on a
*subsequent* line. When `auth_token` is unset (the default), this
handshake is skipped entirely and a connection's first line is
dispatched as a normal op, exactly like the local Unix socket.

### `watch` (sprint 008, ticket 001)

`{"op": "watch"}` works identically here to the local Unix socket's own
`watch` op described above — same request/ack shape, same event
vocabulary, same "leaves ordinary request/response dispatch for the rest
of the connection's life" handoff, dispatched through the same shared
`_api_base.BaseAPIServer._op_watch`/`_handle_watch` both servers use. No
auth exemption: when `--auth-token` is configured, the same first-line
token handshake described above still applies before `watch` (or any
other op) is dispatched.

### Stream sub-protocol (sprint 003, ticket 007; widened sprint 004, ticket 011; relocated sprint 008, ticket 004)

`{"op": "stream", "uid": "..."}` works identically here to the local
Unix socket's own `stream` op described above ("`stream`", earlier in
this document) — same request/ack shape, same precondition, same wire
format, same "permanently leaves newline-JSON framing" handoff,
dispatched through the same shared, relocated implementation
(`_api_base.BaseAPIServer._op_stream_precheck`/`_handle_stream`, moved
here from this class's own private methods by ticket 004 — mechanics
unchanged, no behavior change for an existing remote `stream` caller)
both servers use. No auth exemption: when `--auth-token` is configured,
the same first-line token handshake described above still applies
before `stream` (or any other op) is dispatched.

### Remote flash and hex staging (sprint 003, ticket 008)

`flash` on the remote TCP API requires the calling connection to already
hold a `flash`-kind lock on the device (call `lock` first), same as the
local Unix socket's own `flash` op — but a remote client has no
filesystem this server process can read directly, so `hex_path` here is
never an arbitrary path. It must instead be a path returned by this same
connection's own prior `send_hex` call:

```jsonc
// request
{"op": "send_hex", "data": "<base64-encoded hex file bytes>"}
// response, success:
{"ok": true, "hex_path": "/tmp/mbregistry-remote-hex-xxxxxxxx.hex"}
// or, payload too large or not valid base64:
{"ok": false, "code": "invalid_request", "error": "..."}
```

`send_hex` decodes `data` and writes it to a server-side temp file,
capped at `mbtools.registry.remote_api.MAX_HEX_PAYLOAD_BYTES` (8 MiB) —
checked cheaply against the base64 *text* length first, then again
against the actual decoded byte count. The returned `hex_path` is then
passed to `flash`:

```jsonc
// request
{"op": "flash", "uid": "...", "hex_path": "/tmp/mbregistry-remote-hex-xxxxxxxx.hex"}
// zero or more, streamed exactly like the local `flash` op:
{"type": "log", "line": "erasing..."}
{"type": "log", "line": "programming..."}
// exactly one, terminal:
{"type": "result", "ok": true, "success": true, "exit_code": 0, "error": null}
// or, `hex_path` wasn't staged by this connection's own `send_hex` call:
{"type": "result", "ok": false, "code": "invalid_request", "error": "..."}
```

A `hex_path` this connection did not itself stage via `send_hex` is
refused (`invalid_request`) — this is what stops a remote client from
asking this registry to flash (and report pyocd's interpretation of) an
arbitrary file already on this host. `send_hex` does not itself require a
lock; only `flash` does.

**Calls `flashlogic.flash_hex` directly, not `FlashOp`.** Unlike the
local Unix socket's `flash` op (`registry.flash.FlashOp`, sprint 1's
deliberately minimal wire-protocol op), the remote `flash` op calls
`mbtools.registry.flashlogic.flash_hex` — the same function the local
`mbdeploy deploy` path calls directly — so a remote flash gets the exact
same transient-retry/mass-erase/blank-board-reporting behavior. A
blank-board outcome (mass erase succeeded, reflash still failed) reaches
the client through the ordinary streamed log lines unchanged, since it is
the same function producing that message.

**No separate `mark_flashed` round-trip on this path.** The remote `flash`
op releases the device's `flash`-kind lock unconditionally once the
attempt concludes (success, pyocd failure, or an unexpected exception) —
same "always release, this is what triggers re-probe" guarantee as the
local `flash` op — and, on success only, calls
`store.increment_flash_count(uid)` directly: this registry both flashes
and knows it happened in one op, unlike local `mbdeploy`'s two-call
`flash` + `mark_flashed` pattern. The staged hex temp file is deleted
afterwards regardless of outcome; a file staged but never flashed (the
connection disconnected first) is deleted when that connection closes.

## `register_board` — registered virtual boards (nezsim sprint 015, ticket 001)

A *registered board* is a board that has no USB port: a simulator
registers it over the local control socket under its own name and serves
it from an endpoint it provides. To every client (robot-console,
`mbdeploy`, `mbserial`, `mbregistry list`) it looks like one more local
robot; the registry routes `stream` and `flash` to the endpoint.

**Availability.** Local Unix socket only. `register_board` is *not*
dispatched on the remote TCP port (it gets `invalid_request` `unknown op`,
as on any registry that predates this op — clients gate on that) and not on
the Windows named pipe (which has no `watch`/`stream`/`flash` either).

### Request / response

```jsonc
// request (one JSON line)
{"op": "register_board", "name": "tinybot", "endpoint": "127.0.0.1:41234",
 "role": "NEZHA2", "serial": "1198504156", "simulated": true}

// success
{"ok": true, "uid": "sim-tinybot",
 "device": { /* the same shape as a `list` entry, e.g. */
   "uid": "sim-tinybot", "short_uid": "sim-tinybot", "host": null,
   "port": "virtual:tinybot", "vid_pid": "virtual", "state": "connected",
   "role": "NEZHA2", "common_name": "robot", "device_name": "tinybot",
   "serial_payload": "1198504156", "endpoint": null, "simulated": true,
   "lock_kind": null, "flash_count": 0, "...": "..." }}
```

Field rules (violations are `invalid_request`, nothing registered):
`name` 2-32 chars, a letter then letters/digits/`-`; `endpoint`
`host:port` (`[v6]:port` accepted, port 1-65535); `role` a short
identifier (default `NEZHA2` if omitted); `serial` a decimal string
(an integer is accepted and stringified); `simulated` must be `true`.

Other errors: `name_reserved` (the name is a real-robot name: try `tovez`,
`TOVEZ`, `gopiv`, `zeguz`), `name_in_use` (a live registered board has that
name; names compare case-insensitively; reusable once it detaches).

### Lifetime

After the ack the connection stays open as the board's **lifetime
handle**. The server reads and discards whatever the registrant sends
(it should send nothing) until EOF or an error; either one — a clean
close or the process dying — **detaches** the board: any lock on it is
released (the holder's connection is closed, ending a spliced stream), its
row is deleted, and a `detach` event is published. There are no
heartbeats. Nothing else may be sent on that connection. A registry
restart drops every registration (the connections died with it) and its
start-up sweep removes any stale virtual rows from the db; the registrant
must reconnect and re-register.

### Row and list shaping

An ordinary local `device` row: `host` NULL, `uid = "sim-<name>"`
(`short_uid` = the full uid), `port = "virtual:<name>"`,
`vid_pid = "virtual"`, `state = "connected"`, `role`, `common_name =
"robot"`, `device_name = <name>`, `serial_payload = <serial>`, never
probed. `list`/`get`/`find` gain an additive `simulated` boolean on every
entry: `true` for these rows, `false` for hardware and peer rows.
`endpoint` stays `null`, so clients route through the registry. `lock`,
`unlock`, `mark_flashed`, `watch`, `rescan` and name lookup work as for
hardware.

### Events (`watch`)

On registration, in order: `attach`
(`{"type":"attach","host":...,"uid":"sim-tinybot","port":"virtual:tinybot",
"vid_pid":"virtual","simulated":true}`) then `identity`
(`{"type":"identity","uid":...,"state":"connected","role":"NEZHA2",
"common_name":"robot","device_name":"tinybot","serial_payload":"...",
"raw_announcement":null,"simulated":true}`). On detach: `detach`
(`{"type":"detach","uid":...,"simulated":true}`). `lock_state` events for
the board are published as for hardware. Hardware events are unchanged
(no `simulated` key). None of these events, and no `lock_state` for the
board, are ever sent to peers.

### Routing

* **`stream`**: after the usual `serial`/`relay` lock check, the registry
  dials the endpoint, sends `{"op":"lock","uid":"sim-<name>","kind":
  "<the client's lock kind>"}` then `{"op":"stream","uid":"sim-<name>"}`
  there, and only then answers the client. If the endpoint refuses either
  (`{"ok":false,...}`) or is unreachable, the client's response to `stream`
  is that refusal verbatim (or `internal_error` for unreachable) and the
  connection stays in JSON mode, still holding its lock. On success the
  client gets `{"ok": true}` and the connection becomes a **raw byte
  splice** both ways — frames are *not* parsed by the registry — until
  either side closes; the stream lock is then released. Bytes the
  endpoint sends right after its `stream` ack are forwarded, never dropped,
  and may arrive in the same read as the client's ack line. A client that
  speaks the framed protocol (`stream_frame`) simply tunnels it through:
  the endpoint is expected to speak it.
* **`flash`**: requires a `flash` lock held by this connection, as for
  hardware. The file at `hex_path` is validated as for hardware (Intel or
  Universal Hex parses; failure is a `flash` `result` with
  `invalid_request`, and the endpoint is never contacted), then its
  **unmodified bytes** are sent to the endpoint:
  `{"op":"lock","uid":...,"kind":"flash"}` → `{"op":"send_hex","data":
  "<base64>"}` → `{"ok":true,"hex_path":"<endpoint path>"}` →
  `{"op":"flash","uid":...,"hex_path":...}`. The endpoint's `{"type":"log",
  "line":...}` lines are relayed as the client's `log` lines, and its
  terminal `{"type":"result",...}` is returned verbatim. A pre-flash
  refusal (`lock`/`send_hex` `{"ok":false,...}`) is returned as a `result`
  carrying the endpoint's `code`/`error` and `ok:false`; an unreachable or
  broken endpoint is `result` with `internal_error`. The flash lock is
  released afterwards in every case, and `flash_count` is incremented once
  the endpoint's `flash` ran (not for pre-flash refusals).
  `mark_flashed` works as for hardware.

The endpoint is therefore a one-board mirror of the remote TCP API's
`lock`/`send_hex`/`flash` ops plus `stream`; it needs no `list`/`watch`
and must accept the uid `sim-<name>` (the uid it is told) for every op.

### Where virtual rows are excluded

Each is pinned by a test in `tests/registry/virtual/`:

1. **`Daemon.run_once`** — the previously-attached diff skips virtual rows
   (a USB scan that sees no board would otherwise mark every simulator
   `disconnected`), and the flash-release hook ignores virtual uids (a
   pending USB re-probe would expire and mark the board known-blank).
2. **Peering** — `snapshot_local_devices` omits virtual rows, and
   `PeerDiscovery.publish_daemon_event`/`publish_lock_event` drop them, so
   peers never advertise or see a simulator.
3. **Remote TCP API** — `_device_visible` hides them: `list` omits them and
   `find`/`lock`/`stream`/`flash` answer `not_found`.
4. **Start-up sweep** — `RegistryAPIServer.start()` deletes every stale
   virtual row.

## Windows named-pipe transport (sprint 005, ticket 003)

`mbtools.registry.api_windows.WindowsPipeAPIServer` is the Windows
counterpart to the local Unix-socket server described everywhere above:
the same `list`/`find`/`lock`/`unlock`/`mark_flashed`/name-registry ops,
the same newline-delimited-JSON framing, the same one-connection-is-
one-session lock lifetime — only the transport differs, a Win32 named
pipe (`\\.\pipe\mbregistry` by default,
`mbtools.registry.paths.default_pipe_name()`) instead of an `AF_UNIX`
socket. It shares the same dispatch implementation
(`registry._api_base.BaseAPIServer`) the Unix-socket and remote-TCP
servers do — see this document's opening paragraph.

**Not exposed here: `flash`.** Unlike the local Unix socket, this
server does not wire in `registry.flash.FlashOp` — `flash` is
`RegistryAPIServer`'s own addition (ticket 008), not part of
`BaseAPIServer`, and this sprint's own scope statement for ticket 003
("adds no protocol/op logic of its own") did not ask for it. A `flash`
request over the named pipe gets the same `invalid_request` response as
any other unrecognized op.

**Transport, standard library only (sprint.md Decision 1 — no
`pywin32`)**: `ctypes.windll.kernel32`'s `CreateNamedPipeW`/
`ConnectNamedPipe`/`ReadFile`/`WriteFile`/`DisconnectNamedPipe`/
`CloseHandle`, plus `GetNamedPipeClientProcessId` for the peer-identity
wiring below and `OpenProcess`/`GetExitCodeProcess` for the liveness
sweep. The pipe is opened in byte mode (`PIPE_TYPE_BYTE`), not message
mode — this protocol frames on its own `\n` characters, the same as the
Unix-socket transport, so the pipe is a plain byte stream underneath,
with no second framing layer.

**Peer-PID identification, the named-pipe counterpart to "Peer-PID
identification" above**: `GetNamedPipeClientProcessId` reads the
connecting client's PID from the kernel on each accepted connection —
never taken from the client — mirroring `SO_PEERCRED`/`LOCAL_PEERPID`'s
"kernel-verified, never a client-supplied PID" property exactly.
`WindowsPipeAPIServer(peer_pid_fn=...)` is injectable the same way
`RegistryAPIServer(peer_pid_fn=...)` is, for the same testing reason.

**Security descriptor (sprint.md Open Questions)**: `CreateNamedPipeW`'s
default security descriptor is broader than the Unix socket's
filesystem-permission-based access control (there is no `chmod`
equivalent for a named pipe), so this server always passes an explicit,
restrictive `SECURITY_ATTRIBUTES` — built via
`ConvertStringSecurityDescriptorToSecurityDescriptorW` from a fixed SDDL
string (`D:P(A;;GA;;;BA)(A;;GA;;;OW)`: a protected DACL granting access
only to built-in Administrators and the pipe's own owner) — rather than
shipping the OS default unexamined. This is this sprint's ASSUMPTION for
"owner + local administrators, or equivalent"; it is not verifiable
against a real ACL without Windows hardware (no Windows hardware exists
for this project — see `mbtools.registry.api_windows`'s own module
docstring, "What is not proven").

**No hardware verification path.** Every other transport described in
this document (`AF_UNIX`, TCP) is exercised by this project's own
hardware-acceptance hosts (`docs/acceptance/*-hardware.md`). This one is
not: there is no Windows hardware acceptance target. Ticket 006's
`windows-latest` GitHub Actions CI job is the first, and only, real
verification this transport's `ctypes` bindings get.

## `mbregistry --version` and `--ready-json`'s `version` key (sprint 008, ticket 006)

robot-console checks a minimum `mbregistry` version before spawning or
using it, and fails closed if it can't determine the version (see
`docs/design/robot-console-integration.md` §4 item 5). Two surfaces
report the same version string, both derived from one call —
`importlib.metadata.version("mbtools")`, wrapped by
`registry.cli._mbtools_version()` so neither call site duplicates the
lookup:

- **`mbregistry --version`** — a top-level `argparse` flag
  (`action="version"`), so it works without a subcommand even though
  every subcommand (`list`/`run`/…) is otherwise `required=True`; the
  `version` action exits before that requirement is checked. Prints
  `mbregistry <version>` to stdout (e.g. `mbregistry 0.20260924.6`) and
  exits 0.
- **`--ready-json`'s `version` key** — the JSON ready-line `mbregistry
  run --ready-json` prints (sprint 007 ticket 005; shape documented in
  `docs/service.md`'s spawn-recipe section) gained a top-level
  `"version"` key equal to the same string, alongside `"ready"`,
  `"instance"`, `"socket"`, and `"ports"`:

  ```json
  {"ready": true, "instance": "session-1234", "version": "0.20260924.6",
   "socket": "/tmp/mbregistry-session/api.sock",
   "ports": {"remote": 7440, "pool": 7444, "names": 7445}}
  ```

  This lets a parent process that spawns `mbregistry run` as a child
  (rather than shelling out to `mbregistry --version` separately) read
  the version off the same ready-line it already waits for.

## Exit codes

`mbtools.common` defines the stable process exit codes ticket 009's CLI (and
sprint 002+'s client tools) should use, so every client shares one set
instead of inventing its own — ported from
`microbit-radio-relay/server/src/mbrelay/errors.py`'s precedent shape
("stable, documented, small integer per failure category", never renumbered):

| constant | value | meaning |
|---|---|---|
| `EXIT_OK` | 0 | success |
| `EXIT_ERROR` | 1 | generic failure |
| `EXIT_USAGE` | 2 | bad CLI invocation |
| `EXIT_NO_DAEMON` | 3 | the api socket is not present/unreachable (UC-004's error flow) |
| `EXIT_NO_DEVICE` | 4 | `code: "not_found"` |
| `EXIT_LOCKED` | 5 | `code: "locked"` |
| `EXIT_HARDWARE` | 6 | a flash op ran and failed |

`mbtools.common` also carries the protocol-level `CODE_*` string constants
listed above, for the same one-place reason.

## Known limitations / forward notes for ticket 009 and sprint 002

- **Shared dispatch base (sprint 003, ticket 006; extended sprint 008,
  ticket 004).** `list`/`find`/`lock`/`unlock`/`mark_flashed` moved into
  `registry._api_base.BaseAPIServer`, a mixin both `api.RegistryAPIServer`
  (Unix) and `remote_api.RemoteAPIServer` (TCP) extend, parametrized on
  `_holder_for_connection`/`_list_visible_devices`/`_device_visible`.
  `flash` stays out of the shared base — the local Unix socket's own
  `flash` op (`registry.flash.FlashOp`) and the remote TCP API's own
  `flash` op (`flashlogic.flash_hex`, ticket 008) are deliberately
  different implementations with different robustness levels (sprint.md
  Decision 4), each living in its own module. The `stream` op and its
  binary frame sub-protocol (ticket 007) *used* to live entirely in
  `remote_api.py`, with no Unix-socket equivalent; ticket 004 (sprint 008)
  moved `_op_stream_precheck`/`_handle_stream` into the shared base
  (mechanics unchanged) so both transports now dispatch `stream` into the
  one implementation, the same way they already share the other five ops
  — see "`stream`" above. `send_hex` (ticket 008) remains remote-only — a
  local `flash` request already has the hex file on the same filesystem,
  so there is nothing to share into the base for it.
- **Threading model.** One OS thread per accepted connection, plus one
  sweep thread, serialized by a single `threading.RLock` around every call
  into `store`/`locks`/`flash_op` — **except** the `flash` op's own pyocd
  run, resolved below.
- **`Store`'s sqlite3 connection** is opened with `check_same_thread=False`
  (ticket 008's one change to `store.py`) because the API introduces the
  first cross-thread callers of a `Store` instance — the daemon's own poll
  loop and this module's connection-handler threads. No additional
  app-level locking was added inside `store.py` itself, consistent with the
  architecture's already-accepted "no design here for multi-writer
  contention beyond SQLite's own file locking (WAL mode)".
- **Cross-module concurrency between `daemon` and `api` — resolved in
  ticket 009.** The gap flagged here through ticket 008 (`daemon.run_once()`'s
  own thread and the API's connection-handler threads touching the same
  `Store`/`LockManager` instances with nothing serializing *across* the two
  modules) is closed by `mbregistry run`'s assembly: it constructs one
  `threading.RLock` and passes it to both `Daemon(lock=...)` and
  `RegistryAPIServer(lock=...)`, so every store/locks access from either
  side goes through the same lock. `Daemon` holds it only around its
  in-memory/single-sqlite-statement bookkeeping (the attach/detach diff and
  the pre/post-probe store writes), never around the real port I/O in
  `identity.probe()` — see `daemon.py`'s own "Concurrency" docstring note.
  **Extended, same ticket:** `mbregistry run`'s real assembly
  (`registry.cli.assemble_registry`) hands this exact same `RLock` to
  `RemoteAPIServer(lock=...)` and `PeerDiscovery(lock=...)` too, so a
  peering-driven store write (a peer's snapshot apply or live event) and
  every local/remote API op all serialize through the one lock — see
  `peering.py`'s own constructor docstring note on why (defense in depth;
  `Store` is independently thread-safe on its own, so this is not a
  correctness requirement peering has by itself, only consistency with
  the rest of this assembly).
- **`flash` no longer holds the shared lock for the whole pyocd run —
  resolved in ticket 009.** Holding it there was an acceptable sprint-1
  trade-off when the lock was scoped to `api` alone; it stopped being
  acceptable once the lock became shared with `daemon`'s own scan loop,
  since it would then also block the daemon from ever completing a cycle
  for the duration of any one flash. `_op_flash` now holds the shared lock
  only for the short bookkeeping before and after the run (resolving the
  record and confirming this connection's flash-kind lock is held; then,
  afterwards, releasing that lock) — the run itself happens with the shared
  lock released. The per-device `flash`-kind lock, already held as a
  verified precondition and not released until the attempt concludes, is
  what continues to protect the device for the whole run; the daemon's own
  "never probe a locked device" check (`LockManager.status`) still sees it
  as locked throughout, so this does not reopen the race the flash-kind
  lock exists to prevent.
- **Peering payloads don't carry chip identity (sprint 007).** A peer's
  own `chip_identity_name`/`chip_identity_serial` (see "`list`" above) are
  not included in `registry.peering`'s snapshot or event payloads — a
  remote-owned row's `NAME` column never falls back to a chip-identity
  reading, only a locally-probed row's does. Flagged for a future ticket
  if cross-peer SWD-identity display is wanted; not attempted this
  sprint.
- **`mbregistry`/robot-console integration status (sprint 007).**
  `docs/design/robot-console-integration.md` section 5 lists nine changes
  "several instances on one machine" needs, in priority order. This
  sprint completed items 1 (configurable pool/names ports, advertise what's
  bound), 4 (`--instance`/`--pipe`), 5 (the cross-instance claim,
  `--only-uid`/`--exclude-uid`), and 6 (`--ready-json`/
  `--exit-with-parent`/`--no-peering`). Sprint 008 completed items 2
  (`watch` op, ticket 001), 3 (lock `label`, ticket 002), 7
  (understandable stale-lock breaking — `mbregistry unlock --force`,
  ticket 003), and 8 (`stream` on the local socket, ticket 004) — every
  item that document's section 5 lists is now done.
