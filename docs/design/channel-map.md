# Fleet channel map

Interface reference for the channel map in `mbregistry`. It is written so a
client (robot-console, a test script, another tool) can be built without
reading the Python. Every JSON example in this file is run against a live
loopback registry by `tests/registry/docs_channel_map/test_channel_map_doc.py`:
the keys and value types of each documented answer must match what the
registry sends. Values that change from run to run (ids, timestamps, the
channel a reservation picks) are shown with sample values.

## 1. What the map is, and the order of work

Micro:bit radio channels 2-46 sit under the garage Wi-Fi and lose 10-65% of
packets; 47-83 lose 1-3%. A robot's channel used to follow from its name alone.
The channel map lets the fleet agree on a different channel for a robot, and
collects measured loss per channel so a good channel can be chosen.

It holds three things, all replicated between registries:

- **The map**: robot name to channel. A robot has at most one row.
- **Loss reports**: measured packet loss per channel, per network.
- **Claims**: short-lived, in-memory holds on a channel while a robot is being
  moved. Claims are not stored and are not visible to clients except through
  their effects (`map_free`, `held`, `claimed`).

Order of work:

1. **mbregistry (this document, implemented).** Tables, peer messages, rules,
   client operations and command-line queries. Nothing writes a channel into a
   robot. `scripts/radio/mapdrive.py` drives the client operations for
   testing.
2. **robot-console (next).** Sends loss and association reports, runs the "set
   channel" action with the robot on USB, warns about bad channels.
3. **Robot firmware, with step 2.** A stored radio-channel setting written over
   USB.

A console that knows nothing about the map is unaffected, and a fleet with
some hosts on the previous mbtools release keeps working (section 14).

## 2. Fixed rules

- **Only the owner sets a robot's channel.** The owner is the registry whose
  host has a board of that name attached: a local device row that is connected
  (a registered virtual board counts). `map_reserve`, `map_commit` and
  `map_clear` for any other robot are refused with `not_owner`. The name is
  matched case-insensitively against the board's device name or the name read
  from its chip.
- **The channel is the resource.** Two robots must not hold one channel. The
  radio group is always the name-derived one and is never stored or
  negotiated.
- **Assignable channels are 11-83**, the range the name-derived map uses.
  `map_reserve` with a channel outside the range fails with
  `channel_out_of_range`. (Reports and association reports accept 0-83, because
  they describe what was measured or heard, not what may be assigned.)
- **The newest version wins** for every replicated map row, on live events and
  on the join snapshot alike. A version is the pair `(version_ts,
  version_host)`, compared as a pair: timestamp first, then host name.

## 3. Tables

Three tables in the registry's SQLite file (`devices.db`), created with
`CREATE TABLE IF NOT EXISTS`.

### 3.1 `channel_map`

One row per robot name.

| column | type | meaning |
|---|---|---|
| `name` | TEXT, primary key | robot name |
| `channel` | INTEGER | assigned channel; NULL when `kind` is `none` |
| `kind` | TEXT | `reserved`, `default` or `none` (below) |
| `owner_host` | TEXT | host that made the reservation; NULL for `default` and `none` rows |
| `set_at` | REAL | when this channel was assigned (or the row was cleared); registry clock, seconds since the epoch |
| `last_seen` | REAL | newest association report, as the reporter stated it |
| `seen_channel` | INTEGER | channel in that report; NULL if the robot was never reported |
| `version_ts` | REAL | version, part one |
| `version_host` | TEXT | version, part two: the host that wrote this version |
| `radio_group` | INTEGER | radio group reserved with `channel`; NULL means the group the name derives |
| `seen_group` | INTEGER | radio group in the newest association report; NULL if the reporter did not say |

A row from a registry older than the two group columns arrives without them and
is stored with NULL.

`kind`:

- `reserved`: assigned through the reservation sequence (section 7).
- `default`: the robot was reported on its name-derived channel and nobody has
  reserved anything for it. It occupies that channel.
- `none`: a tombstone. The reservation was cleared, or taken over by another
  robot. It occupies nothing. A robot reported on a channel nobody assigned,
  with no row, also gets a `none` row (with `seen_channel` set).

A channel is **occupied** when a `reserved` or `default` row names it.

Rows over the wire and in `map_list` carry exactly these eleven columns;
`map_list` and the `watch` event add `conflict` and `mismatch` (section 10.8).

### 3.2 `channel_report`

One row per loss measurement.

| column | type | meaning |
|---|---|---|
| `report_id` | TEXT, primary key | UUID made by the reporter (32 hex digits) |
| `network_mac` | TEXT | MAC address of the default gateway of the network measured on, lower case, `aa:bb:cc:dd:ee:ff` |
| `network_label` | TEXT | Wi-Fi name, when known; otherwise null |
| `channel` | INTEGER | channel measured, 0-83 |
| `loss_pct` | REAL | 0-100 |
| `polls_sent` | INTEGER | packets sent in the window; at least 20 |
| `polls_lost` | INTEGER | packets with no answer |
| `window_s` | REAL | length of the measured window in seconds |
| `robot` | TEXT | robot measured, if any |
| `relay` | TEXT | relay used, if any |
| `reporter_host` | TEXT | registry that first received the report |
| `measured_at` | REAL | end of the window, reporter's clock |
| `received_at` | REAL | when this registry stored it, this registry's clock |

