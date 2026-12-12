"""Channel map client operations shared by the local and remote APIs."""

from __future__ import annotations

import uuid
from typing import Any, Callable

from mbtools.registry import netident
from mbtools.registry.channelmap import ChannelMap, ChannelMapError

CODE_INVALID_REQUEST = "invalid_request"
CODE_NO_CHANNEL_MAP = "no_channel_map"
EVENT_WATCH_MAP_ROW = "map_row"

CHANNEL_OPS = frozenset({
    "channels_report", "channels_scores", "channels_reports", "map_seen",
    "map_list", "map_free", "map_reserve", "map_commit", "map_release",
    "map_clear",
})


class _Invalid(Exception):
    pass


def _error(code: str, message: str, **extra: Any) -> dict[str, Any]:
    return {"ok": False, "code": code, "error": message, **extra}


def _number(req: dict[str, Any], key: str, *, required: bool = True,
            integer: bool = False) -> Any:
    value = req.get(key)
    if value is None:
        if required:
            raise _Invalid(f"{key!r} is required")
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _Invalid(f"{key!r} must be a number")
    if integer and value != int(value):
        raise _Invalid(f"{key!r} must be an integer")
    return int(value) if integer else value


def _text(req: dict[str, Any], key: str, *, required: bool = True) -> str | None:
    value = req.get(key)
    if value is None or value == "":
        if required:
            raise _Invalid(f"{key!r} is required")
        return None
    if not isinstance(value, str):
        raise _Invalid(f"{key!r} must be a string")
    return value


def attach_watch(
    cmap: ChannelMap, publish: Callable[[dict[str, Any]], None], host: str
) -> None:
    """Publish a ``map_row`` watch event for every row change, local or peer."""
    chained = cmap.row_listener

    def listener(row: dict[str, Any]) -> None:
        if chained is not None:
            chained(row)
        marked = next(
            (r for r in cmap.store.marked_rows() if r["name"] == row["name"]), row
        )
        publish({"type": EVENT_WATCH_MAP_ROW, "host": host, **marked})

    cmap.row_listener = listener


def handle(cmap: ChannelMap | None, op: str, req: dict[str, Any]) -> dict[str, Any]:
    if cmap is None:
        return _error(CODE_NO_CHANNEL_MAP, "this registry runs without a channel map")
    try:
        return _OPS[op](cmap, req)
    except _Invalid as exc:
        return _error(CODE_INVALID_REQUEST, str(exc))
    except ChannelMapError as exc:
        extra = {"holder": exc.holder} if exc.holder is not None else {}
        return _error(exc.code, str(exc), **extra)
    except ValueError as exc:
        return _error(CODE_INVALID_REQUEST, str(exc))


def _report(cmap: ChannelMap, req: dict[str, Any]) -> dict[str, Any]:
    mac = _text(req, "network_mac", required=False)
    label = _text(req, "network_label", required=False)
    if mac is None:
        mac = cmap.network()
        if mac is None:
            raise _Invalid("network_mac omitted and the current network is unknown")
        label = label or netident.wifi_label()
    mac = netident.normalize_mac(mac)
    report = {
        "report_id": _text(req, "report_id", required=False) or uuid.uuid4().hex,
        "network_mac": mac,
        "network_label": label,
        "channel": _number(req, "channel", integer=True),
        "loss_pct": float(_number(req, "loss_pct")),
        "polls_sent": _number(req, "polls_sent", integer=True),
        "polls_lost": _number(req, "polls_lost", integer=True),
        "window_s": float(_number(req, "window_s")),
        "robot": _text(req, "robot", required=False),
        "relay": _text(req, "relay", required=False),
        "reporter_host": cmap.host,
        "measured_at": float(
            _number(req, "measured_at", required=False) or cmap.now()
        ),
    }
    stored = cmap.add_report(report)
    row = next(
        (r for r in cmap.store.reports(mac, report["channel"])
         if r["report_id"] == report["report_id"]),
        None,
    )
    return {"ok": True, "stored": stored, "report": row or report}


def _scores(cmap: ChannelMap, req: dict[str, Any]) -> dict[str, Any]:
    mac = _text(req, "network_mac", required=False)
    mac = netident.normalize_mac(mac) if mac is not None else cmap.network()
    return {"ok": True, "network_mac": mac, "scores": cmap.scores(mac)}


def _reports(cmap: ChannelMap, req: dict[str, Any]) -> dict[str, Any]:
    mac = _text(req, "network_mac", required=False)
    channel = _number(req, "channel", required=False, integer=True)
    limit = _number(req, "limit", required=False, integer=True)
    if limit is not None and limit < 0:
        raise _Invalid("'limit' must not be negative")
    if mac is not None:
        mac = netident.normalize_mac(mac)
    return {"ok": True, "reports": cmap.store.reports(mac, channel, limit)}


def _group(req: dict[str, Any]) -> int | None:
    group = _number(req, "group", required=False, integer=True)
    if group is not None and not 0 <= group <= 255:
        raise _Invalid(f"group {group} outside 0-255")
    return group


def _seen(cmap: ChannelMap, req: dict[str, Any]) -> dict[str, Any]:
    name = _text(req, "name")
    channel = _number(req, "channel", integer=True)
    if not 0 <= channel <= 83:
        raise _Invalid(f"channel {channel} outside 0-83")
    seen_at = _number(req, "seen_at", required=False)
    return {"ok": True, "row": cmap.seen(
        name, channel, float(seen_at if seen_at is not None else cmap.now()),
        _group(req),
    )}


def _list(cmap: ChannelMap, req: dict[str, Any]) -> dict[str, Any]:
    return {"ok": True, "rows": cmap.store.marked_rows()}


def _free(cmap: ChannelMap, req: dict[str, Any]) -> dict[str, Any]:
    return {"ok": True, "channels": cmap.free_channels()}


def _reserve(cmap: ChannelMap, req: dict[str, Any]) -> dict[str, Any]:
    name = _text(req, "name")
    channel = _number(req, "channel", required=False, integer=True)
    return {"ok": True, **cmap.reserve(name, channel, _group(req))}


def _commit(cmap: ChannelMap, req: dict[str, Any]) -> dict[str, Any]:
    return {"ok": True, "row": cmap.commit(_text(req, "claim_id"))}


def _release(cmap: ChannelMap, req: dict[str, Any]) -> dict[str, Any]:
    return {"ok": True, "released": cmap.release(_text(req, "claim_id"))}


def _clear(cmap: ChannelMap, req: dict[str, Any]) -> dict[str, Any]:
    return {"ok": True, "row": cmap.clear(_text(req, "name"))}


_OPS: dict[str, Callable[[ChannelMap, dict[str, Any]], dict[str, Any]]] = {
    "channels_report": _report,
    "channels_scores": _scores,
    "channels_reports": _reports,
    "map_seen": _seen,
    "map_list": _list,
    "map_free": _free,
    "map_reserve": _reserve,
    "map_commit": _commit,
    "map_release": _release,
    "map_clear": _clear,
}
