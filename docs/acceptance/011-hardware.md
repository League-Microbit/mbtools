# Sprint 011 -- fleet channel map: hardware acceptance on six hosts

Sprint 011 (`Fleet channel map in mbregistry`), ticket
`009-hardware-acceptance-on-torture-nolanet-nodes-and-lauren`. Run
2026-11-14 / 2026-11-15 (hosts' clocks are UTC on `torture` and `lauren`, local
time on the Pis, all NTP-synchronised) against `torture`, `meili`, `loki`,
`hodr`, `magni` and `lauren`, each with its own relay micro:bit
(`gipeg`, `gitev`, `togov`, `vevav`, `vitut`, `gapit`). Interface reference:
`docs/design/channel-map.md`. Nothing was flashed and no relay's flash settings
were written; the only transmission was the harness's transient `!CGT` tuning
during the sweep (case 7).

All commands that talk to a registry ran on a host over `ssh` (the development
Mac's Python cannot open connections to garage hosts). Helper scripts were copied
to `/tmp/s011` on each host and removed at the end. `scripts/radio/mapdrive.py`
and `scripts/radio/sweep.py` are the repository's own; the timing and
"two at once" helper was a throw-away script outside the repository. Every
real MAC address below is abbreviated; no IP addresses are given.

## torture was dropped part-way

Mid-session the team lead stopped the use of `torture`: it had crashed and restarted
by itself four times since 02:35 UTC on 2026-11-15 (unclean stops, no shutdown in
the journal), and on its current boot only one of its four micro:bits enumerated;
nobody had touched it. Every case in this document had already run, with `torture`
as a peer and as the host for case 0, 7 (the sweep ran from it) and the final
checks, before that message; nothing was started on it afterwards. Its build was
left at `0.20261101.1` as installed. When this was written the other registries
still showed it as a peer (`gipeg` `free`, `gopiv`/`pugit` `gone`) and `map check`
on `meili` was ok; it had not yet gone down, so no peer-loss reaction was observed.

## Verdict

| # | Case | Result |
|---|---|---|
| 0 | Step 0 fix: a commit forgets `seen_channel` | pass (code fix, commit `3fe81dc`, verified on hardware) |
| 1 | A report submitted on one host appears on all the others | pass |
| 2 | Two hosts reserve one channel at the same moment | pass (named: `claimed`/`held`; "any channel": loser moved on) |
| 3 | Stopped host catches up on restart | pass |
| 4 | Partitioned commits become a conflict after rejoin | pass |
| 5 | Full range: `no_channel` when every row is fresh | pass; the "older than one day" displacement and the peer-side `recent` refusal were **not** shown on hardware (see case 5) |
| 6 | Mixed versions (`hodr` left on the previous release) | pass |
| 7 | Real measurement, import, ordering | pass |
| 8 | `GET /names/<name>` and `mbrelay names get` follow a reservation | pass |
| 9 | mDNS TXT record | pass |
| 10 | Network identity | pass; the Wi-Fi label is unknown on five of six hosts |
| L | `lauren`: install, service, board in `mbregistry list` | pass, with a different install path than the deploy script's (below) and a board that does not announce |

Defects and surprises: see "Findings" at the end.

## Hosts: before, after, rollback

| host | service venv (where `mbregistry.service` runs from) | before | after | how the previous build was installed |
|---|---|---|---|---|
| `torture` | `/opt/mbtools` (Python 3.12, Ubuntu x86_64) | `0.20261018.1` | `0.20261101.1` | `pip` from git at commit `01d0ce5` |
| `meili` | `/opt/mbtools` (Python 3.13, Debian 13 aarch64) | `0.20260925.3` | `0.20261101.1` | home-network `services/mbtools` offline wheel |
| `loki` | `/home/eric/mbtools-venv` (uv venv, no `pip`) | `0.20260928.1` | `0.20261101.1` | `scripts/deploy-test-host.sh` wheel, `~/mbtools-deploy/` |
| `magni` | `/opt/mbtools` | `0.20261018.1` | `0.20261101.1` | home-network `services/mbtools` offline wheel |
| `hodr` | `/opt/mbtools` | `0.20260925.3` | `0.20261101.1` (upgraded last; it was the previous-release node for case 6) | home-network `services/mbtools` offline wheel |
| `lauren` | `/opt/mbtools` (Python 3.12, Ubuntu 24.04 x86_64) | not installed | `0.20261101.1` | n/a |

What was done on each of `torture`, `meili`, `magni`, `hodr`: the branch wheel
(`dist/mbtools-0.20261101.1-py3-none-any.whl`, built from the sprint branch, with
the step-0 commit) was copied to `/tmp`, installed with
`sudo /opt/mbtools/bin/pip install --upgrade <wheel>` (all dependencies were
already present), the wheel removed, and `sudo systemctl restart mbregistry`. On
`loki` the same wheel went in with `~/.local/bin/uv pip install --python
~/mbtools-venv/bin/python <wheel>` as `eric`, because its venv has no `pip` and
is user-owned. Unit files were not changed on any of the five.

Temporary change during cases 2c and 5, and removed again: a systemd drop-in
`/etc/systemd/system/mbregistry.service.d/s011-range.conf` setting
`MBREGISTRY_CHANNEL_RANGE=80-81` on `torture`, `meili`, `loki`, `magni`,
`lauren`, followed by `daemon-reload` and a restart. Removed (file and directory)
and restarted before case 7; verified that no drop-in directory exists.

`lauren` (new install): see "lauren install" below.

**Rollback** for the five that had mbtools: reinstall the previous release into the
same venv and restart. For `torture`, `sudo /opt/mbtools/bin/pip install
"git+https://github.com/League-Microbit/mbtools.git@01d0ce5"`. For `meili`,
`magni`, `hodr` the previous build is the pinned release of the home-network
repository's `services/mbtools` (`make -C services/mbtools deploy HOSTS=<host>`
restores the pinned build, and refuses to install any other). For `loki`, install
`~/mbtools-deploy/mbtools-0.20260928.1-py3-none-any.whl` with the `uv pip install`
command above. A tarball of each host's `mbtools` package and dist-info taken
before the change was kept off-host (on the development machine), and
`pip freeze` of every venv before the change was saved with it. For `lauren`:
`sudo mbregistry service uninstall --system` (or `systemctl disable --now
mbregistry` and remove `/etc/systemd/system/mbregistry.service`), remove the
`/usr/local/bin/{mbregistry,mbdeploy,mbserial,mbrelay}` links and
`/opt/mbtools`; `printmaster` was added to group `plugdev` and can be removed with
`gpasswd -d printmaster plugdev`; the udev rule written by the service install is
`/etc/udev/rules.d/99-mbregistry-cmsis-dap.rules`.

