"""Drive the channel map operations of a registry from the command line.

usage: mapdrive.py [--host HOST[:PORT]] [--socket PATH] [--token T] [--json] <command> ...

Without --host the local registry socket is used; with it, that registry's remote API.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from typing import Any

from mbtools.registry.client import (
    ChannelMapClientError,
    RegistryClient,
    RegistryClientError,
    RegistryUnavailable,
    find_local_api_address,
)
from mbtools.registry.remote_client import DEFAULT_REMOTE_PORT, RemoteRegistryClient

DEFAULT_INTERVAL_S = 0.015


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="mapdrive.py", description=__doc__.split("\n")[0])
    p.add_argument("--host", help="remote registry HOST or HOST:PORT (default: local socket)")
    p.add_argument("--socket", help="local registry socket path")
    p.add_argument("--token", default=os.environ.get("MBREGISTRY_TOKEN"), help="remote auth token")
    p.add_argument("--json", action="store_true", help="print JSON")
    sub = p.add_subparsers(dest="command", required=True)

    def net(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("--network-mac")
        sp.add_argument("--network-label")

    sp = sub.add_parser("report", help="submit one loss report")
    sp.add_argument("channel", type=int)
    sp.add_argument("loss_pct", type=float)
    sp.add_argument("polls_sent", type=int)
    sp.add_argument("polls_lost", type=int)
    sp.add_argument("window_s", type=float)
    sp.add_argument("--robot")
    sp.add_argument("--relay")
    sp.add_argument("--measured-at", type=float)
    sp.add_argument("--report-id")
    net(sp)

    sp = sub.add_parser("seen", help="record that a robot was heard on a channel")
    sp.add_argument("name")
    sp.add_argument("channel", type=int)
    sp.add_argument("--seen-at", type=float)

    sub.add_parser("list", help="every map row")
    sub.add_parser("free", help="free channels in picking order")

    sp = sub.add_parser("scores", help="per-channel scores")
    sp.add_argument("--network-mac")

    sp = sub.add_parser("reports", help="stored loss reports, newest first")
    sp.add_argument("--network-mac")
    sp.add_argument("--channel", type=int)
    sp.add_argument("--limit", type=int)

    sp = sub.add_parser("reserve", help="claim a channel for a robot")
    sp.add_argument("name")
    sp.add_argument("--channel", type=int)

    sp = sub.add_parser("commit", help="commit a claim")
    sp.add_argument("claim_id")

    sp = sub.add_parser("release", help="drop a claim")
    sp.add_argument("claim_id")

    sp = sub.add_parser("clear", help="give a robot no channel")
    sp.add_argument("name")

    sp = sub.add_parser("reserve-commit", help="reserve then commit, printing both answers")
    sp.add_argument("name")
    sp.add_argument("--channel", type=int)

    sp = sub.add_parser("import-sweep", help="submit a sweep.py result file as reports")
    sp.add_argument("file")
    sp.add_argument("--measured-at", type=float, help="default: the file's modification time")
    sp.add_argument("--window-s", type=float, help="default: packets sent x 15 ms")
    sp.add_argument("--dry-run", action="store_true")
    net(sp)
    return p


def make_client(args: argparse.Namespace) -> Any:
    if args.host:
        host, sep, port = args.host.rpartition(":")
        if not sep or not port.isdigit():
            host, port = args.host, str(DEFAULT_REMOTE_PORT)
        return RemoteRegistryClient(host, int(port), auth_token=args.token)
    return RegistryClient(find_local_api_address(args.socket))


def sweep_reports(path: str, args: argparse.Namespace) -> list[dict[str, Any]]:
    """One report per channel per receiving board in a sweep.py result file."""
    with open(path, "rb") as f:
        raw = f.read()
    rows = json.loads(raw)
    tag = hashlib.sha1(raw).hexdigest()[:10]
    measured_at = args.measured_at if args.measured_at is not None else os.path.getmtime(path)
    reports = []
    for row in rows:
        for rx, result in row["rx"].items():
            if rx in row.get("untuned", []) or row.get("tx") in row.get("untuned", []):
                continue
            sent = int(result["sent"])
            lost = sent - int(result["got"])
            window = args.window_s or row.get("window_s") or sent * DEFAULT_INTERVAL_S
            reports.append({
                "channel": int(row["channel"]),
                "loss_pct": round(100 * float(result["loss"]), 3),
                "polls_sent": sent,
                "polls_lost": lost,
                "window_s": float(window),
                "robot": rx,
                "relay": row.get("tx"),
                "measured_at": measured_at,
                "report_id": f"sweep-{tag}-{row['channel']}-{row.get('tx')}-{rx}",
            })
    return reports


def run(client: Any, args: argparse.Namespace) -> Any:
    c = args.command
    if c == "report":
        return client.channels_report(
            args.channel, args.loss_pct, args.polls_sent, args.polls_lost, args.window_s,
            measured_at=args.measured_at, robot=args.robot, relay=args.relay,
            network_mac=args.network_mac, network_label=args.network_label,
            report_id=args.report_id,
        )
    if c == "seen":
        return client.map_seen(args.name, args.channel, args.seen_at)
    if c == "list":
        return client.map_list()
    if c == "free":
        return client.map_free()
    if c == "scores":
        return client.channels_scores(args.network_mac)
    if c == "reports":
        return client.channels_reports(args.network_mac, args.channel, args.limit)
    if c == "reserve":
        return client.map_reserve(args.name, args.channel)
    if c == "commit":
        return client.map_commit(args.claim_id)
    if c == "release":
        return {"released": client.map_release(args.claim_id)}
    if c == "clear":
        return client.map_clear(args.name)
    if c == "reserve-commit":
        reserved = client.map_reserve(args.name, args.channel)
        try:
            committed = client.map_commit(reserved["claim_id"])
        except ChannelMapClientError:
            client.map_release(reserved["claim_id"])
            raise
        return {"reserve": reserved, "commit": committed}
    if c == "import-sweep":
        reports = sweep_reports(args.file, args)
        if args.dry_run:
            return {"reports": reports}
        stored = [
            client.channels_report(
                r["channel"], r["loss_pct"], r["polls_sent"], r["polls_lost"], r["window_s"],
                measured_at=r["measured_at"], robot=r["robot"], relay=r["relay"],
                network_mac=args.network_mac, network_label=args.network_label,
                report_id=r["report_id"],
            )
            for r in reports
        ]
        return {"submitted": len(stored), "reports": stored}
    raise AssertionError(c)


def render(value: Any) -> str:
    if isinstance(value, dict):
        return "\n".join(f"{k}: {json.dumps(v) if isinstance(v, (dict, list)) else v}"
                         for k, v in value.items())
    if isinstance(value, list):
        if value and isinstance(value[0], dict):
            return "\n\n".join(render(v) for v in value)
        return " ".join(str(v) for v in value)
    return str(value)


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        with make_client(args) as client:
            result = run(client, args)
    except ChannelMapClientError as exc:
        extra = f" (holder: {exc.holder})" if exc.holder else ""
        print(f"error: {exc.code}: {exc}{extra}", file=sys.stderr)
        return 2
    except RegistryClientError as exc:
        print(f"error: {exc.code}: {exc}", file=sys.stderr)
        return 2
    except RegistryUnavailable as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 3
    print(json.dumps(result) if args.json else render(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
