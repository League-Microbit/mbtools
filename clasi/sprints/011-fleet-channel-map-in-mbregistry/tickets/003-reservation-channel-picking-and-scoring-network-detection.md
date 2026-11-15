---
id: '003'
title: Reservation, channel picking and scoring, network detection
status: in-progress
use-cases:
- SUC-002
- SUC-003
depends-on:
- '002'
github-issue: ''
issue: fleet-channel-map.md
completes_issue: false
---
<!-- CLASI: Before changing code or making plans, review the SE process in CLAUDE.md -->

# Reservation, channel picking and scoring, network detection

## Description

New `channelmap.py` (reservation and picking) and `netident.py`. Implements the owner-side sequence, free-channel picking and scoring, and gateway-MAC detection.

See `sprint.md` Architecture and `clasi/issues/fleet-channel-map.md`.

## Acceptance Criteria

- [ ] `reserve(name, channel=None)`: `not_owner` unless a local connected device row or live virtual board has that name; picks the best free channel when none given; displaces the row with the oldest `last_seen` only when older than one day and names it in `displaces`; `no_channel` otherwise.
- [ ] Publishes `map_claim`, waits up to 2 s for acks from reachable `map=1` peers, republishes once and waits 2 s more, treats still-silent peers as unreachable (logged). Any nack publishes `map_release`; a named channel fails with the reason, an unnamed one retries with the next channel up to 5 times.
- [ ] Success returns `claim_id`, `channel`, `displaces`; claim held 30 s; `commit(claim_id)` writes the `reserved` row and a `none` tombstone for a displaced robot with new versions and publishes both as `map_row`; `release` and expiry drop the claim; expired or unknown claims fail with `claim_expired` / `unknown_claim`.
- [ ] `clear(name)` (owner only) writes a `none` row with a new version and publishes it.
- [ ] Picking: assignable range 11-83 (overridable with `MBREGISTRY_CHANNEL_RANGE=lo-hi`, test only); free = no reserved/default row and no live claim; score = mean `loss_pct` of the five newest reports on the current network; order = under 5% best first, unmeasured random, rest best first.
- [ ] `netident.current_network()` returns the default gateway MAC (lower case) from the ARP table on Linux and macOS, `None` on Windows or when no gateway; failure never raises.
- [ ] Integration tests: two registries reserving the same channel simultaneously (exactly one commits, the other moves on); all channels occupied with clock-driven `last_seen` (oldest over a day taken, refusal when none is that old); displacement tombstone; nack retry limit; silent peer timing with an injected short timeout; netident parsing tested on canned `arp`/`ip neigh` output.
- [ ] Full test suite passes (`uv run pytest`).

## Implementation Plan

Approach: follow sprint.md Architecture and the issue's rules exactly; decisions the issue left open are in sprint.md Design Rationale. Keep comments minimal.

## Testing

- **Existing tests to run**: the full suite (`uv run pytest`).
- **New tests to write**: tests/registry/channelmap/ and tests/registry/test_netident.py.
- **Verification command**: `uv run pytest`