Reports are kept for every network, whichever network the registry is on now.
A machine that moves keeps every network's history. Only the 500 newest per
`(network_mac, channel)` are kept.

### 3.3 `channel_meta`

`key` / `value` text pairs. One key, `map_rev`: a counter this registry
increments each time a `channel_map` row changes channel or kind. It is local
(not replicated) and only tells clients "the map changed". It is advertised in
the mDNS record (section 5.4).

## 4. Network identity

Loss depends on the network, so reports and scores are keyed by network. The
network is the **MAC address of the default gateway**, lower case and
zero-padded:

- macOS: the gateway address from `route -n get default`, then its MAC from
  `arp -n <gateway>`.
- Linux: the gateway from `ip route show default`, then its MAC from `ip neigh
  show <gateway>` (falling back to `arp -n <gateway>`).
- Windows: never known.

The Wi-Fi name (`network_label`) comes from `networksetup` on macOS and
`iwgetid -r` on Linux, when it is cheaply available.

The network is **unknown** when there is no default route, the gateway has no
neighbour entry yet, a command is missing or fails, or on Windows. Then:

- `channels_report` without `network_mac` fails with `invalid_request`
  (`network_mac omitted and the current network is unknown`). Pass
  `network_mac` yourself to report anyway.
- `channels_scores` without `network_mac` answers `"network_mac": null` and
  every channel scores `null` (unmeasured).
- Picking treats every channel as unmeasured.

The registry looks the network up on each call that needs it; it is not cached,
so a machine that moves to another network follows at once.

## 5. Messages between registries

All are JSON objects on the existing ZeroMQ PUB socket (port 7442), in the
existing envelope: `"type"` and `"host"` (the sending registry's host name) plus
the fields below. An event type a registry does not know is logged and dropped,
so new types do not break older peers.

### 5.1 Events

`channel_report`: sent when a client submits a loss report. Every
`channel_report` column except `received_at`.

```json peer channel_report
{"type": "channel_report", "host": "alpha", "report_id": "0b7a3c5f1d2e4a68b9c0d1e2f3a4b5c6", "network_mac": "aa:bb:cc:dd:ee:01", "network_label": null, "channel": 63, "loss_pct": 2.5, "polls_sent": 120, "polls_lost": 3, "window_s": 300.0, "robot": "gopiv", "relay": "pugit", "reporter_host": "alpha", "measured_at": 1000000.0}
```

`map_seen`: sent when a client submits an association report.

```json peer map_seen
{"type": "map_seen", "host": "alpha", "name": "gopiv", "channel": 12, "seen_at": 1000000.0, "group": null}
```

`map_claim`: sent by the owner when it starts a reservation. `displaces` is the
name of the robot whose old row the claim would replace, or null.

```json peer map_claim
{"type": "map_claim", "host": "alpha", "claim_id": "6fdd1ec33deb4e30aef18f5caaf46a35", "name": "gopiv", "channel": 63, "claimed_at": 1000000.0, "displaces": null}
```

`map_ack`: a peer accepts a claim.

```json peer map_ack
{"type": "map_ack", "host": "beta", "claim_id": "6fdd1ec33deb4e30aef18f5caaf46a35"}
```

`map_nack`: a peer refuses a claim. `reason` is `held`, `claimed` or `recent`;
`holder` is the robot in the way.

```json peer map_nack
{"type": "map_nack", "host": "beta", "claim_id": "6fdd1ec33deb4e30aef18f5caaf46a35", "reason": "held", "holder": "gopiv"}
```

`map_release`: the owner abandons a claim.

```json peer map_release
{"type": "map_release", "host": "alpha", "claim_id": "642656d5df9b456ba92c7b81b47d3201"}
```

`map_row`: one full `channel_map` row. Sent when a row is committed, cleared or
displaced.

```json peer map_row
{"type": "map_row", "host": "alpha", "name": "gopiv", "channel": 63, "kind": "reserved", "owner_host": "alpha", "set_at": 1000000.0, "last_seen": 1000000.0, "seen_channel": 12, "version_ts": 1000000.000001, "version_host": "alpha", "radio_group": null, "seen_group": null}
```

### 5.2 Join snapshot

A registry that connects to a peer fetches that peer's snapshot (REQ/REP, port
7443). The reply is the existing `{"devices": [...], "names": [...]}` plus two
keys. Registries without the map do not send them, and ignore them when they
receive them.

- `"map"`: every `channel_map` row (the eleven columns).
- `"reports"`: for each network and channel, the 20 newest reports, with all
  thirteen columns including `received_at`.

