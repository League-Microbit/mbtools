# mbtools

Tools for finding, flashing and talking to BBC micro:bits across a fleet of hosts.

| Program | Role |
|---|---|
| `mbregistry` | The one daemon: watches USB, identifies micro:bits, keeps the device database, grants exclusive locks, peers with other hosts |
| `mbdeploy` | Flash firmware to a micro:bit by name |
| `mbserial` | Raw serial connection to a micro:bit, local or remote |
| `mbrelay` | Talk to a micro:bit radio relay |

All four programs are implemented as of sprint 004. See
[docs/brief.md](docs/brief.md) for the original design brief,
[docs/design/](docs/design/) for the current architecture and API docs, and
`clasi/issues/`/`clasi/sprints/` for the work queue.

Successor to `mbdeploy` (Busboombot/mbdeploy) and the `mbrelay` server in
`microbit-radio-relay` — see [docs/migration.md](docs/migration.md) for the
fleet migration runbook that retires them.

## Install on Ubuntu/Debian

Every release publishes a self-contained `.deb` for amd64 and arm64. It
bundles its own Python under `/usr/lib/mbtools`, so it works on Ubuntu
22.04/24.04 and Debian 12/13 regardless of the system Python. To install or
update to the latest release:

```sh
curl -fsSL https://raw.githubusercontent.com/League-Microbit/mbtools/main/packaging/deb/install-mbtools.sh | sudo sh
```

The script is idempotent (it does nothing if that version is already
installed), so it is safe to run on a schedule or from configuration
management. Pass a version to pin one: `sudo sh install-mbtools.sh
0.20260926.1`. The package installs the four commands in `/usr/bin`,
starts `mbregistry.service` as root, adds the micro:bit udev rule, and
restarts the daemon after every upgrade. `apt remove mbtools` stops it;
`apt purge mbtools` also deletes `/var/lib/mbregistry`.

The package takes over from an older install (`mbregistry service install
--system`, or a venv under `/opt/mbtools` deployed by hand or by ansible).
It stops the old service, moves its unit file, drop-ins and udev rule from
`/etc` aside (to `*.pre-mbtools-deb`), does the same for any `mbregistry`/
`mbdeploy`/`mbserial`/`mbrelay` in `/usr/local/bin` that would shadow
`/usr/bin`, and starts its own service. It leaves the old install's files
in place and prints where they are, so you can delete them. Stop whatever
deployed the old install (e.g. the ansible playbook) from re-running, or it
will write its unit back.

Releases are built by `.github/workflows/release-deb.yml`. To cut one, run
`dotconfig version bump`, commit, then `git tag v<version> && git push
origin v<version>`. `packaging/deb/build-deb.sh` builds the same package
on any Ubuntu box.

Prefer a container instead? Every release also publishes a multi-arch
Docker image (Linux only) to `ghcr.io/league-microbit/mbtools`. See
[docs/docker.md](docs/docker.md) for the run recipe and mechanics.

## Usage

