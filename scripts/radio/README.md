# Radio measurement harness

Scripts that measure the micro:bit radio link between RADIOBRIDGE relays, and
feed the measurements to the registry's channel map. They run on a relay host
that has mbtools installed and talk to relays through the registry's remote API.
Relays are retuned with the transient `!CGT`, so nothing is written to relay
flash. Every script resets the boards it used when it finishes.

## How boards are found

Boards are named, never addressed. `radiolab.py` asks the local registry for its
device list (the list includes peers' boards and the host that owns each one),
looks each name up, and locks the relay through the owning registry's remote API
(port 7440). A name the registry does not know is skipped with a message such as
`gitev: cannot open: not in the registry`.

The default board names are in `radiolab.NAMES`. The local registry socket is
found the way `mbregistry` finds it (this user's daemon, then the system
daemon); set `MBREGISTRY_SOCKET` to use another.

## Scripts

All scripts run as `/opt/mbtools/bin/python <script> ...` from this directory.

| Script | Measures |
| --- | --- |
| `survey.py [name ...]` | Banner, firmware version and stored channel/group of each relay. Read-only. |
| `sweep.py <tx> <out.json> [count] [size] [interval_ms] [channels]` | One relay transmits `count` packets on each channel in turn (default 0-83, group 77) while every other relay counts what arrives. Writes per-channel, per-receiver loss to `out.json`, rewritten after each channel. |
| `interfere.py <victim_tx> <victim_rx> <interferer> [channel] [count] [interferer_size]` | Loss on one link while a third relay transmits nearby. |
| `ratesize.py <tx> <rx> <channel> [size\|rate\|stream\|all] [count]` | Largest reliable packet size and send rate of one link. |
| `robotping.py <relay> <channel> <group> [rtt\|rate\|pair\|all] [count]` | PING a robot through a relay: loss and round-trip time. |
| `wifiload.py <label>` | Loss on a Wi-Fi channel and a clear channel; run once idle and once under Wi-Fi load. |

## Run it on a relay host

Copy the directory over and run from there. Nothing is installed:

    scp -r scripts/radio <host>:~/radiolab/
    ssh <host>
    cd ~/radiolab
    /opt/mbtools/bin/python survey.py
    /opt/mbtools/bin/python sweep.py pugit sweep-pugit.json 100 20 15 0-83

The relays must not be in use: a locked relay fails to open and is skipped.

## Submit results to the channel map

`mapdrive.py` drives the registry's channel map operations from the command line.
Without `--host` it uses the local registry socket (`--socket` or
`MBREGISTRY_SOCKET` to pick another); with `--host HOST[:PORT]` it uses that
registry's remote API (`--token` or `MBREGISTRY_TOKEN` if it has one).

    /opt/mbtools/bin/python mapdrive.py import-sweep sweep-pugit.json

`import-sweep` submits one report per channel per receiving relay: the sweep's
loss as `loss_pct`, packets sent and missing as `polls_sent` and `polls_lost`,
the transmitting relay as `relay` and the receiving relay as `robot`. A receiver
that could not be tuned on a channel is skipped. The report id is derived from
the file's content, so importing the same file twice stores each report once.
`measured_at` is the file's modification time unless `--measured-at` is given;
`--network-mac` and `--network-label` name the network the sweep belongs to
(otherwise the registry's current network); `--dry-run` prints the reports
without submitting them.

The other subcommands map one-to-one onto the operations:
`report`, `seen`, `list`, `free`, `scores`, `reports`, `reserve`, `commit`,
`release`, `clear`, and `reserve-commit` (reserve then commit, printing both
answers). `--json` prints JSON. A refusal prints `error: <code>: <message>` on
standard error and exits 2; an unreachable registry exits 3.

    mapdrive.py report 72 3.5 40 1 60 --robot gopiv
    mapdrive.py --host torture reserve-commit gopiv
    mapdrive.py --json scores

## Read the results back

    mbregistry channels

shows each channel's score and report count for the current network. The sweep
reports appear there like any other report.