```json snapshot map_snapshot
{"map": [{"name": "gopiv", "channel": 63, "kind": "reserved", "owner_host": "alpha", "set_at": 1000000.0, "last_seen": 1000000.0, "seen_channel": 12, "version_ts": 1000000.000001, "version_host": "alpha", "radio_group": null, "seen_group": null}], "reports": [{"report_id": "0b7a3c5f1d2e4a68b9c0d1e2f3a4b5c6", "network_mac": "aa:bb:cc:dd:ee:01", "network_label": null, "channel": 63, "loss_pct": 2.5, "polls_sent": 120, "polls_lost": 3, "window_s": 300.0, "robot": "gopiv", "relay": "pugit", "reporter_host": "alpha", "measured_at": 1000000.0, "received_at": 1000000.0}]}
```

Rows and reports in a snapshot go through the same rules as live events
(section 6).

### 5.3 Who is waited on

A claimant waits only for peers that advertise `map=1` in their mDNS record and
are currently reachable. A peer that does not advertise it (an older release) is
never waited on.

### 5.4 mDNS TXT record

Each registry with the map adds these keys to its `_mbregistry._tcp` record:

| key | value |
|---|---|
| `map` | `1` |
| `map_rev` | the local `map_rev` counter, as text |
| `ch.<name>` | the channel of each `reserved` row, as text |

At most **40** `ch.<name>` keys are advertised (the first 40 `reserved` rows by
name), so the record stays small. The record is re-announced when the map
changes. The `ch.` keys are a convenience for tools that only browse mDNS; they
are not the source of truth, and nothing in the registry reads them.

```json txt txt_record
{"map": "1", "map_rev": "3", "ch.gopiv": "63"}
```

## 6. Storage and merge rules

### 6.1 `channel_report`

1. Reject the report if `channel` is outside 0-83, `loss_pct` outside 0-100, or
   `polls_sent` is under 20. From a client this is `invalid_request`; from a peer
   it is logged and dropped.
2. If `report_id` is already stored, ignore it (the same report can arrive live
   and again in a snapshot). A client submitting a duplicate gets `"stored":
   false`.
3. If `measured_at` is more than 5 minutes ahead of this registry's clock, store
   `received_at` in its place.
4. Insert, then delete all but the 500 newest rows for that `(network_mac,
   channel)`.

### 6.2 `map_seen`

1. No row for `name`: if `channel` equals the name-derived channel, insert a
   `default` row with `set_at`, `last_seen` and `version_ts` all `seen_at`.
   Otherwise insert a `none` row with `seen_channel` set (a robot on a channel
   nobody assigned; `mbregistry map check` reports it).
2. Row exists: set `last_seen` to the larger of the stored value and `seen_at`,
   and `seen_channel` to `channel` when `seen_at` is the newer. A `none` row
   becomes `default` if `channel` is the name-derived channel.
   `seen_group` follows `group`; a report without one keeps the known group
   while the channel is the same and clears it when the channel changed.
3. A `map_seen` never changes the `channel` of a `reserved` row. A reserved robot
   heard on another channel is a mismatch (section 10.8).

`last_seen` and `seen_channel` merge by "larger `last_seen` wins" and do not
touch the version.

### 6.3 `map_claim` (peer side)

Answer `map_nack` when any of these holds, otherwise `map_ack`:

- `held`: this registry has a `reserved` or `default` row on that channel for a
  different robot, and the claim does not name that robot in `displaces`.
- `recent`: the claim names a robot in `displaces`, and this registry's
  `last_seen` for that robot is less than one day old.
- `claimed`: this registry holds another live claim for that channel that wins:
  earlier `claimed_at`, then lower host name.

On `map_ack`, remember the claim for 30 seconds or until its `map_row` or
`map_release` arrives. A remembered claim that loses to a later, winning claim
is dropped. A repeated `map_claim` with a known `claim_id` is answered with
`map_ack` again.

### 6.4 `map_row`

Compare versions as the pair `(version_ts, version_host)`. Incoming newer:
replace `channel`, `kind`, `owner_host`, `set_at` and the version; merge
`last_seen` as above; increment `map_rev`. Incoming older or equal: keep the
stored row (only a newer `last_seen` is taken). The same rule applies to rows in
a join snapshot. A remembered claim for that robot is dropped when its row
arrives.

After two registries that could not see each other each commit a different
robot to one channel, both rows are newer than anything the other had, so both
survive. That is a **conflict**, not an error: `mbregistry map check` lists it,
and `map_list` marks both rows.

## 7. Reservation sequence

The owner side. A console calls `map_reserve`, writes the channel into the robot
over USB, then calls `map_commit`.

