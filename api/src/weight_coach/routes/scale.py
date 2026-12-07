"""Scale reader health. The LAN scale-sniffer (Pi Zero) posts a heartbeat every
few minutes; the dashboard's "scale sync" status uses the freshest source."""
from datetime import datetime, timezone

from fastapi import APIRouter
from pydantic import BaseModel, Field

from ..db import connect

router = APIRouter(prefix="/scale", tags=["scale"])


class HeartbeatIn(BaseModel):
    source: str = Field(default="scale-sniffer", pattern=r"^[a-z0-9][a-z0-9-]{0,39}$")
    error: str | None = Field(default=None, max_length=500)


@router.post("/heartbeat")
def heartbeat(hb: HeartbeatIn):
    now = datetime.now(timezone.utc).isoformat()
    with connect() as c:
        c.execute(
            """
            INSERT INTO sync_status(source, attempted_at, succeeded_at, error)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(source) DO UPDATE SET
                attempted_at = excluded.attempted_at,
                succeeded_at = COALESCE(excluded.succeeded_at, sync_status.succeeded_at),
                error = excluded.error
            """,
            (hb.source, now, None if hb.error else now, hb.error),
        )
    return {"ok": True}
