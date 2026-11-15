---
id: '006'
title: 'CLI: mbregistry map, map check, channels'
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

# CLI: mbregistry map, map check, channels

## Description

Add the four read-only commands. No command sets a channel.

See `sprint.md` Architecture and `clasi/issues/fleet-channel-map.md`.

## Acceptance Criteria

- [x] `mbregistry map` prints the map with conflict and mismatch markers; `--json` supported.
- [x] `mbregistry map check` exits 1 on a conflict, a mismatch, or a robot on a channel scoring 10% or worse on the current network; else 0; prints the reasons.
- [x] `mbregistry channels` prints scores for the current network (score, report count, newest report, occupant).
- [x] `mbregistry channels --reports [--channel N] [--limit N]` prints raw reports, newest first.
- [x] No `--host` mechanism exists on other mbregistry commands (local socket only via `--socket`), so none added.
- [x] CLI tests following `tests/registry/cli/` (output, `--json`, exit codes).
- [x] Full test suite passes (`uv run pytest`).

## Implementation Plan

Approach: follow sprint.md Architecture and the issue's rules exactly; decisions the issue left open are in sprint.md Design Rationale. Keep comments minimal.

## Testing

- **Existing tests to run**: the full suite (`uv run pytest`).
- **New tests to write**: tests/registry/cli/.
- **Verification command**: `uv run pytest`