```mermaid
sequenceDiagram
    participant C as Console
    participant A as Owner registry
    participant P as Peer registries (map=1)
    C->>A: map_reserve {name, channel?, group?}
    Note over A: not owner: not_owner<br/>pick a channel (section 8)
    A->>P: map_claim
    P-->>A: map_ack / map_nack
    Note over A: wait up to 2 s for every reachable peer
    A->>P: map_claim (again, silent peers only)
    P-->>A: map_ack / map_nack
    Note over A: wait up to 2 s more<br/>a peer still silent is treated as unreachable
    alt any map_nack
        A->>P: map_release
        Note over A: channel named: fail with the reason<br/>otherwise next channel, up to 5 attempts
    else no refusal
        A-->>C: claim_id, channel, displaces
        Note over A: claim held 30 s
        C->>C: write the channel into the robot, read it back
        C->>A: map_commit {claim_id}
        A->>P: map_row (reserved row)
        A->>P: map_row (none row for the displaced robot, if any)
        A-->>C: the reserved row
    end
    opt the write fails
        C->>A: map_release {claim_id}
        A->>P: map_release
    end
```

In words:

1. `map_reserve(name, channel?, group?)`. `group` is stored with the channel at commit. Refuse with `not_owner` unless the robot is
   attached here. A named channel is checked against the range
   (`channel_out_of_range`) and against this registry's own rows and live claims
   (`held`, `claimed`). With no channel, take the best free one (section 8). If
   none is free, take the channel of the `reserved` or `default` row with the
   oldest `last_seen`, provided that is more than one day old, and name that
   robot in `displaces`. If there is none, fail with `no_channel`.
2. Publish `map_claim`.
3. Wait up to **2 seconds** for an answer from every reachable peer that
   advertises `map=1`. Publish the claim a second time for peers that have not
   answered and wait **2 more seconds**. A peer still silent is logged and
   treated as unreachable. The wait ends early on any `map_nack`, or when
   every peer has answered.
4. Any `map_nack`: publish `map_release`. If the caller named the channel, fail
   with the reason (`held`, `claimed` or `recent`, with `holder`). Otherwise go
   to step 1 for the next channel, **at most 5 attempts**; after the fifth
   refusal the answer is `no_channel`.
5. No refusal: answer `claim_id`, `channel` and `displaces`. The claim is held
   for **30 seconds**, counted from the moment the attempt began. With a silent
   peer an attempt takes up to 4 seconds, so a caller has about **26 seconds**
   to write the robot and commit. With no silent peers it has nearly all 30.
6. The caller writes the channel into the robot and reads it back.
7. `map_commit(claim_id)`: write the `reserved` row with a new version, write a
   `none` row for a displaced robot, publish both as `map_row`. Commit checks
   again that the robot is still attached here and that nobody holds the channel
   (`not_owner`, `held`). A claim after its 30 seconds is `claim_expired`. A
   claim this registry never made (or has forgotten) is `unknown_claim`.
   `map_release(claim_id)` drops a claim at once.

`map_clear(name)`, owner only, writes a `none` row with a new version and
publishes it as `map_row`.

