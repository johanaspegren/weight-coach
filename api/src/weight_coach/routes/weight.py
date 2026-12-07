import json
from datetime import timedelta, timezone

from fastapi import APIRouter, HTTPException, Query

from ..db import connect
from ..models import WeightIn
from ..weights import TZ, local_today, record_weight

router = APIRouter(prefix="/weight", tags=["weight"])

# Sources written by internal code paths only, never via this endpoint.
RESERVED_SOURCES = {"legacy", "tuya", "discord"}


@router.post("")
def add_weight(entry: WeightIn):
    d = entry.date.isoformat()
    source = entry.source or "manual"
    if source in RESERVED_SOURCES:
        raise HTTPException(status_code=422, detail=f"source '{source}' is reserved")
    event_key = entry.event_key
    if event_key is None and entry.source and entry.measured_at is not None:
        # Automated clients (scale-sniffer) retry on network errors; the
        # measurement time identifies the reading, so retries are idempotent.
        event_key = entry.measured_at.astimezone(timezone.utc).isoformat()
    raw = {"impedance": entry.impedance} if entry.impedance is not None else None
    with connect() as c:
        duplicate = event_key is not None and c.execute(
            "SELECT 1 FROM weigh_ins WHERE source = ? AND event_key = ?", (source, event_key)
        ).fetchone() is not None
        try:
            record_weight(c, day=d, weight_kg=entry.weight_kg, source=source,
                          measured_at=entry.measured_at, event_key=event_key, raw=raw)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        c.execute("UPDATE daily SET waist_cm = COALESCE(?, waist_cm) WHERE date = ?", (entry.waist_cm, d))
        if raw is not None and entry.measured_at is not None and not duplicate:
            # Latest scale snapshot for the Detail "Scale" card (same shape as the Tuya blob).
            blob = {
                "read_at": entry.measured_at.astimezone(TZ).isoformat(timespec="seconds"),
                "weight_kg": entry.weight_kg,
                "source": source,
                "properties": [{"code": "impedance (ohm)", "value": entry.impedance}],
            }
            c.execute("UPDATE daily SET scale_json = ? WHERE date = ?", (json.dumps(blob), d))
    return {"ok": True, "date": d, "duplicate": duplicate}


@router.get("/history")
def history(days: int = Query(default=30, ge=1, le=3650)):
    """Every timestamped weigh-in of the last N days, with impedance when known."""
    since = (local_today() - timedelta(days=days - 1)).isoformat()
    with connect() as c:
        rows = c.execute(
            "SELECT date, measured_at, weight_kg, source, raw_json FROM weigh_ins "
            "WHERE date >= ? AND source != 'legacy' ORDER BY measured_at", (since,)
        ).fetchall()
    out = []
    for r in rows:
        raw = json.loads(r["raw_json"]) if r["raw_json"] else {}
        out.append({
            "date": r["date"],
            "measured_at": r["measured_at"],
            "weight_kg": r["weight_kg"],
            "source": r["source"],
            "impedance": raw.get("impedance") if isinstance(raw, dict) else None,
        })
    return out
