---
id: '005'
title: names_get, GET /names and mbrelay connect follow reservations
status: done
use-cases:
- SUC-005
depends-on:
- '004'
github-issue: ''
issue: fleet-channel-map.md
completes_issue: false
---
<!-- CLASI: Before changing code or making plans, review the SE process in CLAUDE.md -->

# names_get, GET /names and mbrelay connect follow reservations

## Description

Make the unchanged consumers follow reservations.

See `sprint.md` Architecture and `clasi/issues/fleet-channel-map.md`.

## Acceptance Criteria

- [x] `names_get` and `GET /names/<name>` (8761, `console_compat/names_api.py`) answer the `reserved` channel with the name-derived group when `channel_map` has one, else fall back to `name_registry` as now. Responses are otherwise identical in shape.
- [x] `mbrelay connect` (`relay/cli.py`) resolves through the same path and uses the reserved channel.
- [x] `names_set`, `names_clear` and `name_registry` are unchanged (regression test); `names_list` shows the reserved channel for reserved robots.
- [x] A `none` or `default` row never overrides `name_registry`.
- [x] Tests: reserve+commit then names_get / HTTP GET / connect resolution return the reserved channel; clear returns to previous behaviour.
- [x] Full test suite passes (`uv run pytest`).

## Implementation Plan

Approach: follow sprint.md Architecture and the issue's rules exactly; decisions the issue left open are in sprint.md Design Rationale. Keep comments minimal.

## Testing

- **Existing tests to run**: the full suite (`uv run pytest`).
- **New tests to write**: tests/registry/console_compat/, tests/relay/.
- **Verification command**: `uv run pytest`