Two consoles that reserve the same channel at the same moment on different
registries: both claims are published; the peers (and each claimant, for the
other's claim) keep the one with the earlier `claimed_at`, then the lower host
name. The loser receives `map_nack` with `claimed`, moves to its next channel
(or fails, if it named one).

## 8. Picking a channel and scoring

- **Free:** an assignable channel (11-83) with no `reserved` or `default` row and
  no live claim, whether this registry made the claim or a peer did.
- **Score:** the mean `loss_pct` of the **five** newest reports for that channel
  on the current network (section 4). A channel with no reports on this network
  scores `null`: it is **unknown**, not bad.
- **Order** of `map_free` and of the automatic pick: channels scoring under 5%,
  best first; then unmeasured channels in random order; then the rest, best first.

`channels_scores` answers one row per assignable channel with the score, the
number of reports it used (at most 5), the time of the newest, and the occupant
(the first robot holding the channel, or null).

`mbregistry map check` treats a robot on a channel that scores 10% or worse as a
problem.

## 9. Reaching the registry

Both transports speak **newline-delimited JSON**, UTF-8: one request object per
line, one answer object per line, in order. A connection may carry any number of
requests. The two transports serve the same channel map operations, with the
same requests and answers.

**Local socket.** A Unix domain socket (a named pipe on Windows). The path:

- a daemon running as root (the system service): `/run/mbregistry/api.sock` on
  Linux, `/var/run/mbregistry/api.sock` on macOS;
- a daemon running as a user: `$XDG_RUNTIME_DIR/mbregistry/api.sock` on Linux
  (or `~/.cache/mbregistry/api.sock` when that is unset), `~/Library/Application
  Support/mbregistry/api.sock` on macOS;
- Windows: `\\.\pipe\mbregistry`.

A client looks for the user's daemon first, then the system one, and honours the
`MBREGISTRY_SOCKET` environment variable. The local socket has no
authentication.

**Remote API.** TCP, port **7440** by default, on the registry's own host. Same
framing. When the registry is started with an auth token, the first line must be
`{"token": "<token>"}` and is answered `{"ok": true}` (or `{"ok": false, "code":
"unauthorized", ...}` and the connection closes); every line after it is an
ordinary request. The remote API only knows the registry's own state; it does
not forward to other hosts. The map itself is replicated, so any registry can
accept reports, answer reads and take `map_seen`; only the registry that owns a
robot can reserve, commit or clear it (section 10).

Python: `mbtools.registry.client.RegistryClient(socket_path)` for the local
socket and `mbtools.registry.remote_client.RemoteRegistryClient(host, 7440)`
for the remote API both offer the methods named in section 10 and raise
`ChannelMapClientError` (a `RegistryClientError`) with `.code`, `.message` and
`.holder` for a refusal.

### 9.1 Errors

Every refusal has the same shape. `holder` is present only when a robot is in the
way (`held`, `claimed`, `recent`).

```json
{"ok": false, "code": "held", "error": "channel 63 held by gopiv", "holder": "gopiv"}
```

| code | meaning |
|---|---|
| `not_owner` | the robot is not attached to this registry's host |
| `no_channel` | `map_reserve` found no channel after 5 attempts, or none free and none old enough to displace |
| `held` | a named channel is occupied by another robot (`holder`) |
| `claimed` | a named channel has another live claim (`holder` is the claimant) |
| `recent` | a peer refused because the robot to displace was seen in the last day |
| `claim_expired` | the claim's 30 seconds passed before `map_commit` |
| `unknown_claim` | no such claim on this registry |
| `channel_out_of_range` | `map_reserve` named a channel outside the assignable range |
| `no_channel_map` | this registry runs without a channel map |
| `invalid_request` | missing or malformed argument, value out of range, or an unknown `op` (what a registry from before the map answers to every operation here) |
| `unauthorized` | remote API with a token: the first line did not carry it |

## 10. Client operations

Each operation is a request object with `"op"`, answered by one object with
`"ok": true` plus the fields shown, or the error shape above. Arguments marked
`?` are optional. Numbers may be integers or decimals where a decimal makes
sense; `channel` and counts must be whole numbers.

### 10.1 `channels_report`

Submit a loss measurement. Arguments: `channel`, `loss_pct`, `polls_sent`,
`polls_lost`, `window_s`, `measured_at?` (default: now), `robot?`, `relay?`,
`network_mac?`, `network_label?`, `report_id?` (default: a new UUID; reuse it to
make a retry harmless). When `network_mac` is omitted the registry fills in its
own network and Wi-Fi name. The answer's `stored` is false for a duplicate
`report_id`. The report is replicated to every peer.

Errors: `invalid_request`, `no_channel_map`.

```json request report_loss
{"op": "channels_report", "channel": 63, "loss_pct": 2.5, "polls_sent": 120, "polls_lost": 3, "window_s": 300.0, "robot": "gopiv", "relay": "pugit"}
```

```json answer report_loss
{"ok": true, "stored": true, "report": {"report_id": "68db7a2764b048f29d022c6ed7e39d4b", "network_mac": "aa:bb:cc:dd:ee:01", "network_label": null, "channel": 63, "loss_pct": 2.5, "polls_sent": 120, "polls_lost": 3, "window_s": 300.0, "robot": "gopiv", "relay": "pugit", "reporter_host": "alpha", "measured_at": 1000000.0, "received_at": 1000000.0}}
```

A report that breaks a rule of section 6.1:

```json request err_invalid
{"op": "channels_report", "channel": 63, "loss_pct": 2.5, "polls_sent": 5, "polls_lost": 0, "window_s": 10.0}
```

```json answer err_invalid
{"ok": false, "code": "invalid_request", "error": "polls_sent under 20"}
```

### 10.2 `map_seen`

Record that a robot was heard on a channel (an association report). Arguments:
`name`, `channel` (0-83), `seen_at?` (default: now), `group?` (0-255). Answers the robot's row
after the merge of section 6.2. Replicated to every peer.

Errors: `invalid_request` (channel outside 0-83), `no_channel_map`.

```json request report_assoc
{"op": "map_seen", "name": "gopiv", "channel": 12}
```

```json answer report_assoc
{"ok": true, "row": {"name": "gopiv", "channel": 12, "kind": "default", "owner_host": null, "set_at": 1000000.0, "last_seen": 1000000.0, "seen_channel": 12, "version_ts": 1000000.0, "version_host": "alpha", "radio_group": null, "seen_group": null}}
```

### 10.3 `channels_scores`

Scores per assignable channel. Argument: `network_mac?`; omitted means the
registry's current network. The answer carries the network used (null when
unknown) and one row per channel 11-83 (shortened below).

Errors: `no_channel_map`.

```json request scores
{"op": "channels_scores"}
```

```json answer scores
{"ok": true, "network_mac": "aa:bb:cc:dd:ee:01", "scores": [{"channel": 11, "score": null, "reports": 0, "newest": null, "occupant": null}, {"channel": 12, "score": null, "reports": 0, "newest": null, "occupant": "gopiv"}, {"channel": 63, "score": 2.5, "reports": 1, "newest": 1000000.0, "occupant": null}]}
```

### 10.4 `channels_reports`

