---
status: in-progress
sprint: '011'
tickets:
- 011-001
- 011-002
- 011-003
- 011-004
- 011-005
- 011-006
- 011-007
- 011-008
- 011-009
---

# Fleet channel map: reserved robot channels and shared channel-quality reports

Design from Eric, 2026-11-14.

## Why

Measured 2026-11-14 (`captures/radio/`): micro:bit channels 2-46 sit under
the garage Wi-Fi and lose 10-65% of packets; 47-83 lose 1-3%. gopiv (12),
vevov (20) and vevav (35) have name-derived channels in the bad band. To
move a robot, every relay host, the console and the robot itself must agree
on the new channel, and something must know which channels are bad here.

## Order of work

1. **mbregistry, this issue.** Tables, messages, rules, client operations
   and command-line queries, deployed to the fleet and tested on real
   hosts. robot-console is not changed and keeps handling radio links as
   it does now. Nothing writes a channel into a robot yet.
2. **robot-console, later.** Sends loss and association reports, runs the
   "set channel" action with the robot on USB, warns about bad channels.
3. **Robot firmware, with step 2.** A stored radio-channel setting written
   over USB (pxt-nezha-diffdrive).

Step 1 must be useful and safe alone: a fleet where some hosts run the
new mbregistry and some the old one keeps working, and a console that
knows nothing about the map is unaffected.

## What exists

- `name_registry` table in `registry/store.py`: name -> (channel, group),
  `source` = `derived` or `registry`. Set with `mbrelay names set`, the
  `names_set` op, or `PUT /names/<name>` (8761). Any host can set any
  name. Left as it is in step 1.
- `registry/peering.py`: ZeroMQ PUB (7442) for live events, REQ/REP (7443)
  for the join snapshot (`{"devices": [...], "names": [...]}`); peers meet
  through `_mbregistry._tcp` mDNS. An unknown event type is logged and
  dropped, so new event types do not break old peers.
- Registered virtual boards (`register_board`, `registry/virtual.py`): a
  named board with no USB port, usable as a stand-in robot in tests.

## Fixed rules

- **Only the owner sets a robot's channel.** The owner is the registry
  whose host has a board of that name attached (a local `device` row,
  connected; virtual boards count). Reserve, commit and clear for a robot
  not attached to this host are refused with `not_owner`.
- **The channel is the resource.** The group is always the name-derived
  one and is never stored or negotiated.
- **Assignable channels are 11-83**, the range the name-derived map uses.
- **Newest version wins** for every replicated map row, on live events and
  on the join snapshot alike. A version is `(version_ts, version_host)`,
  compared as a pair.

## Database

Three new tables in the existing registry SQLite file (`devices.db`),
created with `CREATE TABLE IF NOT EXISTS` like the others.

```sql
CREATE TABLE IF NOT EXISTS channel_map (
    name          TEXT PRIMARY KEY,   -- robot name
    channel       INTEGER,            -- NULL when kind is 'none'
    kind          TEXT NOT NULL,      -- 'reserved' | 'default' | 'none'
    owner_host    TEXT,               -- host that made the reservation
    set_at        REAL,               -- when this channel was assigned
    last_seen     REAL NOT NULL,      -- newest association report
    seen_channel  INTEGER,            -- channel in that report
    version_ts    REAL NOT NULL,
    version_host  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS channel_report (
    report_id      TEXT PRIMARY KEY,  -- UUID made by the reporter
    network_mac    TEXT NOT NULL,     -- default gateway MAC, lower case
    network_label  TEXT,              -- Wi-Fi name, when known
    channel        INTEGER NOT NULL,
    loss_pct       REAL NOT NULL,     -- 0-100
    polls_sent     INTEGER NOT NULL,
    polls_lost     INTEGER NOT NULL,
    window_s       REAL NOT NULL,     -- length of the measured window
    robot          TEXT,
    relay          TEXT,
    reporter_host  TEXT NOT NULL,
    measured_at    REAL NOT NULL,     -- end of the window, reporter's clock
    received_at    REAL NOT NULL      -- this host's clock
);
CREATE INDEX IF NOT EXISTS channel_report_recent
    ON channel_report (network_mac, channel, measured_at DESC);

CREATE TABLE IF NOT EXISTS channel_meta (
    key   TEXT PRIMARY KEY,           -- 'map_rev'
    value TEXT NOT NULL
);
```

`kind` values:

- `reserved`: assigned through the reservation sequence.
- `default`: the robot was seen on its name-derived channel and nobody
  has reserved anything for it. Occupies that channel.
- `none`: the row is a tombstone. The reservation was cleared or taken by
  another robot. Occupies nothing.

Claims in progress are kept in memory only, not in the database.

`map_rev` is a counter this host increments each time a `channel_map` row
changes channel or kind. It is local, used only to tell clients "the map
changed".

