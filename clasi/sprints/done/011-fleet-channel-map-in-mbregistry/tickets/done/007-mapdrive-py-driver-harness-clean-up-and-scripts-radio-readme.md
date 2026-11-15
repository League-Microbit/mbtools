---
id: '007'
title: mapdrive.py driver, harness clean-up and scripts/radio README
status: done
use-cases:
- SUC-001
- SUC-002
- SUC-003
depends-on:
- '006'
github-issue: ''
issue: fleet-channel-map.md
completes_issue: false
---
<!-- CLASI: Before changing code or making plans, review the SE process in CLAUDE.md -->

# mapdrive.py driver, harness clean-up and scripts/radio README

## Description

Test driver and harness clean-up.

See `sprint.md` Architecture and `clasi/issues/fleet-channel-map.md`.

## Acceptance Criteria

- [x] `scripts/radio/mapdrive.py` calls the client operations directly (report, seen, free, reserve, commit, release, clear, list) with subcommands and `--json`, usable against local and remote registries, and can submit `sweep.py` results as reports.
- [x] `radiolab.py` and the other harness scripts carry no hard-coded IP addresses (hosts come from arguments, environment or a git-ignored config); a test greps `scripts/radio/` for IPv4 literals and fails on any.
- [x] `scripts/radio/README.md`: how to run the harness and submit its results as reports.
- [x] `scripts/radio/` is committed; `captures/` stays untracked and ignored.
- [x] Full test suite passes (`uv run pytest`).

## Implementation Plan

Approach: follow sprint.md Architecture and the issue's rules exactly; decisions the issue left open are in sprint.md Design Rationale. Keep comments minimal.

## Testing

- **Existing tests to run**: the full suite (`uv run pytest`).
- **New tests to write**: tests/ scripts test for no IPv4 literals; mapdrive argument parsing and a loopback-registry smoke test.
- **Verification command**: `uv run pytest`