Stored reports, newest first. Arguments, all optional: `network_mac`, `channel`,
`limit`. **Omitting `network_mac` returns the reports of every network**, unlike
`channels_scores`, which defaults to the current one.

Errors: `invalid_request` (negative `limit`), `no_channel_map`.

```json request reports
{"op": "channels_reports", "channel": 63, "limit": 5}
```

```json answer reports
{"ok": true, "reports": [{"report_id": "68db7a2764b048f29d022c6ed7e39d4b", "network_mac": "aa:bb:cc:dd:ee:01", "network_label": null, "channel": 63, "loss_pct": 2.5, "polls_sent": 120, "polls_lost": 3, "window_s": 300.0, "robot": "gopiv", "relay": "pugit", "reporter_host": "alpha", "measured_at": 1000000.0, "received_at": 1000000.0}]}
```

### 10.5 `map_free`

Free channels in picking order (section 8). No arguments. Errors:
`no_channel_map`.

```json request free
{"op": "map_free"}
```

```json answer free
{"ok": true, "channels": [63, 40, 79, 72, 76, 26, 29, 33]}
```

### 10.6 `map_reserve`

Claim a channel. Arguments: `name`, `channel?`. Without `channel` the registry
picks (and may name a robot in `displaces`); with it, that channel or an error.
The call blocks for up to a few seconds while peers answer (section 7).

Errors: `not_owner`, `channel_out_of_range`, `held`, `claimed`, `recent`,
`no_channel`, `invalid_request`, `no_channel_map`.

```json request reserve
{"op": "map_reserve", "name": "gopiv"}
```

```json answer reserve
{"ok": true, "claim_id": "898a6677d7734727a07fee28d14c5853", "channel": 63, "displaces": null}
```

Named channel taken by another robot, answered without asking peers:

```json request err_held
{"op": "map_reserve", "name": "vevov", "channel": 63}
```

```json answer err_held
{"ok": false, "code": "held", "error": "channel 63 held by gopiv", "holder": "gopiv"}
```

A claim in flight on that channel (here by `vevov`):

```json request reserve_named
{"op": "map_reserve", "name": "vevov", "channel": 40}
```

```json answer reserve_named
{"ok": true, "claim_id": "63e0f49e19a54898a6bab60675ea048c", "channel": 40, "displaces": null}
```

```json request err_claimed
{"op": "map_reserve", "name": "vevav", "channel": 40}
```

```json answer err_claimed
{"ok": false, "code": "claimed", "error": "channel 40 claimed by vevov", "holder": "vevov"}
```

```json request release_named
{"op": "map_release", "claim_id": "63e0f49e19a54898a6bab60675ea048c"}
```

```json answer release_named
{"ok": true, "released": true}
```

A robot attached somewhere else, and a channel outside 11-83:

```json request err_not_owner
{"op": "map_reserve", "name": "zetuv"}
```

```json answer err_not_owner
{"ok": false, "code": "not_owner", "error": "zetuv is not attached to this host"}
```

```json request err_range
{"op": "map_reserve", "name": "vevov", "channel": 5}
```

```json answer err_range
{"ok": false, "code": "channel_out_of_range", "error": "channel 5 outside 11-83"}
```

`recent` has the same shape as `held`; it comes only from a peer, when an
automatic reservation would displace a robot that was seen in the last day.

### 10.7 `map_commit`, `map_release`, `map_clear`

`map_commit(claim_id)` writes the `reserved` row and answers it (with the
version it was written under). The row the robot had before is replaced, and a
displaced robot gets a `none` row. Errors: `unknown_claim`, `claim_expired`,
`not_owner`, `held`, `invalid_request`, `no_channel_map`.

```json request commit
{"op": "map_commit", "claim_id": "898a6677d7734727a07fee28d14c5853"}
```

```json answer commit
{"ok": true, "row": {"name": "gopiv", "channel": 63, "kind": "reserved", "owner_host": "alpha", "set_at": 1000000.0, "last_seen": 1000000.0, "seen_channel": null, "version_ts": 1000000.000001, "version_host": "alpha", "radio_group": null, "seen_group": null}}
```

`map_release(claim_id)` drops one of this registry's own claims. `released` is
false when the claim is unknown, already released or expired, or belongs to
another registry; that is not an error. Errors: `invalid_request`,
`no_channel_map`.

```json request release
{"op": "map_release", "claim_id": "cc2e1037f2e4499bb61c3b7f2aaee251"}
```

```json answer release
{"ok": true, "released": false}
```

(The claim was never made on this registry, so nothing was released.)

A claim that is not known, and one whose 30 seconds have passed:

```json request err_unknown_claim
{"op": "map_commit", "claim_id": "00000000000000000000000000000000"}
```

```json answer err_unknown_claim
{"ok": false, "code": "unknown_claim", "error": "unknown claim 00000000000000000000000000000000"}
```

```json request reserve_for_expiry
{"op": "map_reserve", "name": "vevov"}
```

```json answer reserve_for_expiry
{"ok": true, "claim_id": "69d599c199ee48b0ae587efd39089bb0", "channel": 64, "displaces": null}
```

