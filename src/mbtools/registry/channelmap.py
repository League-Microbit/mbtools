"""Channel map service: peer-side event handling, claims, snapshot payloads."""

from __future__ import annotations

import logging
import os
import random
import threading
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable

from mbtools.registry import netident
from mbtools.relay.naming import name_to_radio
from mbtools.registry.store import STATE_CONNECTED
from mbtools.registry.channelstore import (
    KIND_DEFAULT,
    KIND_NONE,
    KIND_RESERVED,
    ChannelStore,
)

logger = logging.getLogger(__name__)

EVENT_CHANNEL_REPORT = "channel_report"
EVENT_MAP_SEEN = "map_seen"
EVENT_MAP_CLAIM = "map_claim"
EVENT_MAP_ACK = "map_ack"
EVENT_MAP_NACK = "map_nack"
EVENT_MAP_RELEASE = "map_release"
EVENT_MAP_ROW = "map_row"

NACK_HELD = "held"
NACK_CLAIMED = "claimed"
NACK_RECENT = "recent"

CLAIM_TTL_S = 30.0
RECENT_S = 86400.0
ACK_TIMEOUT_S = 2.0
MAX_ATTEMPTS = 5
MIN_ASSIGNABLE = 11
MAX_ASSIGNABLE = 83
GOOD_LOSS_PCT = 5.0
SCORE_REPORTS = 5
RANGE_ENV = "MBREGISTRY_CHANNEL_RANGE"

_ROW_COLS = (
    "name", "channel", "kind", "owner_host", "set_at", "last_seen",
    "seen_channel", "version_ts", "version_host", "radio_group", "seen_group",
)
_KINDS = (KIND_RESERVED, KIND_DEFAULT, KIND_NONE)


@dataclass
class Claim:
    claim_id: str
    host: str
    name: str
    channel: int
    claimed_at: float
    displaces: str | None
    expires: float
    own: bool = False
    group: int | None = None

    def key(self) -> tuple[float, str]:
        return (self.claimed_at, self.host)


class ChannelMapError(Exception):
    code = "error"

    def __init__(self, message: str = "", holder: str | None = None) -> None:
        super().__init__(message or self.code)
        self.holder = holder


class NotOwner(ChannelMapError):
    code = "not_owner"


class NoChannel(ChannelMapError):
    code = "no_channel"


class Held(ChannelMapError):
    code = "held"


class Claimed(ChannelMapError):
    code = "claimed"


class Recent(ChannelMapError):
    code = "recent"


class ClaimExpired(ChannelMapError):
    code = "claim_expired"


class UnknownClaim(ChannelMapError):
    code = "unknown_claim"


class ChannelOutOfRange(ChannelMapError):
    code = "channel_out_of_range"


_NACK_ERRORS = {NACK_HELD: Held, NACK_CLAIMED: Claimed, NACK_RECENT: Recent}


@dataclass
class _Waiter:
    peers: list[str]
    answers: dict[str, dict[str, Any]] = field(default_factory=dict)

    def nack(self) -> dict[str, Any] | None:
        for event in self.answers.values():
            if event.get("type") == EVENT_MAP_NACK:
                return event
        return None

    def silent(self) -> list[str]:
        return [p for p in self.peers if p not in self.answers]


def device_owner_check(store: Any) -> Callable[[str], bool]:
    """Owned: a connected local device row (real or virtual) of that name."""
    def is_owned(name: str) -> bool:
        want = name.lower()
        for rec in store.list_devices():
            if rec.host is None and rec.state == STATE_CONNECTED and want in (
                (rec.device_name or "").lower(),
                (rec.chip_identity_name or "").lower(),
            ):
                return True
        return False
    return is_owned


def _range_from_env() -> tuple[int, int]:
    text = os.environ.get(RANGE_ENV)
    if text:
        try:
            lo, hi = (int(p) for p in text.split("-"))
            if 0 <= lo <= hi <= MAX_ASSIGNABLE:
                return lo, hi
        except ValueError:
            pass
        logger.warning("ignoring invalid %s=%r", RANGE_ENV, text)
    return MIN_ASSIGNABLE, MAX_ASSIGNABLE


Publisher = Callable[[str, dict[str, Any]], None]


