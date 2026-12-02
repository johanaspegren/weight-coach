from fastapi import APIRouter, HTTPException

from ..db import connect
from ..models import WeightIn
from ..weights import record_weight

router = APIRouter(prefix="/weight", tags=["weight"])


@router.post("")
def add_weight(entry: WeightIn):
    d = entry.date.isoformat()
    with connect() as c:
        try:
            record_weight(c, day=d, weight_kg=entry.weight_kg, source='manual', measured_at=entry.measured_at)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        c.execute("UPDATE daily SET waist_cm = COALESCE(?, waist_cm) WHERE date = ?", (entry.waist_cm, d))
    return {"ok": True, "date": d}