## lauren install

`lauren` is Ubuntu 24.04, `printmaster`, passwordless sudo, with no `uv`, no `pip`
and no `python3-venv`/`ensurepip`. `scripts/deploy-host.sh` cannot target it (fixed
host list), and its `deploy-test-host.sh` step would pipe the official `uv`
installer (`curl ... | sh`) onto the machine. That one command was refused by the
permission system on this run, so it was not used. Instead:

    scp pip-26.3-py3-none-any.whl mbtools-0.20261101.1-py3-none-any.whl lauren:/tmp/
    sudo python3 -m venv --without-pip /opt/mbtools
    sudo python3 /tmp/pip-26.3-py3-none-any.whl/pip --python /opt/mbtools/bin/python \
        install pip /tmp/mbtools-0.20261101.1-py3-none-any.whl
    sudo ln -sf /opt/mbtools/bin/{mbregistry,mbdeploy,mbserial,mbrelay} /usr/local/bin/
    sudo /opt/mbtools/bin/mbregistry service install --system
    rm /tmp/*.whl

(Dependencies came from PyPI; the `pip` wheel was fetched on the Mac and copied.
No apt packages, no `uv`.) `service install --system` wrote
`/etc/systemd/system/mbregistry.service` (`ExecStart=/opt/mbtools/bin/python -m
mbtools.registry.cli service run`, `Environment=PYTHONDONTWRITEBYTECODE=1`,
`RuntimeDirectory=mbregistry`, `StateDirectory=mbregistry`), the udev rule, and added
`printmaster` to `plugdev`. The 3D-printer service (`/dev/ttyUSB0`, local port 7601)
was neither started nor touched (it was not running when checked, and `/dev/ttyUSB0`
was absent).

`lauren` after start, 5 s and 25 s later (`mbregistry list`, from `lauren`):

    STATE      LOCKED  NAME   UID       FIRMWARE           HOST     PORT
    free       -       vevav  2e78ea8f  RADIOBRIDGE/relay  hodr     /dev/ttyACM0
    free       -       gitev  5e042b04  RADIOBRIDGE/relay  meili    /dev/ttyACM0
    free       -       gipeg  647cd2d5  RADIOBRIDGE/relay  torture  /dev/ttyACM3
    no-answer  -       gapit  6a1bde6d  unknown            local    /dev/ttyACM0
    free       -       vitut  8939f0a5  RADIOBRIDGE/relay  magni-2  /dev/ttyACM0
    free       -       togov  fe9a0254  RADIOBRIDGE/relay  loki     /dev/ttyACM0

The board on `lauren`'s `/dev/ttyACM0` is in `mbregistry list`, with the chip name
`gapit` (`chip_identity_name`), but in state `attached_no_announce` ("no
announcement received during probe"). It is the same board (uid `6a1bde6d`) that
`torture` listed as `gapit` with firmware `-` before it was moved. Consequence for
this run: the owner rule did not accept it (`map_reserve gapit` on `lauren` answers
`not_owner`, see Findings 3), so `lauren` was exercised with a registered virtual
board `s011-sim` and as a peer.

## Case 0 -- step 0: a commit forgets `seen_channel`

Code: `ChannelStore.commit_row` now clears `seen_channel` on the committed row
(commit `3fe81dc`, with a test and the matching changes in
`docs/design/channel-map.md`: the commit example, the `map_list` example and the
"known behaviours" list). On hardware (`torture` `gipeg`, relay on its own host as
owner; a real robot was not needed because the owner rule is satisfied by a
locally attached named board):

    gipeg reserved on 70 and committed
    $ mbregistry map check            (torture, meili, lauren)
    channel map ok: no conflicts, mismatches or poor channels
    $ mapdrive.py seen gipeg 40       (heard on another channel)
    $ mbregistry map                  (meili, a peer, 12 s later)
    gipeg  70  reserved  torture  12s ago  MISMATCH (heard on 40)
    $ mbregistry map check
    mismatch: gipeg is on channel 70 but was heard on 40        exit 1

Clean right after the commit on the owner and on every peer, mismatch after a
later `map_seen` on another channel.

## Case 1 -- a report appears on every host

A synthetic report on a clearly fake network (`02:00:00:00:00:11`, label
`s011-fake`) was submitted on `meili`:

    $ mapdrive.py report 75 1.5 100 2 2.0 --robot s011-test --relay gitev \
          --network-mac 02:00:00:00:00:11 --network-label s011-fake
    reporter_host: meili   channel: 75   loss_pct: 1.5

A few seconds later on `torture`, `meili`, `loki`, `magni`, `lauren`
(`mbregistry channels --reports --limit 3`):

    MEASURED  CHANNEL  LOSS  LOST/SENT  ROBOT      RELAY  REPORTER  NETWORK
    5s ago    75       1.5%  2/100      s011-test  gitev  meili     s011-fake

Identical on all five. After `hodr` was upgraded it held the same report (and the
sweep's 75, case 7): 76 reports in total, as on `torture`.

Reports are kept by design; this one stays, on its fake network, and does not
mix with the real ones.

## Case 2 -- two hosts, one channel, one moment

Registered owners used: `gitev` on `meili` and `vitut` on `magni` (each relay is a
locally attached named board). Start: both `ssh` commands launched together and
both helpers wait for an agreed wall-clock instant, then reserve and commit.

**Named channel 55, first try:** not simultaneous. `meili`'s helper started 1.5 s
after the agreed instant (a Pi's start-up time), so `vitut` had already committed:

    meili: gitev  refused  held     holder vitut
    magni: vitut  committed 55

**Named channel 56, second try, start 1.4 ms apart:**

    meili: {"name": "gitev", "start": ...587.0949, "reserve_s": 0.128, "outcome": "refused", "code": "claimed", "holder": "vitut"}
    magni: {"name": "vitut", "start": ...587.0944, "reserve_s": 0.138, "reserve": {"channel": 56, ...}, "outcome": "committed"}
    torture, lauren: vitut 56 reserved magni   (and no row for gitev); map check ok, exit 0

Exactly one committed; the other was refused with `claimed`. (Rule: earlier
`claimed_at`, then lower host name; `magni` beat `meili` here by 1.4 ms.)

**"Any channel", loser moves on.** With `MBREGISTRY_CHANNEL_RANGE=80-81` on all
hosts (so a collision is likely), six rounds of both reserving at the same
moment, each side also recording the claim traffic its registry publishes
(`s011.py spy`). Two rounds collided; round 4 (`meili` is the loser):

    meili  map_claim   gitev  channel 80   t=1794721000.431
    meili  map_release                       t=1794721000.435
    meili  map_claim   gitev  channel 81   t=1794721000.457
    meili  map_row     gitev  81 reserved   t=1794721002.485
    magni  map_claim   vitut  channel 80   t=1794721000.319
    magni  map_row     vitut  80 reserved   t=1794721000.338
    magni  map_nack    reason held holder vitut (to meili's claim)   t=...000.444

Round 5 likewise (`meili` tried 81, was refused, released, took 80). In both,
`meili` ended with the other channel and `magni` with its first; no channel was
committed twice. The other four rounds picked different channels first and did not
collide.

## Case 3 -- a stopped host catches up

    loki   gitev 80 reserved meili, vitut 81 reserved magni
    loki   sudo systemctl stop mbregistry            -> inactive
    magni  mapdrive clear vitut                      -> none
    meili  mapdrive reserve-commit gitev --channel 81 -> reserved 81
    loki   sudo systemctl start mbregistry           (21:41:57)
    loki   mbregistry map                            (21:42:01, 4 s later)
    gipeg  -   none
    gitev  81  reserved  meili
    vitut  -   none
    channel map ok: no conflicts, mismatches or poor channels

`loki` held the new rows within four seconds of the start, through the join
snapshot.

## Case 4 -- partition, two commits, rejoin

Partition method: no firewall, no network change. The five new registries were
stopped (`sudo systemctl stop mbregistry`) so each could commit while the other was
down:

1. All five stopped.
2. `torture` started alone (8 s settle). `gipeg` reserved and committed channel
   80 (`reserve_s` 0.003: no peer up, none waited on). `map check` on `torture`: ok.
3. `torture` stopped. `magni` started alone (its store has never seen `gipeg`'s
   row). `vitut` reserved and committed channel 80. `map check` on `magni`: ok.
4. `torture`, `meili`, `loki`, `lauren` started.

After the rejoin, on every host (`torture` shown; `meili`, `loki`, `magni`,
`lauren` printed the same):

    NAME   CHANNEL  KIND      OWNER    LAST SEEN  STATUS
    gipeg  80       reserved  torture  18m ago    CONFLICT
    gitev  81       reserved  meili    10m ago
    vitut  80       reserved  magni    16m ago    CONFLICT
    $ mbregistry map check
    conflict: gipeg shares channel 80 with another robot
    conflict: vitut shares channel 80 with another robot       exit 1

Resolved afterwards by `map_clear` of both on their owners; `map check` back to
exit 0. Nothing resolves a conflict on its own, as documented.

## Case 5 -- full range

`MBREGISTRY_CHANNEL_RANGE=80-81` on all five hosts (drop-in, below), `gitev`
(`meili`) and `vitut` (`magni`) each reserved and committed an unnamed channel
(80 and 81):

    $ mbregistry channels                            (torture)
    CHANNEL  LOSS     REPORTS  NEWEST  OCCUPANT
    80       unknown  0        -       gitev
    81       unknown  0        -       vitut
    $ mapdrive.py free                                (torture)
                                                      (no channels)
    loki   reserve-commit togov    error: no_channel: no channel available
    torture reserve-commit gipeg   error: no_channel: no channel available
    torture reserve gipeg --channel 80  error: held: channel 80 held by gitev (holder: gitev)
    torture reserve gipeg --channel 82  error: channel_out_of_range: channel 82 outside 80-81

With every row fresh, an automatic reservation refuses with `no_channel`, a
named one with `held`, and an out-of-range one with `channel_out_of_range`.

**Not shown on hardware:** that the oldest row **over a day old** is displaced
(real clocks cannot make a row a day old inside this session), and that a **peer
refuses** such a displacement with `recent` when it has seen the robot within the
day (the claimant and the peers all merge the larger `last_seen`, so they cannot
be made to disagree on real hosts without a firewall or an hour of waiting).
Both rules are covered by the automated tests
`tests/registry/channelmap/test_reserve.py::test_displaces_oldest_row_over_a_day`
and `...::test_peer_refuses_displacing_a_recently_seen_row` (and
`tests/registry/channelops/test_channel_ops.py::test_no_channel_when_everything_is_taken_and_recent`).
The acceptance criterion's "oldest row over a day displaced" is therefore not
ticked on hardware.

## Case 6 -- mixed versions

`hodr` stayed on `0.20260925.3` while the other five were on `0.20261101.1`.

* **Peering and device rows.** `hodr` kept running (`active`) and kept `mbregistry
  list` of the whole fleet (torture, meili, loki, magni and lauren's relays) and
  the five new hosts' lists showed `vevav ... hodr`. `lauren`'s fresh registry
  joined and listed `hodr`'s relay too.
* **The old node logs the unknown events and keeps running** (`hodr`, journal):

      peering: unknown event type 'map_release' from lauren
      peering: unknown event type 'map_claim' from lauren
      peering: unknown event type 'map_ack' from torture
      peering: unknown event type 'map_ack' from meili
      peering: unknown event type 'map_ack' from magni
      peering: unknown event type 'map_ack' from loki

* **Names.** `mbrelay names set zazaz 33 5` on `meili` (new): `get` answered
  `channel 33 group 5 (registry)` on `hodr` (old), `torture`, and `meili`.
  `names set vavav 34 5` on `hodr` (old): `get` answered the same on `meili` and
  `lauren`. Both cleared with `names clear` on `meili`; `get` on `hodr` and
  `torture` then said "not in the name registry".
* **Reservations do not wait on it.** Reserve-then-release timings with
  `hodr` present as an old peer (4 new peers answering; runs of 5 each, seconds):

  | host (name) | named channel | unnamed |
  |---|---|---|
  | `torture` (gipeg) | 0.014-0.022 | 0.029-0.040 |
  | `meili` (gitev) | 0.015-0.024 | 0.031-0.036 |
  | `loki` (togov) | 0.017-0.041 | 0.029-0.037 |
  | `magni` (vitut) | 0.015-0.017 | 0.031-0.036 |
  | `lauren` (`s011-sim`, virtual) | 0.011-0.144 | 0.017-0.029 |

  An old peer that never answers would add 4 s (two 2-second waits); none was
  added.
* **A map operation asked of the old node:** `mapdrive.py --host hodr list` (from
  `meili`) answered `error: invalid_request: unknown op 'map_list'`, as documented.
* **After the upgrade** (last step), `hodr` took the map rows and reports through
  the join snapshot (76 reports, same map as `torture`), and reserved/committed
  `vevav` channel 70 in 0.012-0.020 s per attempt with five new peers; the row
  appeared on all five others; cleared afterwards.

## Reserve timings with 5 peers

Six hosts, so five peers each, `hodr` upgraded: see the table above for the five
new-build hosts with `hodr` old, and `hodr` itself after its upgrade (named 0.012-0.020 s).
Typical reserve (claim, five acks, no refusal) takes 12-40 ms.

Longer waits were seen twice, both right after registries had been restarted
(the first six collision rounds of case 2): `meili`'s reserve took 2.16 s and,
in its `map_claim` trace, the claim was published a second time exactly 2.0 s
after the first, i.e. one `map=1` peer had not yet answered and the documented
retry fired. It then committed normally. They did not recur once the fleet had
been up for a while (four named reserves from `meili` with spies on all four other
registries showed all four `map_ack`s within 17-40 ms).

## Case 7 -- real measurement

One real sweep from `torture` (the harness opens relays by name through whichever
registry owns them): transmitter `gitev` (`meili`), receivers `vevav` (`hodr`),
`vitut` (`magni`), `togov` (`loki`), every third channel 11-83, 50 packets of 20
bytes at 15 ms each:

    $ sweep.py gitev sweep-gitev.json 50 20 15 11,14,17,...,83
    ch    vevav  vitut  togov
    11      12%    12%    12%
    14      20%    16%    18%
    17      20%    12%    20%
    20      18%    10%    12%
    23      12%    12%    16%
    26      10%     8%    10%
    29      20%    16%    16%
    32      28%    22%    28%
    35      14%    14%    16%
    38      18%    10%    16%
    41       6%     2%     6%
    44      18%     8%    14%
    47       4%     2%     4%
    50       6%     4%     6%
    53       2%     0%     0%
    56       0%     0%     0%
    59       2%     2%     0%
    62       0%     0%     0%
    65       0%     0%     2%
    68       4%     4%    10%
    71       4%     2%     2%
    74       0%     0%     6%
    77       2%     2%     4%
    80      20%    20%    20%
    83       4%     4%     6%

Per band (all receivers, all measured channels): channels 11-46, mean loss
**14.5 %** (range 2-28 %, 36 samples); channels 47-83, mean **3.8 %** (range 0-20 %,
39 samples); 47-79 alone **2.2 %** (0-10 %, 33 samples); 11-35 **15.7 %**. Channel 80
measured 20 % on all three receivers (3 samples) and is the one clear outlier in the
good band; it was not re-measured. (`gipeg` was not a receiver: see Findings 1.)

Imported with the real network (gateway MAC `d4:0d:ab:..:94`, label unknown):

    $ mapdrive.py import-sweep sweep-gitev.json
    submitted: 75

Result on `torture`:

    $ mbregistry channels | head ...
    CHANNEL  LOSS     REPORTS  NEWEST   OCCUPANT
    11       12.0%    3        20s ago  -
    12       unknown  0        -        -
    14       18.0%    3        20s ago  -
    ...
    32       26.0%    3        20s ago  -
    41       4.7%     3        20s ago  -
    47       3.3%     3        20s ago  -
    $ mapdrive.py free
    56 62 53 65 59 74 71 77 47 41 83 36 51 64 57 28 67 72 78 25 70 40 75 58 39 79 27 31
    22 13 52 46 66 60 21 81 12 48 33 49 82 61 73 54 69 55 24 30 76 16 37 15 63 34 45 42
    19 43 18 50 68 26 11 20 23 44 35 38 17 29 14 80 32

The first eleven are the measured-clean channels (under 5 %, best first: 56, 62
at 0 %, 53, 65, 59, 74, 71, 77, 47, 41, 83); then the unmeasured channels (random
order); then the measured-bad, best first (50 at 5.3 %, 68, 26, 11, 20, 23, 44, 35,
38, 17, 29, 14, 80, 32 at 26 %). All 73 assignable channels are listed, none held.

## Case 8 -- names follow a reservation

`gipeg` committed on channel 70 on `torture` (its derived channel is also 70, so
this check is only meaningful on the `source` field; the same answers were seen for
the `gitev` and `vevav` rows). Then, on `torture`, `meili`, `loki`, `magni`,
`lauren`:

    $ mbrelay names get gipeg
    gipeg: channel 70 group 161 (registry)
    $ curl localhost:7445/names/gipeg
    {"channel": 70, "group": 161, "source": "registry"}

On `hodr` (then still the old build): `mbrelay names get gipeg` said "not in the
name registry" and `GET /names/gipeg` answered `"source": "derived"`, as expected
for a node without the map. A reservation on a channel other than the derived one
was not exercised (Findings 6): the `source: "registry"` answer comes from the
reservation, not from the name table.

## Case 9 -- mDNS TXT record

`avahi-browse` is not installed on `torture`; it was run on `loki` (and `meili`),
browsing `meili`'s record:

    $ avahi-browse -r -t _mbregistry._tcp      (meili, wlan0)
    txt = ["map_rev=43" "map=1" "addrs=<addrs>" "snapshot_port=7443" "pub_port=7442" "remote_port=7440"]
    (meili: reserve-commit gitev 80)
    txt = ["ch.gitev=80" "map_rev=44" "map=1" "addrs=<addrs>" "snapshot_port=7443" ...]
    (meili: clear gitev)
    txt = ["map_rev=45" "map=1" "addrs=<addrs>" "snapshot_port=7443" ...]

`hodr`, before its upgrade, advertised no `map` key at all.

## Case 10 -- network identity

`current_network()` on each host, and the Wi-Fi label (`iwgetid -r`, via
`netident.wifi_label()`):

| host | gateway MAC | label | default routes |
|---|---|---|---|
| `torture` | `d4:0d:ab:..:94` | None (`iwgetid` not installed) | one, Wi-Fi |
| `meili` | `d4:0d:ab:..:94` | None (no `iwgetid`) | two (eth0 metric 100, wlan0 600) |
| `loki` | `d4:0d:ab:..:94` | None (no `iwgetid`) | two |
| `magni` | `d4:0d:ab:..:94` | None (no `iwgetid`) | two |
| `lauren` | `d4:0d:ab:..:94` | `Robot_Garage` | one, Wi-Fi |

None returned None for the MAC; all five Linux hosts reach the same gateway MAC
(the router answers with that one MAC for each subnet), so every host reports on
the same network and the sweep's scores are seen identically by all. The label is
missing wherever `iwgetid` (package `wireless-tools`) is absent; `hodr` was not
asked. `mbregistry channels --reports` shows the MAC (abbreviated here) in the
`NETWORK` column and reports without a label show it, which is why the fake
network in case 1 shows its label instead.

## State at the end

All six hosts run `0.20261101.1` with `mbregistry.service` active and peered
(`torture` `mbregistry list` below lists all five other hosts' relays and the
peer `zilch`'s robot `zetuv`, which was neither touched nor unlocked). The range
override is gone from every host. Test map rows: every one cleared with `map_clear`
(the rows remain as `none` tombstones: `gipeg`, `gitev`, `vevav`, `vitut`). The
registered virtual board `s011-sim` was killed (the board detached). `/tmp/s011` is
removed on every host. The 76 reports (75 from the sweep on the real network, one
on the fake `02:00:00:00:00:11`) are kept by design.

    $ mbregistry list      (torture)
    STATE      LOCKED  NAME   UID       FIRMWARE           HOST    PORT
    gone       -       gopiv  049d38a4  NEZHA2/robot       local   /dev/ttyACM1
    gone       -       pugit  29e57506  RADIOBRIDGE/relay  local   /dev/ttyACM0
    free       -       vevav  2e78ea8f  RADIOBRIDGE/relay  hodr    /dev/ttyACM0
    locked     gala    zetuv  312bde85  CUTEBOTPRO/robot   zilch   /dev/ttyACM0
    free       -       gitev  5e042b04  RADIOBRIDGE/relay  meili   /dev/ttyACM0
    free       -       gipeg  647cd2d5  RADIOBRIDGE/relay  local   /dev/ttyACM3
    no-answer  -       gapit  6a1bde6d  unknown            lauren  /dev/ttyACM0
    free       -       vitut  8939f0a5  RADIOBRIDGE/relay  magni   /dev/ttyACM0
    free       -       togov  fe9a0254  RADIOBRIDGE/relay  loki    /dev/ttyACM0
    $ mbregistry map
    NAME   CHANNEL  KIND  OWNER  LAST SEEN  STATUS
    gipeg  -        none  -      35m ago
    gitev  -        none  -      27m ago
    vevav  -        none  -      2m ago
    vitut  -        none  -      32m ago
    $ mbregistry map check
    channel map ok: no conflicts, mismatches or poor channels      exit 0

## Findings

1. **Stale port on `torture` (observation, not fixed).** After the reboot the one
   micro:bit on USB (`gipeg`, RADIOBRIDGE relay) is `/dev/ttyACM0`, but the
   registry still records `/dev/ttyACM3` and lists it `free`. Opening it through
   the registry fails (`could not open port /dev/ttyACM3: No such file`) -- a
   restart of the registry (done several times this session) does not correct
   it. The three missing boards (`gopiv`, `pugit`, `gapit` there) are `gone`; they
   were unplugged on purpose. `gipeg`'s record is the only one that points at a
   port that does not exist. As a consequence the sweep could not use `gipeg` and
   `torture` could not take part in the cross-host sweep as a receiver; and
   `radiolab.open_boards` crashed on it (fixed, below).
2. **Harness defect, fixed (commit `9d577dd`).** `scripts/radio/radiolab.py`
   `open_boards` let a board whose stream broke during the reset (Findings 1)
   abort the whole run with a traceback; it now prints `!! <name>: stream failed:
   ...` and skips the board, like it already does for a board that cannot be
   opened.
3. **`lauren`'s board does not announce.** `gapit` is attached but the registry
   probe gets no announcement, so its state is `attached_no_announce` and the
   owner rule (a *connected* board of that name) refuses it: `map_reserve gapit`
   on `lauren` answers `not_owner`. The board also showed firmware `-` on
   `torture` before it was moved, so it is a property of this micro:bit (firmware
   or state), not of `lauren`. Not diagnosed further (flashing and re-roling are
   out of scope). Whether a relay that is attached, whose chip name matches, but
   that does not announce should count as an owner is a question for the design;
   as written the document says "connected", and the code agrees.
4. **A `none` row cannot be deleted, and keeps `seen_channel`.** After `map_clear`
   on a robot that was last heard on 40, `map check` reports `mismatch: gipeg has no
   channel but was heard on 40` indefinitely; the only way out is a reserve and a
   clear again (the commit now clears `seen_channel`). The document describes
   the rule (section 10.8) but not the cleanup. A test that calls `map_seen`
   on a real robot name leaves a mismatch behind; the acceptance run used
   `map_seen` only once, on `gipeg`, and cleaned it that way.
5. **`last_seen` on a fresh commit.** A committed row keeps the previous row's
   `last_seen`, so `mbregistry map` shows `LAST SEEN 18m ago` for a row committed
   seconds ago, and a tombstone's age is the age of the robot's last report, not
   of the clear. It matches section 3.1 but is easy to misread.
6. **Case 8 was weak on the channel number.** `gipeg`'s derived channel is 70, the
   channel reserved in that check, so only the `source: "registry"` field (not the
   number) shows the answer came from the reservation. A reservation on a
   non-derived channel (for example `gitev` on 80) was committed in other cases
   but `GET /names` was not queried for it.
7. **Install paths differ per host, so the pinned install tooling cannot be
   assumed.** `loki`'s service runs from `/home/eric/mbtools-venv`, not from
   `/opt/mbtools` (which holds an older copy); `meili` still has a stale
   `~/mbtools-venv`. `lauren` could not be installed with
   `scripts/deploy-test-host.sh` as written (it needs `uv`, and the installer
   was blocked); the repo's deploy scripts only know the fixed six-host list.
8. **Host names.** Peers appear as `magni`/`magni-2` and `loki`/`loki-2` in
   different registries' lists and logs (mDNS names of dual-homed Pis); `map`
   owners are reported with the registry's own host name (`magni`, `meili`,
   `hodr`, `torture`, `lauren`, `loki`), consistently, so this did not affect the
   map.
9. **Occasional 2 s claim waits** right after restarts (see "Reserve timings").
