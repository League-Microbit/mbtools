---
id: '002'
title: 'Peering: map events, snapshot keys, TXT, peer-side claim handling'
status: done
use-cases:
- SUC-001
- SUC-002
- SUC-004
depends-on:
- '001'
github-issue: ''
issue: fleet-channel-map.md
completes_issue: false
---
<!-- CLASI: Before changing code or making plans, review the SE process in CLAUDE.md -->

# Peering: map events, snapshot keys, TXT, peer-side claim handling

## Description

Wire the map into `peering.py`. New event types in `_apply_event`, publish helpers, snapshot build/apply, TXT keys, and peer-side `map_claim` handling. Peering calls the channel map through an injected object (no import of reservation code, avoiding a cycle).

See `sprint.md` Architecture and `clasi/issues/fleet-channel-map.md`.

## Acceptance Criteria

- [x] Events `channel_report`, `map_seen`, `map_claim`, `map_ack`, `map_nack`, `map_release`, `map_row` published and applied per the issue's field tables, in the existing envelope.
- [x] Peer-side claim handling: nack `held`, `recent`, `claimed` with the issue's definitions and tie-break (earlier `claimed_at`, then lower host name); otherwise ack; remember an acked claim for 30 s or until `map_row`/`map_release`; a remembered claim losing to a later winning claim is dropped.
- [x] Snapshot reply gains `map` (every row) and `reports` (20 newest per network and channel); applying a snapshot uses the same store rules; old-format snapshots without the keys still apply.
- [x] mDNS TXT carries `map=1`, `map_rev=<n>`, and `ch.<name>=<channel>` for up to 40 reserved rows; TXT is refreshed when `map_rev` changes; peers record which peers advertise `map=1` and expose `map_peers()`.
- [x] Mixed version: an unknown event type from a new peer is dropped by an old peer (verified with the existing unknown-type path); a peer without `map=1` is never waited on.
- [x] Integration tests (loopback ZeroMQ, several registries in one process): report and row replication live and via snapshot; a stopped registry rejoins and ends with the newer row; claim ack/nack for each reason; simultaneous opposing claims resolve by tie-break; a simulated old peer is ignored.
- [x] Full test suite passes (`uv run pytest`).

## Implementation Plan

Approach: follow sprint.md Architecture and the issue's rules exactly; decisions the issue left open are in sprint.md Design Rationale. Keep comments minimal.

## Testing

- **Existing tests to run**: the full suite (`uv run pytest`).
- **New tests to write**: tests/registry/peering/ following the existing peering test fixtures.
- **Verification command**: `uv run pytest`
