"""Provider health endpoint — exposes the sync_status table with staleness flags."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi import APIRouter

from ..config import settings
from ..db import connect

router = APIRouter(prefix="/health", tags=["health"])

# How long we consider each source "fresh" before flagging as stale.
STALE_AFTER: dict[str, timedelta] = {
    "oura": timedelta(hours=24),
    "garmin": timedelta(hours=2),
    "tuya": timedelta(hours=1),
    "scale-sniffer": timedelta(minutes=20),
    "scale": timedelta(minutes=20),
}
DEFAULT_STALE = timedelta(hours=24)


def _parse(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None


def _configured_sources() -> set[str]:
    """Only surface sources the user has actually set up — unused providers
    would just show as perpetually stale noise otherwise."""
    cfg: set[str] = set()
    if settings.oura_token:
        cfg.add("oura")
    if settings.garmin_email:
        cfg.add("garmin")
    if settings.tuya_device_id:
        cfg.add("tuya")
    # scale-sniffer registers via its own heartbeat; include it if any row exists.
    cfg.update({"scale-sniffer", "scale"})
    return cfg


@router.get("/providers")
def providers():
    with connect() as c:
        rows = c.execute(
            "SELECT source, attempted_at, succeeded_at, error FROM sync_status"
        ).fetchall()
    allowed = _configured_sources()
    rows = [r for r in rows if r["source"] in allowed]

    now = datetime.now(timezone.utc)
    out = []
    for r in rows:
        succeeded = _parse(r["succeeded_at"])
        attempted = _parse(r["attempted_at"])
        stale_after = STALE_AFTER.get(r["source"], DEFAULT_STALE)
        age_s = int((now - succeeded).total_seconds()) if succeeded else None
        stale = succeeded is None or (now - succeeded) > stale_after
        status: str
        if r["error"]:
            status = "error"
        elif stale:
            status = "stale"
        else:
            status = "ok"
        out.append({
            "source": r["source"],
            "status": status,
            "attempted_at": r["attempted_at"],
            "succeeded_at": r["succeeded_at"],
            "age_seconds": age_s,
            "stale_after_seconds": int(stale_after.total_seconds()),
            "error": r["error"],
        })
    out.sort(key=lambda x: x["source"])
    return out
