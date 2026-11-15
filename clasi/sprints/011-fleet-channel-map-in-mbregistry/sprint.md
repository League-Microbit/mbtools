---
id: '011'
title: Fleet channel map in mbregistry
status: executing
branch: sprint/011-fleet-channel-map-in-mbregistry
use-cases:
- SUC-001
- SUC-002
- SUC-003
- SUC-004
- SUC-005
issues:
- fleet-channel-map.md
---
<!-- CLASI: Before changing code or making plans, review the SE process in CLAUDE.md -->

# Sprint 011: Fleet channel map in mbregistry

## Goals

Give the fleet a shared, replicated map of reserved robot radio channels
and shared channel-quality reports, implemented entirely in mbregistry,
exactly as designed in `clasi/issues/fleet-channel-map.md` (the
stakeholder's agreed design; this sprint does not redesign it). Deploy
and test it on real hosts, and write the interface down as a reference
because robot-console is built against it next.

## Problem

Measured 2026-11-14: channels 2-46 lose 10-65% of packets under the
garage Wi-Fi; 47-83 lose 1-3%. gopiv, vevov and vevav have name-derived
channels in the bad band. Moving a robot needs every relay host, the
console and the robot to agree on a new channel, and something must know
which channels are bad on this network.

## Solution

Three new SQLite tables (`channel_map`, `channel_report`, `channel_meta`),
seven new peer events, two new snapshot keys and mDNS TXT keys, an
owner-side reservation sequence with peer acknowledgement, ten client
operations on the local socket and TCP 7440, four CLI commands, and
`names_get` / `GET /names/<name>` / `mbrelay connect` following a
reservation. No command or component writes a channel into a robot;
robot-console and firmware are untouched.

## Success Criteria

- Every case in the issue's Testing section passes on `torture`, the
  four Nolanet nodes and `lauren`, recorded in
  `docs/acceptance/011-hardware.md`.
- A fleet mixing old and new mbregistry builds keeps peering, device rows
  and names working; reservations among new hosts do not wait on old ones.
- `docs/design/channel-map.md` documents every table, message, client
  operation (exact JSON request/answer/error codes), rule, timing and a
  worked console example for each call.
- Full test suite passes; each code ticket carries its own tests.

## Scope

### In Scope

- Store tables and merge/storage rules with an injectable clock.
- Peering: events, snapshot keys, TXT keys, peer-side claim handling.
- Reservation, picking/scoring, current-network detection.
- Client operations (local + remote), Python clients, `watch` events.
- `names_get`, `GET /names/<name>`, `mbrelay connect` follow reservations.
- CLI: `map`, `map check`, `channels`, `channels --reports`.
- `scripts/radio/mapdrive.py`, harness IP clean-up, `scripts/radio/README.md`.
- Documentation per the issue, hardware acceptance, `lauren` mbtools install.

### Out of Scope

- robot-console and robot firmware (pxt-nezha-diffdrive): not touched,
  not planned here.
- Any command or code path that writes a channel into a robot.
- Changing `names_set` / `names_clear` behaviour or `name_registry`.
- Travelling copy of reports.

## Test Strategy

Unit tests per module with an injected clock (store rules, merge, scoring,
displacement). Integration tests follow the existing peering tests: real
loopback ZeroMQ sockets, several registries in one process (concurrent
reserve, stop/rejoin, partition and rejoin, all-channels-occupied with
clock-driven `last_seen`, mixed-version peer simulated by a registry that
omits `map=1` and drops the new events). CLI and client tests follow the
existing per-module directories under `tests/registry/`. Hardware
acceptance (ticket 009) covers the real-host cases. `scripts/radio/`
changes get a lint-style test that no IPv4 literal is present.

## Architecture

**Sizing: Substantial.** The sprint adds a new subsystem (the channel map:
three tables, a reservation protocol, a scoring engine) that touches
`store`, `peering`, `_api_base`/`api`/`remote_api`, `client`/`remote_client`,
`cli`, `console_compat/names_api`, `relay/naming`-adjacent consumers, and
introduces new cross-module dependencies (API -> channel map -> peering;
names lookups -> channel map) and a data-model change.

### Architecture Overview

New modules (all under `src/mbtools/registry/`):

- `channelmap.py` — the channel map service. One sentence: it owns the
  channel-map rules (storing reports and rows, reserving, picking).
  Holds the in-memory claim table, the injectable `clock`, and the rule
  functions for `channel_report`, `map_seen`, `map_claim`, `map_row`.
  Reads/writes the three tables through the `Store`'s connection and lock
  (the table DDL lives in `store.py`'s schema block alongside the other
  tables, so `store` remains the only place that knows the schema; the
  SQL for the new tables sits in a `ChannelStore` helper class in
  `store.py`'s neighbour `channelstore.py`).
- `netident.py` — identifies the current network (default gateway MAC on
  Linux and macOS; returns `None` on Windows or when no gateway).

```mermaid
graph LR
    CLI[cli.py] --> Client[client / remote_client]
    Client --> API[_api_base ops<br/>local socket + TCP 7440]
    API --> CM[channelmap.py]
    API --> Names[names_get / names_api]
    Names --> CM
    CM --> CS[channelstore.py<br/>3 tables]
    CM --> NI[netident.py]
    CM --> Peer[peering.py<br/>events, snapshot, TXT]
    Peer --> CM
    CS --> Store[store.py schema]
```

`peering.py` and `channelmap.py` depend on each other at runtime
(peering delivers incoming messages; the map publishes and awaits acks).
To avoid an import cycle the map receives a small `publisher` callable
and a `reachable_map_peers` callable by injection (the same
callback-injection convention sprint 010 used for rescan); peering calls
`ChannelMap.handle_event(host, event)` and `ChannelMap.snapshot_payload()`
through an object handed to it at construction. Dependency direction:
API/CLI -> channelmap -> store; peering -> channelmap (by call), channelmap
-> peering (by injected callback only).

Data model additions: the issue's three tables verbatim. No change to
`device`, `peer` or `name_registry`.

### What Changed

- `store.py`: DDL for the tables, via `CREATE TABLE IF NOT EXISTS`.
- `channelstore.py` (new): row-level SQL for map, reports, meta.
- `channelmap.py` (new): rules, claims, reservation, picking, scoring.
- `netident.py` (new): gateway MAC.
- `peering.py`: seven event types in `_apply_event`, `"map"` and
  `"reports"` snapshot keys (build and apply), TXT `map=1`, `map_rev`,
  `ch.<name>`; publish helpers.
- `_api_base.py`, `remote_api.py` (+ `api.py`/`api_windows.py` dispatch):
  ten ops, `names_get` reserved override, `GET /names/<name>`.
- `client.py`, `remote_client.py`: methods, `watch` map events.
- `cli.py`: `map`, `map check`, `channels`.
- `relay/cli.py`: `mbrelay connect` uses the reserved channel.
- `scripts/radio/`: `mapdrive.py`, de-IP'd harness, README.
- `docs/design/channel-map.md` (new), `registry-api.md`,
  `robot-console-integration.md`.

### Impact on Existing Components

Additive. `names_get` / `/names` / `mbrelay connect` answer differently
only when a `reserved` row exists. Old peers ignore new snapshot keys,
drop unknown events and ignore unknown TXT keys, so mixed fleets work.

### Design Rationale (decisions the issue left open)

1. **Storage in `channelstore.py`, not `store.py`**: `store.py` is already
   1576 lines. DDL stays in `store.py` (schema authority); row SQL moves
   to `channelstore.py`, sharing the Store's connection and lock through
   a narrow accessor.
2. **Injectable clock**: `clock: Callable[[], float] = time.time` passed to
   `ChannelMap` and `ChannelStore`; all `now` reads go through it.
3. **Ownership check**: owner iff `store` has a local (not remote-owned)
   `device` row with that board name in a connected state, or a live
   registered virtual board of that name.
4. **Ack waiting**: waits for the set of peers that are currently
   reachable and whose TXT carried `map=1`, snapshotted at claim start.
   The retry publish re-sends only to the peers (all, via PUB) and waits
   only on those still unanswered. A nack received early ends the wait.
5. **Claims are in memory**, keyed by `claim_id`; own claims expire 30 s
   after ack-complete; remembered peer claims expire 30 s after ack.
   `map_commit` of an expired/unknown claim fails `claim_expired`.
6. **Error codes** (client ops): `not_owner`, `no_channel`, `held`,
   `claimed`, `recent` (named-channel refusals), `claim_expired`,
   `unknown_claim`, `invalid_request` (existing), `channel_out_of_range`.
7. **Assignable range test setting**: environment variable
   `MBREGISTRY_CHANNEL_RANGE=lo-hi` (default `11-83`) read at daemon
   start; documented as test-only.
8. **Conflict** = two or more non-`none` rows on the same channel;
   **mismatch** = a `reserved` row whose `seen_channel` is set and
   differs from `channel`, or a `none` row with `seen_channel` set (a
   robot on an unassigned channel). `map_list` marks each row with
   `conflict: bool` and `mismatch: bool`.
9. **`map check` exit 1** on any conflict, mismatch, or a robot whose
   current (reserved/default/seen) channel scores >= 10% on the current
   network.
10. **Version for rows created by `map_seen`**: `(seen_at, this host)`;
    these rows are not replicated by `map_row` (every host derives them
    from the same `map_seen` event); newest-version-wins still resolves
    differences.
11. **TXT size**: only the first 40 `reserved` rows (by name) are
    advertised as `ch.<name>`; TXT is informational, the snapshot is
    authoritative. `map_rev` advertises the local counter.
12. **Windows**: `netident` returns `None`; scores unavailable, every
    channel counts as unmeasured. The map code has no POSIX-only imports.
13. **Remote API**: reservations are accepted on 7440 only on the host
    that owns the robot (same `not_owner` rule), so a remote caller talks
    to the relay host directly.
14. **`last_seen` update**: `map_seen` is only submitted by clients;
    `last_seen` is stored in the sender's clock as `seen_at` (clients
    send the registry's clock when omitted).

### Anti-pattern / risk review (self-review)

Verdict: **APPROVE WITH CHANGES**. Consistency: sections match.
Cohesion: `channelmap` mixes rules and reservation; accepted because both
operate on the same claim table and split further would force shared
mutable state across modules (noted for implementers: keep reservation
in a `Reserver` class inside the module so it can be split later).
Coupling: peering <-> channelmap cycle broken by injection. Risks:
simultaneous-claim races (covered by tie-break + integration test),
TXT size (cap), clock skew (rule 3 of `channel_report`), a `held`
`default` row from a stale view blocking a channel (acceptable; `map
check` and `last_seen` displacement exist). No god component: peering
grows by event handlers only.

### Migration Concerns

New tables are created on daemon start with `IF NOT EXISTS`; nothing to
migrate. Deploy order is free: old hosts keep working. Rollback: the
tables are ignored by old builds.

### Open Questions / Issue contradictions

- Issue: `map_seen` "no row" rule inserts a `default` row *only* for the
  name-derived channel; a robot with a `reserved` row on this host but
  seen elsewhere never updates `channel` (by design); `map_list`
  mismatch handles it.
- Issue says peers `ack` a claim whose channel they hold a `none` row
  for; treated as free (tombstones occupy nothing).
- The 30 s claim hold vs 2+2 s ack waits leaves ~26 s for the caller to
  write the robot; stated in the docs.
- The issue lists a `lauren` install; install method (deb/pip/uv) is
  decided during ticket 009 following the repo's own deploy script.

## Use Cases

### SUC-001: Share channel-quality reports
Parent: UC-XXX

- **Actor**: A client (relay host, later robot-console)
- **Preconditions**: Registry running; peers optional.
- **Main Flow**: client submits `channels_report`; the registry stores it
  and publishes `channel_report`; peers store it; a newly joined host gets
  recent reports in its snapshot.
- **Postconditions**: every host lists the report with `channels --reports`.
- **Acceptance Criteria**:
  - [ ] Validation rules (range, `polls_sent` >= 20, dedupe, clock-skew,
        500-row trim) hold.
  - [ ] Report on one host appears on all hosts.

### SUC-002: Reserve a channel for a robot
Parent: UC-XXX

- **Actor**: Owner relay host's client
- **Preconditions**: Robot attached to this host.
- **Main Flow**: `map_reserve` -> claim -> acks -> `map_commit`; row
  replicated; `map_release` abandons.
- **Postconditions**: one `reserved` row everywhere; concurrent reserves
  of one channel yield exactly one commit.
- **Acceptance Criteria**:
  - [ ] `not_owner`, named-channel refusal reasons, auto-retry up to 5.
  - [ ] Displacement of rows older than one day only.

### SUC-003: Pick a good channel
Parent: UC-XXX

- **Actor**: Client
- **Main Flow**: `map_free` / `channels_scores` order channels by the
  current network's loss scores.
- **Acceptance Criteria**:
  - [ ] Order is under-5% best first, unmeasured random, rest best first.
  - [ ] No gateway (or Windows) -> all unmeasured.

### SUC-004: Stay consistent across partitions and old hosts
Parent: UC-XXX

- **Actor**: Operator
- **Main Flow**: hosts restart, partition and rejoin, or run an old build;
  newest version wins; conflicts are listed, not hidden.
- **Acceptance Criteria**:
  - [ ] Restarted host ends with the new row.
  - [ ] Partition conflict listed by `map check` on every host.
  - [ ] Old-build host does not block or break anything.

### SUC-005: Consumers follow reservations; operators inspect
Parent: UC-XXX

- **Actor**: Unchanged consumers; operator
- **Main Flow**: `names_get`, `GET /names/<name>`, `mbrelay connect` answer
  the reserved channel; `mbregistry map|map check|channels` inspect.
- **Acceptance Criteria**:
  - [ ] Reserved channel answered after commit, name-derived group kept.
  - [ ] `map check` exit codes per the rules above.

## GitHub Issues

None.

## Definition of Ready

- [x] Sprint planning document is complete (this file)
- [x] Architecture review passed (self-review, APPROVE WITH CHANGES)
- [ ] Stakeholder has approved the sprint plan

## Tickets

| # | Title | Depends On |
|---|-------|------------|
| 001 | Channel store: tables, storage and merge rules, injectable clock | — |
| 002 | Peering: map events, snapshot keys, TXT, peer-side claim handling | 001 |
| 003 | Reservation, channel picking and scoring, network detection | 002 |
| 004 | Client operations on local socket and remote API, clients, watch | 003 |
| 005 | names_get, GET /names and mbrelay connect follow reservations | 004 |
| 006 | CLI: mbregistry map, map check, channels | 004 |
| 007 | mapdrive.py driver, harness clean-up and scripts/radio README | 006 |
| 008 | Documentation: channel-map reference | 005, 007 |
| 009 | Hardware acceptance on torture, Nolanet nodes and lauren | 008 |

Tickets execute serially in the order listed.