**Installing and running the daemon as a service** (install methods,
default paths, ports, systemd/udev, macOS launchd plists, Windows SCM,
peering, firewall, upgrades, logs, troubleshooting) is documented in
[docs/service.md](docs/service.md). The same material, split into pages, is
on the [project wiki](https://github.com/League-Microbit/mbtools/wiki).

Install from GitHub: `pip install "git+https://github.com/League-Microbit/mbtools.git"`
(the `mbtools` package on PyPI is an unrelated project), or with
[`uv`](https://docs.astral.sh/uv/) (`uv sync` in a checkout, see
[Development](#development) below).

On Linux and macOS, run `mbregistry service install (--user | --system)`
once to install *and start* the daemon at whichever scope you want
(`--system` needs root/sudo and starts at boot; `--user` starts at login,
no root). `service uninstall (--user | --system) [--purge]` stops and
removes it; `service start`/`stop`/`restart` control an installed
service without reinstalling it (no scope flag needed when only one scope
is installed); `service status` reports both scopes; `--dry-run` on
`install`/`uninstall`/`start`/`stop`/`restart` previews without touching anything. See
[docs/service.md](docs/service.md#6-linux-systemd-service-and-udev-rule)
(Linux) and
[docs/service.md](docs/service.md#7-macos-launchd) (macOS) for the full
per-platform mechanics, including the Linux `--user` `plugdev`/udev
prerequisite. `mbregistry install-service` (Linux/macOS) is deprecated —
a hidden alias for `service install --system`, kept for one release.
On Windows, `mbregistry service ...` is not supported;
`mbregistry install-service` remains the only install path there — it
prints the `sc.exe` commands that register it with the Service Control
Manager (`mbregistry service run --windows-service` is what that service
invokes); Windows support has not been verified on real hardware.

`mbregistry service run` needs no flags. It keeps its database and local API socket
in the right place for the platform and the user running it:

| | database | socket |
|---|---|---|
| Linux, root (the systemd service) | `/var/lib/mbregistry/` | `/run/mbregistry/` |
| Linux, normal user | `~/.local/state/mbregistry/` (`$XDG_STATE_HOME`) | `$XDG_RUNTIME_DIR/mbregistry/`, else `~/.cache/mbregistry/` |
| macOS, root | `/Library/Application Support/mbregistry/` | `/var/run/mbregistry/` |
| macOS, normal user | `~/Library/Application Support/mbregistry/` | same directory |
| Windows | `%ProgramData%\mbregistry\` | named pipe `\\.\pipe\mbregistry` |

Client commands find whichever daemon is running: your own first, then the
system one. `--db`/`--socket` and `$MBREGISTRY_DB`/`$MBREGISTRY_SOCKET` still
override the defaults.

### The four programs

Each program prints full usage with `--help`; below is each one's most
common invocation.

- `mbregistry list [--json]` — list every micro:bit the local daemon (and
  its peers) know about.
- `mbregistry map [check]` / `mbregistry channels [--reports]` — show the
  fleet channel map (reserved robot channels, conflicts and mismatches) and the
  measured loss per channel; see `docs/design/channel-map.md`.
- `mbdeploy deploy <name> --repo OWNER/REPO[@TAG]` — flash the named
  device from a GitHub release (`--hex FILE` flashes a local `.hex` file
  instead).
- `mbserial <name>` — open an interactive serial session to the named
  device (add one or more words after `<name>` to send a single one-shot
  command instead of opening a session; `--reset` deliberately resets the
  board as part of connecting, which plain connecting does not do). If no
  attached device has that name but it is a robot's micro:bit name,
  `mbserial` reaches the robot over a free radio relay instead.
- `mbrelay connect <robot>[@host]` — connect to a robot over any free
  radio relay (local or, with `@host`, a specific peer's). The robot's
  channel/group come from the name registry if it has an entry, otherwise
  from the name itself — `mbrelay names set` is only needed to override
  that.

### Peering and remote access

`mbregistry` instances discover each other over mDNS and share their
device lists; `mbregistry service run --peer HOST[:PORT]` adds an explicit peer
for a network mDNS can't reach. Once peered, `mbdeploy` and `mbserial`
resolve a device by name and automatically talk to whichever host's
registry owns it — no extra syntax is needed on those two. `mbrelay
connect` is the one place a host is named explicitly: `<robot>@<host>`
pins the session to a relay owned by that peer, instead of picking any
free relay.

### Ports

| Port | Purpose |
|---|---|
| (local API) | device query/control — a Unix socket on Linux/macOS, a named pipe on Windows |
| 7440 | remote (TCP) API — how a peer, or `mbdeploy`/`mbserial` talking to a remote device, reaches this host's registry |
| 7442 | peering ZeroMQ PUB (event bus) |
| 7443 | peering ZeroMQ snapshot REQ/REP |
| 7444 | robot-console-compatibility relay pool (`_mbrelay._tcp`) |
| 7445 | robot-console-compatibility names API |

`mbregistry` advertises itself over mDNS as `_mbregistry._tcp`; the
robot-console-compatibility relay pool advertises separately as
`_mbrelay._tcp`, for legacy `mbrelay`/robot-console clients that don't
speak the registry protocol.

An optional shared secret (`--auth-token`, or `$MBREGISTRY_TOKEN`) can be
required of remote-API and peering connections; it is unset (no auth) by
default fleet-wide.

## Development

Managed with [`uv`](https://docs.astral.sh/uv/); `pytest` is the test runner.

```sh
uv sync       # create/update the .venv and install mbtools (editable) + dev deps
uv run pytest  # run the test suite
```

`mbregistry`, `mbdeploy`, `mbserial`, and `mbrelay` are console scripts
registered in `pyproject.toml` and resolve via `uv run <name>` (or directly,
once `uv sync` has put `.venv/bin` on `PATH`).
