"""Storage and merge rules for the channel map and channel-quality reports."""

from __future__ import annotations

import socket
import sqlite3
import time
from typing import Any, Callable

from mbtools.registry.store import Store
from mbtools.relay.naming import name_to_radio

KIND_RESERVED = "reserved"
KIND_DEFAULT = "default"
KIND_NONE = "none"

MAX_CHANNEL = 83
MIN_POLLS = 20
MAX_SKEW_S = 300.0
KEEP_REPORTS = 500

_MAP_COLS = (
    "name", "channel", "kind", "owner_host", "set_at", "last_seen",
    "seen_channel", "version_ts", "version_host", "radio_group", "seen_group",
)
_REPORT_COLS = (
    "report_id", "network_mac", "network_label", "channel", "loss_pct",
    "polls_sent", "polls_lost", "window_s", "robot", "relay",
    "reporter_host", "measured_at", "received_at",
)


def _row(r: sqlite3.Row | None) -> dict[str, Any] | None:
    return None if r is None else dict(r)


def _derived_channel(name: str) -> int | None:
    try:
        return name_to_radio(name)[0]
    except ValueError:
        return None


class ChannelStore:
    def __init__(
        self,
        store: Store,
        clock: Callable[[], float] = time.time,
        host: str | None = None,
    ) -> None:
        self._conn, self._lock = store.shared_connection()
        self._clock = clock
        self.host = host or socket.gethostname()

    def now(self) -> float:
        return self._clock()

    def get_row(self, name: str) -> dict[str, Any] | None:
        with self._lock:
            return _row(self._conn.execute(
                "SELECT * FROM channel_map WHERE name = ?", (name,)
            ).fetchone())

    def map_rows(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(r) for r in self._conn.execute(
                "SELECT * FROM channel_map ORDER BY name")]

    def map_rev(self) -> int:
        with self._lock:
            r = self._conn.execute(
                "SELECT value FROM channel_meta WHERE key = 'map_rev'"
            ).fetchone()
        return int(r["value"]) if r else 0

    def _bump_rev(self) -> None:
        self._conn.execute(
            "INSERT INTO channel_meta (key, value) VALUES ('map_rev', ?) "
            "ON CONFLICT(key) DO UPDATE SET value = ?",
            (str(self.map_rev() + 1),) * 2,
        )

    def _put(self, row: dict[str, Any]) -> None:
        self._conn.execute(
            f"INSERT OR REPLACE INTO channel_map ({', '.join(_MAP_COLS)}) "
            f"VALUES ({', '.join('?' * len(_MAP_COLS))})",
            tuple(row[c] for c in _MAP_COLS),
        )

    def store_report(self, report: dict[str, Any]) -> bool:
        """Store a report; False for a duplicate, ValueError when invalid."""
        channel, loss = report["channel"], report["loss_pct"]
        if not 0 <= channel <= MAX_CHANNEL:
            raise ValueError(f"channel {channel} outside 0-{MAX_CHANNEL}")
        if not 0 <= loss <= 100:
            raise ValueError(f"loss_pct {loss} outside 0-100")
        if report["polls_sent"] < MIN_POLLS:
            raise ValueError(f"polls_sent under {MIN_POLLS}")
        received = self._clock()
        measured = report["measured_at"]
        if measured > received + MAX_SKEW_S:
            measured = received
        values = {c: report.get(c) for c in _REPORT_COLS}
        values["measured_at"] = measured
        values["received_at"] = received
        with self._lock:
            cur = self._conn.execute(
                f"INSERT OR IGNORE INTO channel_report ({', '.join(_REPORT_COLS)}) "
                f"VALUES ({', '.join('?' * len(_REPORT_COLS))})",
                tuple(values[c] for c in _REPORT_COLS),
            )
            if cur.rowcount == 0:
                return False
            self._conn.execute(
                "DELETE FROM channel_report WHERE network_mac = ? AND channel = ? "
                "AND report_id NOT IN (SELECT report_id FROM channel_report "
                "WHERE network_mac = ? AND channel = ? "
                "ORDER BY measured_at DESC, received_at DESC LIMIT ?)",
                (values["network_mac"], channel, values["network_mac"], channel,
                 KEEP_REPORTS),
            )
            self._conn.commit()
        return True

    def reports(
        self,
        network_mac: str | None = None,
        channel: int | None = None,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        sql, args = "SELECT * FROM channel_report", []
        where = []
        if network_mac is not None:
            where.append("network_mac = ?")
            args.append(network_mac)
        if channel is not None:
            where.append("channel = ?")
            args.append(channel)
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY measured_at DESC, received_at DESC"
        if limit is not None:
            sql += " LIMIT ?"
            args.append(limit)
        with self._lock:
            return [dict(r) for r in self._conn.execute(sql, args)]

    def newest_reports(self, per_channel: int = 20) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM (SELECT *, ROW_NUMBER() OVER (PARTITION BY "
                "network_mac, channel ORDER BY measured_at DESC, received_at DESC) "
                "AS rn FROM channel_report) WHERE rn <= ? "
                "ORDER BY network_mac, channel, rn", (per_channel,)
            ).fetchall()
        return [{k: r[k] for k in _REPORT_COLS} for r in rows]

    def map_seen(
        self, name: str, channel: int, seen_at: float, group: int | None = None
    ) -> dict[str, Any]:
        derived = _derived_channel(name)
        with self._lock:
            row = self.get_row(name)
            if row is None:
                is_default = channel == derived
                row = {
                    "name": name,
                    "channel": channel if is_default else None,
                    "kind": KIND_DEFAULT if is_default else KIND_NONE,
                    "owner_host": None,
                    "set_at": seen_at if is_default else None,
                    "last_seen": seen_at,
                    "seen_channel": channel,
                    "version_ts": seen_at,
                    "version_host": self.host,
                    "radio_group": None,
                    "seen_group": group,
                }
                self._put(row)
                self._bump_rev()
            else:
                if seen_at > row["last_seen"]:
                    row["last_seen"] = seen_at
                    if group is not None or channel != row["seen_channel"]:
                        row["seen_group"] = group
                    row["seen_channel"] = channel
                if row["kind"] == KIND_NONE and channel == derived:
                    row.update(
                        channel=channel, kind=KIND_DEFAULT, set_at=seen_at,
                        version_ts=max(seen_at, row["version_ts"]),
                        version_host=self.host,
                    )
                    self._bump_rev()
                self._put(row)
            self._conn.commit()
            return row

    def map_row(self, incoming: dict[str, Any]) -> bool:
        """Merge a replicated row; True when it replaced the stored one."""
        with self._lock:
            row = self.get_row(incoming["name"])
            new = {c: incoming.get(c) for c in _MAP_COLS}
            if row is not None:
                if (incoming["version_ts"], incoming["version_host"]) <= (
                    row["version_ts"], row["version_host"]
                ):
                    if new["last_seen"] > row["last_seen"]:
                        row["last_seen"] = new["last_seen"]
                        row["seen_channel"] = new["seen_channel"]
                        row["seen_group"] = new["seen_group"]
                        self._put(row)
                        self._conn.commit()
                    return False
                if row["last_seen"] > new["last_seen"]:
                    new["last_seen"] = row["last_seen"]
                    new["seen_channel"] = row["seen_channel"]
                    new["seen_group"] = row["seen_group"]
            if row is None or (row["channel"], row["radio_group"], row["kind"]) != (
                new["channel"], new["radio_group"], new["kind"]
            ):
                self._bump_rev()
            self._put(new)
            self._conn.commit()
            return True

    def _next_version(self, row: dict[str, Any] | None) -> float:
        now = self._clock()
        return now if row is None else max(now, row["version_ts"] + 1e-6)

    def _write(
        self, name: str, channel: int | None, kind: str, owner: str | None,
        ts: float | None = None, forget_seen: bool = False, touch: bool = False,
        group: int | None = None,
    ) -> dict[str, Any]:
        old = self.get_row(name)
        now = self._clock()
        row = {
            "name": name,
            "channel": channel,
            "kind": kind,
            "owner_host": owner,
            "set_at": now,
            "last_seen": now if touch or not old else old["last_seen"],
            "seen_channel": None if forget_seen or not old else old["seen_channel"],
            "version_ts": ts if ts is not None else self._next_version(old),
            "version_host": self.host,
            "radio_group": group,
            "seen_group": None if forget_seen or not old else old["seen_group"],
        }
        if old is None or (old["channel"], old["radio_group"], old["kind"]) != (
            channel, group, kind
        ):
            self._bump_rev()
        self._put(row)
        return row

    def commit_row(
        self, name: str, channel: int, displaces: str | None = None,
        group: int | None = None,
    ) -> list[dict[str, Any]]:
        """Write the reserved row (and a tombstone for ``displaces``)."""
        with self._lock:
            rows = [self._write(name, channel, KIND_RESERVED, self.host, forget_seen=True, touch=True, group=group)]
            if displaces and displaces != name:
                rows.append(self._write(displaces, None, KIND_NONE, None, forget_seen=True))
            self._conn.commit()
            return rows

    def clear_row(self, name: str) -> dict[str, Any]:
        with self._lock:
            row = self._write(name, None, KIND_NONE, None, forget_seen=True)
            self._conn.commit()
            return row

    def displace(self, name: str) -> dict[str, Any]:
        return self.clear_row(name)

    def occupied_channels(self) -> dict[int, list[str]]:
        out: dict[int, list[str]] = {}
        for r in self.map_rows():
            if r["kind"] in (KIND_RESERVED, KIND_DEFAULT) and r["channel"] is not None:
                out.setdefault(r["channel"], []).append(r["name"])
        return out

    def marked_rows(self) -> list[dict[str, Any]]:
        occupied = self.occupied_channels()
        rows = self.map_rows()
        for r in rows:
            r["conflict"] = (
                r["kind"] != KIND_NONE
                and r["channel"] is not None
                and len(occupied.get(r["channel"], ())) > 1
            )
            seen = r["seen_channel"]
            r["mismatch"] = seen is not None and (
                (r["kind"] == KIND_RESERVED and (
                    seen != r["channel"]
                    or (None not in (r["seen_group"], r["radio_group"])
                        and r["seen_group"] != r["radio_group"])
                ))
                or r["kind"] == KIND_NONE
            )
        return rows