```json request err_expired advance=31
{"op": "map_commit", "claim_id": "69d599c199ee48b0ae587efd39089bb0"}
```

```json answer err_expired
{"ok": false, "code": "claim_expired", "error": "claim 69d599c199ee48b0ae587efd39089bb0 expired"}
```

(This registry remembers the last 100 claims of its own that expired; an older
one answers `unknown_claim`.)

`map_clear(name)`: owner only. Gives the robot no channel by writing a `none`
row, and answers it. Errors: `not_owner`, `invalid_request`, `no_channel_map`.

```json request clear
{"op": "map_clear", "name": "gopiv"}
```

```json answer clear
{"ok": true, "row": {"name": "gopiv", "channel": null, "kind": "none", "owner_host": null, "set_at": 1000031.0, "last_seen": 1000000.0, "seen_channel": null, "version_ts": 1000031.0, "version_host": "alpha", "radio_group": null, "seen_group": null}}
```

### 10.8 `map_list`

Every row, sorted by name, each with two more fields. No arguments.

- `conflict`: true when another `reserved` or `default` row holds the same
  channel.
- `mismatch`: true when a `reserved` robot was last heard on a channel or group
  other than its own (groups compare only when both are known), or when a `none` row has a `seen_channel` (a robot heard that has no
  assigned channel).

A commit sets `last_seen` to now (the caller has just talked to the robot) and
forgets the old `seen_channel`, so a robot just committed to a new channel shows
no mismatch, and a fresh age, until it is next heard on some other channel. A
clear or displacement also forgets `seen_channel`, so a cleared robot shows no
mismatch; a later `map_seen` on a channel that is not its name-derived one raises
it again, and one on the derived channel turns the row into `default`. A
`default` row never shows a mismatch, whatever channel it was heard on.

```json request list
{"op": "map_list"}
```

```json answer list
{"ok": true, "rows": [{"name": "gopiv", "channel": 63, "kind": "reserved", "owner_host": "alpha", "set_at": 1000000.0, "last_seen": 1000000.0, "seen_channel": null, "version_ts": 1000000.000001, "version_host": "alpha", "radio_group": null, "seen_group": null, "conflict": false, "mismatch": false}]}
```

### 10.9 A registry without the map

A registry started without the map answers every operation above with:

```json request err_no_map nomap
{"op": "map_list"}
```

```json answer err_no_map
{"ok": false, "code": "no_channel_map", "error": "this registry runs without a channel map"}
```

### 10.10 `watch`

`{"op": "watch"}` is the existing event subscription (same on both transports).
After the acknowledgement, every change to a map row on this registry arrives as
one line, whether the change was made here or arrived from a peer. The event is
the row with `conflict` and `mismatch` and the envelope fields `"type":
"map_row"` and `"host"` (this registry).

```json request watch
{"op": "watch"}
```

```json answer watch
{"ok": true}
```

```json event watch_event
{"type": "map_row", "host": "alpha", "name": "gopiv", "channel": 12, "kind": "default", "owner_host": null, "set_at": 1000000.0, "last_seen": 1000000.0, "seen_channel": 12, "version_ts": 1000000.0, "version_host": "alpha", "radio_group": null, "seen_group": null, "conflict": false, "mismatch": false}
```

The event fires when a row is created, when its `channel`, `kind` or
`seen_channel` or `seen_group` changes, and on every commit or clear. It does **not** fire for a
bare `last_seen` refresh (a robot heard again on the same channel). Loss reports
do not fire it. An event published after the acknowledgement is received is never missed. A
client that wants a point-in-time view calls `map_list` first, then watches.

## 11. Existing name lookups follow reservations

`names_get`, `GET /names/<name>` (the console-compatible HTTP API, port 7445 by default) and
`mbrelay connect` answer a robot's **reserved** channel, with the name-derived
group, when the map has a `reserved` row for it. `source` is `"registry"`. With
no reserved row they answer from the name registry as before. `names_set` and
`names_clear` are unchanged. Neither a `default` row nor a `none` row changes a
lookup.

## 12. Command line

All three read the local registry (`--socket PATH` to choose another; `--json`
for machine-readable output).

`mbregistry map` lists the map with conflicts and mismatches:

```text cli map
NAME   CHANNEL  GROUP  KIND      OWNER  LAST SEEN  STATUS
-----  -------  -----  --------  -----  ---------  ----------------------
gopiv  63       30     reserved  alpha  2h ago     MISMATCH (heard on 12)
```

`mbregistry map check` prints one line per problem and exits 1 when there is a
conflict, a mismatch, or a robot on a channel scoring 10% or worse; otherwise it
prints `channel map ok: no conflicts, mismatches or poor channels` and exits 0.

```text cli check
mismatch: gopiv is on channel 63 but was heard on 12
```

`mbregistry channels` shows the scores for the current network (an excerpt:
every assignable channel is listed):

