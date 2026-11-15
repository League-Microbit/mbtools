---
id: '004'
title: Client operations on local socket and remote API, clients, watch
status: done
use-cases:
- SUC-001
- SUC-002
- SUC-003
- SUC-004
depends-on:
- '003'
github-issue: ''
issue: fleet-channel-map.md
completes_issue: false
---
<!-- CLASI: Before changing code or making plans, review the SE process in CLAUDE.md -->

# Client operations on local socket and remote API, clients, watch

## Description

Expose the ten client operations on the local socket and the remote API (7440), add Python client methods, and emit `watch` events when a map row changes.

See `sprint.md` Architecture and `clasi/issues/fleet-channel-map.md`.

## Acceptance Criteria

- [x] Ops `channels_report`, `channels_scores`, `channels_reports`, `map_seen`, `map_list`, `map_free`, `map_reserve`, `map_commit`, `map_release`, `map_clear` with the issue's arguments and answers on both servers (`_api_base`, `api.py`, `api_windows.py` dispatch, `remote_api.py`). `channels_report` fills in the registry's own network when omitted.
- [x] Error codes defined in sprint.md decision 6 and returned in the existing error envelope; invalid arguments give `invalid_request`.
- [x] `map_list` marks conflicts and mismatches per row.
- [x] `client.py` and `remote_client.py` gain one method per op.
- [x] `watch` subscribers receive a map event whenever a row changes (local commit, remote `map_row`, clear, displacement).
- [x] Tests per op on both transports covering success and every error code; watch test; remote API refuses reserve for a robot not owned by that host.
- [x] Full test suite passes (`uv run pytest`).

## Implementation Plan

Approach: follow sprint.md Architecture and the issue's rules exactly; decisions the issue left open are in sprint.md Design Rationale. Keep comments minimal.

## Testing

- **Existing tests to run**: the full suite (`uv run pytest`).
- **New tests to write**: tests/registry/api/, remote_api/, client/, remote_client/.
- **Verification command**: `uv run pytest`
