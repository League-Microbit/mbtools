---
id: 008
title: 'Documentation: channel-map reference'
status: done
use-cases:
- SUC-001
- SUC-002
- SUC-003
- SUC-004
- SUC-005
depends-on:
- '005'
- '007'
github-issue: ''
issue: fleet-channel-map.md
completes_issue: false
---
<!-- CLASI: Before changing code or making plans, review the SE process in CLAUDE.md -->

# Documentation: channel-map reference

## Description

Write the reference robot-console is built against, from the final behaviour.

See `sprint.md` Architecture and `clasi/issues/fleet-channel-map.md`.

## Acceptance Criteria

- [x] `docs/design/channel-map.md`: purpose, the three tables, every peer message, every client operation with exact JSON request, answer and error codes, storage/merge rules, reservation sequence with timings (2 s, 2 s, 30 s, 5 retries), picking and scoring, TXT keys, mixed-version behaviour, test-only range setting.
- [x] A worked example (request and answer) of each call a console makes: report loss, report an association, list free channels, reserve, commit, release, list the map.
- [x] `docs/design/registry-api.md` and `docs/design/robot-console-integration.md` updated to point at it.
- [x] Examples verified against the code by a test that runs them through a loopback registry (or a checked script), so the document cannot drift.
- [x] No IP addresses in any doc.
- [x] Full test suite passes (`uv run pytest`).

## Implementation Plan

Approach: follow sprint.md Architecture and the issue's rules exactly; decisions the issue left open are in sprint.md Design Rationale. Keep comments minimal.

## Testing

- **Existing tests to run**: the full suite (`uv run pytest`).
- **New tests to write**: docs example test.
- **Verification command**: `uv run pytest`