```text cli scores
CHANNEL  LOSS     REPORTS  NEWEST  OCCUPANT
-------  -------  -------  ------  --------
61       unknown  0        -       -
62       unknown  0        -       -
63       2.5%     1        2h ago  gopiv
64       unknown  0        -       -
```

`mbregistry channels --reports [--channel N] [--limit N]` shows raw reports,
newest first, across all networks:

```text cli reports
MEASURED  CHANNEL  LOSS  LOST/SENT  ROBOT  RELAY  REPORTER  NETWORK
--------  -------  ----  ---------  -----  -----  --------  -----------------
2h ago    63       2.5%  3/120      gopiv  pugit  alpha     aa:bb:cc:dd:ee:01
```

No command sets a channel. `scripts/radio/mapdrive.py` calls the client
operations from the command line for testing, and can submit a
`scripts/radio/sweep.py` result as reports (see `scripts/radio/README.md`).

## 13. Test-only setting

`MBREGISTRY_CHANNEL_RANGE=<low>-<high>` (for example `70-73`) in the registry's
environment restricts the assignable range, so a test can fill every channel
with a few robots. Both ends must be within 0-83 with `low <= high`; an invalid
value is ignored with a warning. Leave it unset in production.

## 14. Mixed versions

- A registry from before the map ignores the new event types (they are logged and
  dropped) and the extra snapshot keys. Its peering, device rows and names keep
  working.
- It does not advertise `map=1`, so a claimant never waits for it. Reservations
  among the new registries do not slow down for it.
- It cannot veto a claim. A robot on a channel that only the old registry's
  name table knows about is not protected; the map covers only what the new
  registries know.
- Asking it a channel map operation gives `invalid_request` (unknown `op`).
- A console that knows nothing about the map keeps using `names_get`, which now
  follows reservations (section 11).

## 15. What a console does

A console talks to the registry on the machine it runs on (local socket), for
every call except `not_owner`, below. The examples run in the order a console
would make them; they are the same ones verified above.

**Report loss, every few minutes per radio link.** Count the STATUS polls sent
and unanswered over the window, then send `channels_report` (10.1). Leave out
`network_mac` and the registry fills in its own; if its network is unknown it
refuses with `invalid_request`, and the console should hold the report and try
again. Send `polls_sent` of at least 20, or the report is refused. Give each
report a `report_id` so a retry after a timeout is harmless.

**Report an association.** Whenever the console sees a robot answer on a
channel, send `map_seen` (10.2). It is cheap and idempotent; sending it again
only moves `last_seen`.

**List free channels.** `map_free` (10.5) for the picking order; `channels_scores`
(10.3) to show the losses behind it. A channel with `score: null` is unmeasured,
not bad. Warn the user about a robot on a channel that scores 10% or worse.

**Set a robot's channel** (the robot is on USB on this machine):

1. `map_reserve` (10.6), with no channel to take the best one or with the
   channel the user chose. Keep `claim_id` and `channel`. If `displaces` is
   not null, tell the user which robot loses its channel.
2. Write `channel` into the robot over USB and read it back.
3. `map_commit` (10.7) with `claim_id` within 26 seconds. The answer is the new
   row; the radio link for the robot now uses it.
4. If the write or the read-back fails, call `map_release` with `claim_id` so the
   channel is free at once.

On `held` or `claimed` for a named channel, offer the next one from `map_free`.
On `no_channel`, say none is available.

**List the map.** `map_list` (10.8) for the table; subscribe with `watch`
(10.10) to keep it current.

**React to `not_owner`.** The robot is attached to another registry's host. Find
which with the registry's `list` (the robot's row names its `host`) and send the
`map_reserve` and `map_commit` to that host's remote API (`RemoteRegistryClient(host,
7440)`, section 9), or tell the user to plug the robot into this machine. Reports
and `map_seen` can go to any registry.

## 16. Known behaviours

- `channels_reports` without `network_mac` returns every network's reports;
  `channels_scores` without it uses the current network.
- A named `map_reserve` never displaces an old entry, however old the entry is.
  Only an automatic reservation, with no free channel left, takes the channel of
  the stalest row (more than a day since `last_seen`).
- `watch` does not fire for a bare `last_seen` refresh.
- A silent peer is treated as unreachable after the retry, so two registries can
  both commit one channel. The result is a conflict that `map_list` and `mbregistry
  map check` show; nothing resolves it automatically.
- Unmeasured channels are "unknown", not bad. They rank above channels scoring 5%
  or worse.
- A commit sets `last_seen` to now and clears `seen_channel`: a newly committed
  robot shows a fresh age and no `mismatch` until it is heard again, and a later
  `map_seen` on another channel raises it. It also cannot be displaced for a day.
- A clear or displacement writes the `none` row with `seen_channel` NULL (the
  `last_seen` stays), so a cleared robot shows no `mismatch`.
- A robot with a `default` row that is heard on some other channel keeps its
  `default` row and its channel; only `last_seen` and `seen_channel` move.
- `map_release` of a claim that is gone answers `released: false`, not an error.