## Messages between registries

All are JSON events on the existing PUB socket, in the existing envelope
(`"type"`, `"host"`).

| type | fields | sent when |
|---|---|---|
| `channel_report` | every `channel_report` column except `received_at` | a client submits a loss report |
| `map_seen` | `name`, `channel`, `seen_at` | a client submits an association report |
| `map_claim` | `claim_id`, `name`, `channel`, `claimed_at`, `displaces` (robot name or null) | the owner starts a reservation |
| `map_ack` | `claim_id` | a peer accepts a claim |
| `map_nack` | `claim_id`, `reason` (`held`, `claimed`, `recent`), `holder` | a peer refuses a claim |
| `map_release` | `claim_id` | the owner abandons a claim |
| `map_row` | one full `channel_map` row | a row is committed, cleared or displaced |

The snapshot reply gains two keys: `"map"` (every `channel_map` row) and
`"reports"` (for each network and channel, the 20 newest reports). Old
peers ignore keys they do not know.

Each registry adds `map=1` to its mDNS TXT record. A claimant only waits
for acknowledgements from peers that advertise it. The TXT record also
carries `map_rev=<n>` and one `ch.<name>=<channel>` per `reserved` row.

## Rules for storing messages

### `channel_report`

1. Reject if `channel` is outside 0-83, `loss_pct` outside 0-100, or
   `polls_sent` is under 20.
2. If `report_id` is already stored, ignore (the same report can arrive
   live and again in a snapshot).
3. If `measured_at` is more than 5 minutes ahead of this host's clock,
   store `received_at` in its place.
4. Insert. Then delete all but the 500 newest rows for that
   `(network_mac, channel)`.

Reports are stored whatever network they name; a machine that moves keeps
every network's history.

### `map_seen`

1. No row for `name`: if `channel` equals the name-derived channel, insert
   a `default` row with `set_at`, `last_seen` and `version_ts` all
   `seen_at`. Otherwise insert a `none` row with `seen_channel` set (a
   robot on a channel nobody assigned; `map check` reports it).
2. Row exists: set `last_seen` to the larger of the stored value and
   `seen_at`, and `seen_channel` to `channel` when `seen_at` is the newer.
   A `none` row becomes `default` if `channel` is the name-derived channel.
3. A `map_seen` never changes the `channel` of a `reserved` row. A
   reserved robot seen on another channel shows as a mismatch in
   `map check`.

`last_seen` and `seen_channel` merge by "larger `last_seen` wins" and do
not touch the version.

### `map_claim` (peer side)

Answer `map_nack` when any of these holds, otherwise `map_ack`:

- `held`: this host has a `reserved` or `default` row on that channel for
  a different robot, and the claim does not name that robot in
  `displaces`.
- `recent`: the claim names a robot in `displaces`, and this host's
  `last_seen` for that robot is less than one day old.
- `claimed`: this host holds another live claim for that channel that
  wins: earlier `claimed_at`, then lower host name.

On `map_ack`, remember the claim for 30 seconds or until its `map_row` or
`map_release` arrives. A remembered claim that loses to a later, winning
claim is dropped.

### `map_row`

Compare versions. Incoming newer: replace `channel`, `kind`, `owner_host`,
`set_at` and the version; merge `last_seen` as above; increment
`map_rev`. Incoming older or equal: keep the stored row. Applies
identically to rows in a join snapshot.

After two hosts that could not see each other each commit a different
robot to one channel, both rows are newer than anything the other host
had, so both survive. That is a conflict, not an error: `map check`
lists it and the affected consoles are told through `map_list`.

## Reservation sequence (owner side)

1. `map_reserve(name, channel?)`. Refuse with `not_owner` unless the
   robot is attached here. If no channel is given, take the best free one
   (see "Picking"). If none is free, take the channel of the row with the
   oldest `last_seen`, provided it is more than one day old, and name that
   robot in `displaces`. If there is none, fail with `no_channel`.
2. Publish `map_claim`.
3. Wait up to 2 seconds for an answer from every reachable peer that
   advertises `map=1`. Publish the claim a second time for peers that
   have not answered and wait 2 more seconds. A peer still silent is
   logged and treated as unreachable.
4. Any `map_nack`: publish `map_release`. If the caller named the
   channel, fail with the reason. Otherwise go to step 1 for the next
   channel, at most 5 times.
5. No refusal: return `claim_id` and `channel` to the caller. The claim is
   held for 30 seconds.
6. The caller writes the channel into the robot and reads it back (step 2
   of the order of work; in step 1 a test caller skips this).
7. `map_commit(claim_id)`: write the `reserved` row with a new version,
   write a `none` row for a displaced robot, publish both as `map_row`.
   `map_release(claim_id)` or the 30-second expiry drops the claim.