class ChannelMap:
    def __init__(
        self,
        store: ChannelStore,
        host: str | None = None,
        publisher: Publisher | None = None,
        reachable_map_peers: Callable[[], list[str]] | None = None,
        is_owned: Callable[[str], bool] | None = None,
        network: Callable[[], str | None] | None = None,
        rng: random.Random | None = None,
        ack_timeout_s: float = ACK_TIMEOUT_S,
        channel_range: tuple[int, int] | None = None,
    ) -> None:
        self.store = store
        self.host = host or store.host
        self.publisher = publisher
        self.reachable_map_peers = reachable_map_peers
        self.on_answer: Callable[[str, dict[str, Any]], None] | None = None
        self.on_change: Callable[[], None] | None = None
        self.row_listener: Callable[[dict[str, Any]], None] | None = None
        self.is_owned = is_owned or (lambda name: False)
        self.network = network or netident.current_network
        self.rng = rng or random.Random()
        self.ack_timeout_s = ack_timeout_s
        self.channel_range = channel_range or _range_from_env()
        self._claims: dict[str, Claim] = {}
        self._expired: list[str] = []
        self._waiters: dict[str, _Waiter] = {}
        self._cond = threading.Condition()
        self._lock = threading.RLock()
        self._last_rev = store.map_rev()

    def now(self) -> float:
        return self.store.now()

    def reserved_link(self, name: str) -> tuple[int, int, float] | None:
        """(channel, group, set_at) for a robot holding a reserved row, else None."""
        row = self.store.get_row(name)
        if row is None or row["kind"] != KIND_RESERVED:
            return None
        group = row["radio_group"]
        if group is None:
            try:
                group = name_to_radio(name)[1]
            except ValueError:
                return None
        return row["channel"], group, row["set_at"] or row["version_ts"] or 0.0

    def publish(self, event_type: str, payload: dict[str, Any]) -> None:
        if self.publisher is not None:
            self.publisher(event_type, payload)

    def publish_report(self, report: dict[str, Any]) -> None:
        self.publish(EVENT_CHANNEL_REPORT, {
            k: v for k, v in report.items() if k != "received_at"
        })

    def publish_seen(
        self, name: str, channel: int, seen_at: float, group: int | None = None
    ) -> None:
        self.publish(EVENT_MAP_SEEN, {
            "name": name, "channel": channel, "seen_at": seen_at, "group": group,
        })

    def publish_claim(self, claim: Claim) -> None:
        self.publish(EVENT_MAP_CLAIM, {
            "claim_id": claim.claim_id, "name": claim.name,
            "channel": claim.channel, "claimed_at": claim.claimed_at,
            "displaces": claim.displaces,
        })

    def publish_release(self, claim_id: str) -> None:
        self.publish(EVENT_MAP_RELEASE, {"claim_id": claim_id})

    def publish_row(self, row: dict[str, Any]) -> None:
        self.publish(EVENT_MAP_ROW, {c: row.get(c) for c in _ROW_COLS})

    def notify_changed(self) -> None:
        rev = self.store.map_rev()
        if rev != self._last_rev:
            self._last_rev = rev
            if self.on_change is not None:
                self.on_change()

    def add_own_claim(
        self, claim_id: str, name: str, channel: int, claimed_at: float,
        displaces: str | None = None, ttl: float = CLAIM_TTL_S,
        group: int | None = None,
    ) -> Claim:
        claim = Claim(
            claim_id, self.host, name, channel, claimed_at, displaces,
            self.now() + ttl, own=True, group=group,
        )
        with self._lock:
            self._claims[claim_id] = claim
        return claim

    def drop_claim(self, claim_id: str) -> Claim | None:
        with self._lock:
            return self._claims.pop(claim_id, None)

    def live_claims(self) -> list[Claim]:
        with self._lock:
            self._expire()
            return list(self._claims.values())

    def _expire(self) -> None:
        now = self.now()
        for cid in [c for c, v in self._claims.items() if v.expires <= now]:
            if self._claims[cid].own:
                self._expired = (self._expired + [cid])[-100:]
            del self._claims[cid]

    def snapshot_payload(self) -> dict[str, Any]:
        return {
            "map": self.store.map_rows(),
            "reports": self.store.newest_reports(20),
        }

    def apply_snapshot(self, host: str, reply: dict[str, Any]) -> None:
        for row in reply.get("map") or []:
            self._apply_row(host, row)
        for report in reply.get("reports") or []:
            self._apply_report(host, report)
        self.notify_changed()

    def handle_event(self, host: str, event: dict[str, Any]) -> bool:
        """Apply one map event from ``host``; False for a foreign event type."""
        handler = {
            EVENT_CHANNEL_REPORT: self._apply_report,
            EVENT_MAP_SEEN: self._apply_seen,
            EVENT_MAP_CLAIM: self._apply_claim,
            EVENT_MAP_ACK: self._apply_answer,
            EVENT_MAP_NACK: self._apply_answer,
            EVENT_MAP_RELEASE: self._apply_release,
            EVENT_MAP_ROW: self._apply_row,
        }.get(event.get("type"))
        if handler is None:
            return False
        try:
            handler(host, event)
        except (KeyError, TypeError, ValueError):
            logger.warning(
                "peering: malformed %s event from %s: %r",
                event.get("type"), host, event,
            )
        self.notify_changed()
        return True

    def _apply_report(self, host: str, event: dict[str, Any]) -> None:
        try:
            self.store.store_report(event)
        except ValueError as exc:
            logger.warning("peering: dropping report from %s: %s", host, exc)

    def _apply_seen(self, host: str, event: dict[str, Any]) -> None:
        row = self.store.map_seen(
            str(event["name"]), int(event["channel"]), float(event["seen_at"]),
            None if event.get("group") is None else int(event["group"]),
        )
        self._tell(row)

    def _apply_row(self, host: str, event: dict[str, Any]) -> None:
        if event["kind"] not in _KINDS:
            raise ValueError("kind")
        for col in ("name", "last_seen", "version_ts", "version_host"):
            if event[col] is None:
                raise ValueError(col)
        changed = self.store.map_row(event)
        with self._lock:
            for cid in [
                c for c, v in self._claims.items()
                if not v.own and v.name == event["name"]
            ]:
                del self._claims[cid]
        if changed:
            self._tell(self.store.get_row(event["name"]))

    def _tell(self, row: dict[str, Any] | None) -> None:
        if row is not None and self.row_listener is not None:
            self.row_listener(row)

    def _apply_answer(self, host: str, event: dict[str, Any]) -> None:
        with self._cond:
            waiter = self._waiters.get(event["claim_id"])
            if waiter is not None:
                waiter.answers.setdefault(host, event)
                self._cond.notify_all()
        if self.on_answer is not None:
            self.on_answer(host, event)

    def _apply_release(self, host: str, event: dict[str, Any]) -> None:
        with self._lock:
            claim = self._claims.get(event["claim_id"])
            if claim is not None and not claim.own and claim.host == host:
                del self._claims[claim.claim_id]

    def _apply_claim(self, host: str, event: dict[str, Any]) -> None:
        incoming = Claim(
            claim_id=str(event["claim_id"]), host=host,
            name=str(event["name"]), channel=int(event["channel"]),
            claimed_at=float(event["claimed_at"]),
            displaces=event.get("displaces"), expires=0.0,
        )
        with self._lock:
            self._expire()
            known = self._claims.get(incoming.claim_id)
            if known is not None:
                if not known.own:
                    self.publish(EVENT_MAP_ACK, {"claim_id": incoming.claim_id})
                return
            refusal = self._refusal(incoming)
            if refusal is None:
                incoming.expires = self.now() + CLAIM_TTL_S
                self._claims[incoming.claim_id] = incoming
        if refusal is None:
            self.publish(EVENT_MAP_ACK, {"claim_id": incoming.claim_id})
        else:
            reason, holder = refusal
            self.publish(EVENT_MAP_NACK, {
                "claim_id": incoming.claim_id, "reason": reason, "holder": holder,
            })

    def _refusal(self, claim: Claim) -> tuple[str, str | None] | None:
        for name in self.store.occupied_channels().get(claim.channel, ()):
            if name != claim.name and name != claim.displaces:
                return NACK_HELD, name
        if claim.displaces is not None:
            row = self.store.get_row(claim.displaces)
            if row is not None and self.now() - row["last_seen"] < RECENT_S:
                return NACK_RECENT, claim.displaces
        rivals = [
            c for c in self._claims.values()
            if c.channel == claim.channel and c.claim_id != claim.claim_id
        ]
        for rival in rivals:
            if rival.key() < claim.key():
                return NACK_CLAIMED, rival.name
        for rival in rivals:
            if not rival.own:
                del self._claims[rival.claim_id]
        return None

    def assignable(self) -> range:
        return range(self.channel_range[0], self.channel_range[1] + 1)

    def _claimed_channels(self) -> set[int]:
        return {c.channel for c in self.live_claims()}

    def scores(self, network_mac: str | None = None) -> list[dict[str, Any]]:
        """Per assignable channel: mean loss of the newest reports, or None."""
        mac = network_mac if network_mac is not None else self.network()
        occupied = self.store.occupied_channels()
        out = []
        for ch in self.assignable():
            recent = (
                self.store.reports(mac, ch, SCORE_REPORTS) if mac else []
            )
            out.append({
                "channel": ch,
                "score": (
                    sum(r["loss_pct"] for r in recent) / len(recent)
                    if recent else None
                ),
                "reports": len(recent),
                "newest": recent[0]["measured_at"] if recent else None,
                "occupant": occupied.get(ch, [None])[0],
            })
        return out

    def free_channels(self, exclude: set[int] | None = None) -> list[int]:
        occupied = self.store.occupied_channels()
        claimed = self._claimed_channels()
        skip = exclude or set()
        scored = {
            s["channel"]: s["score"] for s in self.scores()
            if s["channel"] not in occupied
            and s["channel"] not in claimed
            and s["channel"] not in skip
        }
        good = sorted(
            (c for c, v in scored.items() if v is not None and v < GOOD_LOSS_PCT),
            key=lambda c: (scored[c], c),
        )
        unknown = sorted(c for c, v in scored.items() if v is None)
        self.rng.shuffle(unknown)
        rest = sorted(
            (c for c, v in scored.items() if v is not None and v >= GOOD_LOSS_PCT),
            key=lambda c: (scored[c], c),
        )
        return good + unknown + rest

    def _displacement(self, name: str, exclude: set[int]) -> tuple[int, str] | None:
        claimed = self._claimed_channels()
        now = self.now()
        best: dict[str, Any] | None = None
        for row in self.store.map_rows():
            if (
                row["name"] == name
                or row["kind"] not in (KIND_RESERVED, KIND_DEFAULT)
                or row["channel"] is None
                or row["channel"] not in self.assignable()
                or row["channel"] in claimed
                or row["channel"] in exclude
                or now - row["last_seen"] <= RECENT_S
            ):
                continue
            if best is None or row["last_seen"] < best["last_seen"]:
                best = row
        return (best["channel"], best["name"]) if best else None

    def _local_conflict(
        self, name: str, channel: int, displaces: str | None
    ) -> ChannelMapError | None:
        for other in self.store.occupied_channels().get(channel, ()):
            if other != name and other != displaces:
                return Held(f"channel {channel} held by {other}", other)
        for claim in self.live_claims():
            if claim.channel == channel:
                return Claimed(f"channel {channel} claimed by {claim.name}", claim.name)
        return None

    def reserve(
        self, name: str, channel: int | None = None, group: int | None = None
    ) -> dict[str, Any]:
        """Claim a channel for ``name``; returns claim_id, channel, displaces.

        ``group`` is recorded with the channel on commit; None means the
        group the name derives. Channels alone are exclusive.
        """
        if not self.is_owned(name):
            raise NotOwner(f"{name} is not attached to this host")
        if channel is not None:
            if channel not in self.assignable():
                raise ChannelOutOfRange(
                    f"channel {channel} outside "
                    f"{self.channel_range[0]}-{self.channel_range[1]}"
                )
            error = self._local_conflict(name, channel, None)
            if error is not None:
                raise error
            error, granted = self._attempt(name, channel, None, group)
            if error is not None:
                raise error
            return granted
        tried: set[int] = set()
        last: ChannelMapError | None = None
        for _ in range(MAX_ATTEMPTS):
            free = self.free_channels(tried)
            if free:
                pick, displaces = free[0], None
            else:
                taken = self._displacement(name, tried)
                if taken is None:
                    break
                pick, displaces = taken
            tried.add(pick)
            last, granted = self._attempt(name, pick, displaces, group)
            if last is None:
                return granted
        raise NoChannel(
            "no channel available" + (f" (last refusal: {last.code})" if last else "")
        )

    def _attempt(
        self, name: str, channel: int, displaces: str | None, group: int | None
    ) -> tuple[ChannelMapError | None, dict[str, Any]]:
        claim = self.add_own_claim(
            uuid.uuid4().hex, name, channel, self.now(), displaces, group=group
        )
        peers = list(self.reachable_map_peers() if self.reachable_map_peers else [])
        waiter = _Waiter(peers)
        with self._cond:
            self._waiters[claim.claim_id] = waiter
        try:
            self.publish_claim(claim)
            for round_ in (1, 2):
                with self._cond:
                    self._cond.wait_for(
                        lambda: waiter.nack() is not None or not waiter.silent(),
                        timeout=self.ack_timeout_s,
                    )
                    nack = waiter.nack()
                    silent = waiter.silent()
                if nack is not None or not silent:
                    break
                if round_ == 1:
                    self.publish_claim(claim)
            else:
                logger.warning(
                    "channel claim %s: no answer from %s; treating as unreachable",
                    claim.claim_id, ", ".join(silent),
                )
        finally:
            with self._cond:
                self._waiters.pop(claim.claim_id, None)
        if nack is not None:
            self.drop_claim(claim.claim_id)
            self.publish_release(claim.claim_id)
            reason = nack.get("reason")
            error = _NACK_ERRORS.get(reason, ChannelMapError)(
                f"channel {channel} refused: {reason}", nack.get("holder")
            )
            return error, {}
        return None, {
            "claim_id": claim.claim_id, "channel": channel, "displaces": displaces,
        }

    def _own_claim(self, claim_id: str) -> Claim:
        with self._lock:
            self._expire()
            claim = self._claims.get(claim_id)
            if claim is not None and claim.own:
                return claim
            if claim_id in self._expired:
                raise ClaimExpired(f"claim {claim_id} expired")
        raise UnknownClaim(f"unknown claim {claim_id}")

    def commit(self, claim_id: str) -> dict[str, Any]:
        """Write the reserved row; returns it."""
        claim = self._own_claim(claim_id)
        if not self.is_owned(claim.name):
            raise NotOwner(f"{claim.name} is not attached to this host")
        for other in self.store.occupied_channels().get(claim.channel, ()):
            if other not in (claim.name, claim.displaces):
                raise Held(f"channel {claim.channel} held by {other}", other)
        rows = self.store.commit_row(
            claim.name, claim.channel, claim.displaces, claim.group
        )
        self.drop_claim(claim_id)
        for row in rows:
            self.publish_row(row)
            self._tell(row)
        self.notify_changed()
        return rows[0]

    def release(self, claim_id: str) -> bool:
        with self._lock:
            claim = self._claims.get(claim_id)
            if claim is None or not claim.own:
                return False
            del self._claims[claim_id]
        self.publish_release(claim_id)
        return True

    def clear(self, name: str) -> dict[str, Any]:
        if not self.is_owned(name):
            raise NotOwner(f"{name} is not attached to this host")
        row = self.store.clear_row(name)
        self.publish_row(row)
        self._tell(row)
        self.notify_changed()
        return row

    def add_report(self, report: dict[str, Any]) -> bool:
        """Store and publish a report; False for a duplicate, ValueError when invalid."""
        stored = self.store.store_report(report)
        if stored:
            self.publish_report(report)
            self.notify_changed()
        return stored

    def seen(
        self, name: str, channel: int, seen_at: float, group: int | None = None
    ) -> dict[str, Any]:
        before = self.store.get_row(name)
        row = self.store.map_seen(name, channel, seen_at, group)
        self.publish_seen(name, channel, seen_at, group)
        keys = ("channel", "kind", "seen_channel", "seen_group")
        if before is None or any(before[k] != row[k] for k in keys):
            self._tell(row)
        self.notify_changed()
        return row
