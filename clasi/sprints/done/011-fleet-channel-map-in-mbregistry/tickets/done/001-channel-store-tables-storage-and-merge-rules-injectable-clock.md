---
id: '001'
title: 'Channel store: tables, storage and merge rules, injectable clock'
status: done
use-cases:
- SUC-001
- SUC-004
depends-on: []
github-issue: ''
issue: fleet-channel-map.md
completes_issue: false
---
<!-- CLASI: Before changing code or making plans, review the SE process in CLAUDE.md -->

# Channel store: tables, storage and merge rules, injectable clock

## Description

Add the three tables and the rule functions that store and merge channel-map data. DDL for `channel_map`, `channel_report`, `channel_meta` (issue schema verbatim, plus the `channel_report_recent` index) goes in `store.py`'s schema block with `CREATE TABLE IF NOT EXISTS`. New `src/mbtools/registry/channelstore.py` holds the row-level SQL and the rules; `ChannelStore(store, clock=time.time)` shares the Store's connection and lock. Name-derived channel comes from `relay/naming.name_to_radio`.

See `sprint.md` Architecture and `clasi/issues/fleet-channel-map.md`.

## Acceptance Criteria

- [x] `channel_report` store rule: rejects channel outside 0-83, loss_pct outside 0-100, polls_sent < 20; ignores a duplicate `report_id`; replaces `measured_at` more than 5 minutes ahead of the clock by `received_at`; keeps only the 500 newest rows per `(network_mac, channel)`.
- [x] `map_seen` rule exactly as the issue: new row is `default` when channel equals the name-derived channel, else `none` with `seen_channel`; existing row takes the larger `last_seen`, `seen_channel` from the newer report; a `none` row becomes `default` on its derived channel; a `reserved` row's channel is never changed; version untouched for `last_seen` merges. Rows created here take version `(seen_at, this host)`.
- [x] `map_row` merge: compare `(version_ts, version_host)` as a pair; newer replaces channel/kind/owner_host/set_at/version and merges `last_seen`, increments `map_rev`; older or equal keeps the stored row; identical behaviour for snapshot rows.
- [x] `map_rev` in `channel_meta` increments only when a row changes channel or kind.
- [x] Queries: map rows, newest-N reports per (network, channel) for snapshots, occupied channels (rows `reserved`/`default`), conflict and mismatch marking (decisions 8 in sprint.md).
- [x] Local operations `commit_row`, `clear_row`, `displace` write a new version and return the rows to publish.
- [x] All time reads go through the injected clock; no `time.time()` call elsewhere in the module.
- [x] Tables are created on an existing `devices.db` without touching other tables; reopening is idempotent.
- [x] Full test suite passes (`uv run pytest`).

## Implementation Plan

Approach: follow sprint.md Architecture and the issue's rules exactly; decisions the issue left open are in sprint.md Design Rationale. Keep comments minimal.

## Testing

- **Existing tests to run**: the full suite (`uv run pytest`).
- **New tests to write**: tests/registry/channelstore/: every rule above incl. duplicates, skew, trim at 500, version tie (host name breaks ties), conflict/mismatch marking, idempotent schema, injected clock.
- **Verification command**: `uv run pytest`