`map_clear(name)`, owner only, writes a `none` row with a new version.

## Picking a channel

- **Free:** an assignable channel with no `reserved` or `default` row and
  no live claim.
- **Current network:** the MAC address of this host's default gateway,
  read from the ARP table. No gateway: scores are unavailable and every
  channel counts as unmeasured.
- **Score:** the mean `loss_pct` of the five newest reports for that
  channel on the current network.
- **Order:** channels scoring under 5%, best first; then unmeasured
  channels in random order; then the rest, best first.

## Unchanged consumers follow reservations

`names_get`, `GET /names/<name>` and `mbrelay connect` answer the
`reserved` channel (with the name-derived group) when `channel_map` has
one, and fall back to `name_registry` as now. `names_set` and
`names_clear` keep their present behaviour in step 1.

## Client operations

On the local socket and the remote API (7440):

| op | arguments | answer |
|---|---|---|
| `channels_report` | channel, loss_pct, polls_sent, polls_lost, window_s, measured_at, robot?, relay?, network_mac?, network_label? | stored row; the registry fills in its own network when omitted |
| `channels_scores` | network_mac? | per channel: score, number of reports, newest report time, occupant |
| `channels_reports` | network_mac?, channel?, limit? | reports, newest first |
| `map_seen` | name, channel | the row |
| `map_list` | | every row, with conflicts and mismatches marked |
| `map_free` | | free channels in picking order |
| `map_reserve` | name, channel? | claim_id, channel, displaces |
| `map_commit` | claim_id | the row |
| `map_release` | claim_id | |
| `map_clear` | name | the row |

`watch` subscribers get an event whenever a map row changes.

## Command line

- `mbregistry map`: the map, with conflicts and mismatches.
- `mbregistry map check`: exit status 1 when there is a conflict, a
  mismatch, or a robot on a channel scoring 10% or worse.
- `mbregistry channels`: scores for the current network.
- `mbregistry channels --reports [--channel N] [--limit N]`: raw reports.

No command sets a channel. For testing step 1 before the console exists,
`scripts/radio/mapdrive.py` calls the client operations directly.

## Documentation

robot-console is built against this next, so the interface must be
written down as a reference, not left in docstrings:

- `docs/design/channel-map.md`: what the map is, the tables, every
  message and client operation with its exact JSON request, answer and
  error codes, the storage and merge rules, the reservation sequence with
  timings, and a worked example of each call a console makes (report
  loss, report an association, list free channels, reserve, commit,
  release, list the map).
- `docs/design/registry-api.md` and
  `docs/design/robot-console-integration.md` updated to point at it.
- `scripts/radio/README.md`: how to run the measurement harness and
  submit its results as reports. The harness must not carry hard-coded IP
  addresses (this repository is public); `captures/` stays untracked.

## Testing

Unit and integration tests follow the existing peering tests: real
loopback ZeroMQ sockets, several registries in one process.

Real hosts available for multi-machine tests:

| host | boards | state |
|---|---|---|
| `torture` | four RADIOBRIDGE relays | mbregistry running |
| Nolanet nodes `meili`, `loki`, `hodr`, `magni` | one micro:bit each | mbregistry running |
| `lauren` (Ubuntu 24.04, x86_64) | one RADIORELAY micro:bit on `/dev/ttyACM0` | **mbtools not installed**; install it first and add a change-log entry to its host notes |

Cases to run on them:

- A report submitted on one host appears in `channels --reports` on all.
- Two hosts reserve the same channel at the same moment: exactly one
  commits; the other moves to its next channel.
- A host is stopped, a reservation is changed, the host is started: it
  ends with the new row, not its old one.
- Two hosts partitioned from each other commit one channel each way; after
  they rejoin, `map check` on every host lists the conflict.
- All assignable channels occupied: a reservation takes the oldest row
  over one day old and refuses when none is that old (drive `last_seen`
  through an injected clock in the integration test; on real hosts by
  restricting the assignable range with a test-only setting).
- One host left on the previous mbtools release: peering, device rows and
  `names` still work on every host, and reservations among the new hosts
  do not wait on it.
- A relay's real loss measured with `scripts/radio/sweep.py`, submitted
  as reports, then `map_free` puts the measured-clean channels first.
- `GET /names/<name>` answers the reserved channel after a commit.

## Outside this repo, later

- pxt-nezha-diffdrive: a stored radio-channel setting, written and read
  back over the USB wire protocol, applied at boot in place of the baked
  constant.
- robot-console: loss reports every few minutes per radio link (STATUS
  polls sent and unanswered, which `connect/harvester.ts` already
  counts), association reports, the "set channel" action (reserve, write
  robot, commit), the bad-channel warning, and resolving addresses
  through the map in place of its private override.
- A copy of the reports that travels with the student.
