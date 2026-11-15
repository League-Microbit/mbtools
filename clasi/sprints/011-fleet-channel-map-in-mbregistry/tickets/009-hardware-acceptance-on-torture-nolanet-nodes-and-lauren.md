---
id: 009
title: Hardware acceptance on torture, Nolanet nodes and lauren
status: in-progress
use-cases:
- SUC-001
- SUC-002
- SUC-003
- SUC-004
- SUC-005
depends-on:
- 008
github-issue: ''
issue: fleet-channel-map.md
completes_issue: true
---
<!-- CLASI: Before changing code or making plans, review the SE process in CLAUDE.md -->

# Hardware acceptance on torture, Nolanet nodes and lauren

## Description

Run every case in the issue's Testing section on real hosts and record it in `docs/acceptance/011-hardware.md` (structure as `docs/acceptance/010-hardware.md`). Follow `CLAUDE.md`'s hardware rules and deploy via `scripts/deploy-host.sh`. Hosts: `torture`, `meili`, `loki`, `hodr`, `magni`, `lauren`.

See `sprint.md` Architecture and `clasi/issues/fleet-channel-map.md`.

## Acceptance Criteria

- [x] `lauren`: mbtools installed first (record method), change-log entry added to its host notes, board on `/dev/ttyACM0` seen in `mbregistry list`.
- [x] A report submitted on one host appears in `channels --reports` on all.
- [x] Two hosts reserve the same channel simultaneously: exactly one commits, the other moves on.
- [x] A host is stopped, a reservation changed, the host started: it ends with the new row.
- [x] Two partitioned hosts commit one channel each way; after rejoin `map check` on every host lists the conflict.
- [ ] All channels occupied (test-only range): oldest row over a day displaced, and refusal when none is that old.
- [x] One host left on the previous release: peering, device rows and names work everywhere; reservations among new hosts do not wait on it.
- [x] A relay's real loss measured with `scripts/radio/sweep.py`, submitted as reports, then `map_free` lists measured-clean channels first.
- [x] `GET /names/<name>` answers the reserved channel after a commit.
- [x] Virtual boards or test rows created are cleared; every host ends on a working released-or-sprint build; the document notes what was changed on each machine (build, services, test range setting, `lauren` install) and each host's README change-log is updated.
- [x] No IP addresses written to the repo.
- [ ] Full test suite passes (`uv run pytest`).

## Implementation Plan

Approach: follow sprint.md Architecture and the issue's rules exactly; decisions the issue left open are in sprint.md Design Rationale. Keep comments minimal.

## Testing

- **Existing tests to run**: the full suite (`uv run pytest`).
- **New tests to write**: The acceptance document itself; the full suite passes before and after.
- **Verification command**: `uv run pytest`
