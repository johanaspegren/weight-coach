import json

from fastapi import APIRouter, Query

from ..config import settings
from ..db import connect
from ..weights import local_today, morning_readings, rolling_average, weight_summary

router = APIRouter(prefix="/daily", tags=["daily"])


@router.get("/detail")
def detail(date: str = Query(..., description="YYYY-MM-DD")):
    """Everything known about one date: daily row, Oura raw, meals, workouts."""
    with connect() as c:
        daily = c.execute("SELECT * FROM daily WHERE date = ?", (date,)).fetchone()
        weigh_ins = c.execute("SELECT * FROM weigh_ins WHERE date = ? ORDER BY measured_at, created_at", (date,)).fetchall()
        morning = morning_readings(c).get(date)
        oura = c.execute("SELECT * FROM oura_raw WHERE date = ?", (date,)).fetchone()
        garmin = c.execute("SELECT * FROM garmin_raw WHERE date = ?", (date,)).fetchone()
        meals = c.execute(
            "SELECT * FROM meals WHERE date = ? ORDER BY created_at ASC", (date,)
        ).fetchall()
        workouts = c.execute(
            "SELECT * FROM workouts WHERE date = ? ORDER BY created_at ASC", (date,)
        ).fetchall()

    def _decode_json(d, keys):
        for key in keys:
            if d and d.get(key):
                try:
                    d[key.replace("_json", "")] = json.loads(d[key])
                except (json.JSONDecodeError, TypeError):
                    pass
        return d

    oura_dict = _decode_json(dict(oura), ("workouts_json", "tags_json")) if oura else None
    garmin_dict = _decode_json(dict(garmin), ("workouts_json",)) if garmin else None

    return {
        "date": date,
        "daily": dict(daily) if daily else None,
        "weigh_ins": [dict(w) for w in weigh_ins],
        "morning_weight_kg": morning['weight_kg'] if morning else None,
        "oura": oura_dict,
        "garmin": garmin_dict,
        "meals": [dict(m) for m in meals],
        "workouts": [dict(w) for w in workouts],
    }


@router.get("/history")
def history(days: int = Query(default=7, ge=1, le=365)):
    """Time-series for charting. Fills gaps so the client can plot N points regardless of missing rows."""
    from datetime import date as _date, timedelta

    with connect() as c:
        mornings = morning_readings(c)
        rows = c.execute(
            "SELECT * FROM daily WHERE date >= ? AND date <= ? ORDER BY date",
            ((local_today() - timedelta(days=days - 1)).isoformat(), local_today().isoformat()),
        ).fetchall()
        wo_rows = c.execute(
            "SELECT date, COALESCE(SUM(kcal_burn), 0) AS s FROM workouts GROUP BY date"
        ).fetchall()
    workouts_by_date = {r["date"]: int(r["s"]) for r in wo_rows}

    def kcal_out_for(r):
        if r["kcal_out_est"] is not None:
            return r["kcal_out_est"]
        wo = workouts_by_date.get(r["date"], 0)
        return settings.bmr_kcal + wo if wo else None

    by_date = {r["date"]: r for r in rows}

    end = local_today()
    series = []
    for i in range(days - 1, -1, -1):
        d = (end - timedelta(days=i)).isoformat()
        r = by_date.get(d)
        morning = mornings.get(d)
        average, count = rolling_average(mornings, _date.fromisoformat(d))
        weight_fields = {
            'weight_kg': morning['weight_kg'] if morning else None,
            'morning_average_7d_kg': average,
            'morning_average_7d_count': count,
        }
        if r is None:
            series.append({
                "date": d, **weight_fields, "kcal_in": None,
                "kcal_out": None, "net": None,
            })
            continue
        out = kcal_out_for(r)
        net = None if (r["kcal_in_est"] is None or out is None) else r["kcal_in_est"] - out
        series.append({
            "date": d,
            **weight_fields,
            "kcal_in": r["kcal_in_est"],
            "kcal_out": out,
            "net": net,
        })
    return series


@router.get("")
def list_daily(limit: int = Query(default=90, ge=1, le=365)):
    with connect() as c:
        rows = c.execute(
            "SELECT * FROM daily ORDER BY date DESC LIMIT ?", (limit,)
        ).fetchall()
    return [dict(r) for r in rows]


@router.get("/summary")
def summary():
    """Dashboard headline numbers: today, week, cumulative deficit + weight change."""
    with connect() as c:
        weights = weight_summary(c)
        mornings = morning_readings(c)
        rows = c.execute(
            "SELECT * FROM daily WHERE date >= ? AND date <= ? ORDER BY date ASC",
            (settings.program_start, local_today().isoformat()),
        ).fetchall()
        # Sum manual workout kcal per date; used as fallback when Oura is absent.
        wo_rows = c.execute(
            "SELECT date, COALESCE(SUM(kcal_burn), 0) AS s FROM workouts "
            "WHERE date >= ? GROUP BY date",
            (settings.program_start,),
        ).fetchall()
    workouts_by_date = {r["date"]: int(r["s"]) for r in wo_rows}

    def kcal_out(r) -> int | None:
        stored = r["kcal_out_est"]
        if stored is not None:
            return stored
        wo = workouts_by_date.get(r["date"], 0)
        return settings.bmr_kcal + wo if wo else None

    if not rows:
        return {
            "program_start": settings.program_start,
            **weights,
            "days": 0,
            "today_kcal_in": None,
            "today_kcal_out": None,
            "today_deficit_kcal": None,
            "week_deficit_kcal": 0,
            "cumulative_deficit_kcal": 0,
            "predicted_kg_lost": 0.0,
            "actual_kg_change": None,
        }

    def deficit(r) -> int | None:
        # Negative = deficit (kcal in < out). None if we don't yet have both sides.
        out = kcal_out(r)
        if r["kcal_in_est"] is None or out is None:
            return None
        return r["kcal_in_est"] - out

    today_date = local_today()
    today = next((r for r in rows if r['date'] == today_date.isoformat()),
                 {'weight_kg': None, 'kcal_in_est': None, 'kcal_out_est': None, 'date': today_date.isoformat()})
    from datetime import timedelta
    week_start = (today_date - timedelta(days=6)).isoformat()
    week_slice = [r for r in rows if r['date'] >= week_start]
    cum = sum((deficit(r) or 0) for r in rows)
    week = sum((deficit(r) or 0) for r in week_slice)
    today_def = deficit(today)
    today_out = kcal_out(today)

    morning_values = [mornings[d]['weight_kg'] for d in sorted(mornings)
                      if settings.program_start <= d <= today_date.isoformat()]
    actual = morning_values[-1] - morning_values[0] if len(morning_values) >= 2 else None

    return {
        "program_start": settings.program_start,
        "days": len(rows),
        **weights,
        "today_kcal_in": today["kcal_in_est"],
        "today_kcal_out": today_out,
        "today_deficit_kcal": today_def,
        "week_deficit_kcal": week,
        "cumulative_deficit_kcal": cum,
        "predicted_kg_lost": round(cum / 7700.0, 2),
        "actual_kg_change": round(actual, 2) if actual is not None else None,
    }
