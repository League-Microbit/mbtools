"""Channel map service: peer-side event handling, claims, snapshot payloads."""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from typing import Any, Callable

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

_ROW_COLS = (
    "name", "channel", "kind", "owner_host", "set_at", "last_seen",
    "seen_channel", "version_ts", "version_host",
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

    def key(self) -> tuple[float, str]:
        return (self.claimed_at, self.host)


Publisher = Callable[[str, dict[str, Any]], None]


class ChannelMap:
    def __init__(
        self,
        store: ChannelStore,
        host: str | None = None,
        publisher: Publisher | None = None,
        reachable_map_peers: Callable[[], list[str]] | None = None,
    ) -> None:
        self.store = store
        self.host = host or store.host
        self.publisher = publisher
        self.reachable_map_peers = reachable_map_peers
        self.on_answer: Callable[[str, dict[str, Any]], None] | None = None
        self.on_change: Callable[[], None] | None = None
        self.row_listener: Callable[[dict[str, Any]], None] | None = None
        self._claims: dict[str, Claim] = {}
        self._lock = threading.RLock()
        self._last_rev = store.map_rev()

    def now(self) -> float:
        return self.store.now()

    def publish(self, event_type: str, payload: dict[str, Any]) -> None:
        if self.publisher is not None:
            self.publisher(event_type, payload)

    def publish_report(self, report: dict[str, Any]) -> None:
        self.publish(EVENT_CHANNEL_REPORT, {
            k: v for k, v in report.items() if k != "received_at"
        })

    def publish_seen(self, name: str, channel: int, seen_at: float) -> None:
        self.publish(EVENT_MAP_SEEN, {
            "name": name, "channel": channel, "seen_at": seen_at,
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
    ) -> Claim:
        claim = Claim(
            claim_id, self.host, name, channel, claimed_at, displaces,
            self.now() + ttl, own=True,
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
            str(event["name"]), int(event["channel"]), float(event["seen_at"])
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
