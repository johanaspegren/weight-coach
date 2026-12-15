"""Oura v2 API poller — sleep, readiness, activity (calories) for a date range."""
from __future__ import annotations

import json
import logging
from datetime import date, datetime, timedelta

import httpx

from ..config import settings
from ..db import connect
from . import health

log = logging.getLogger(__name__)

BASE = "https://api.ouraring.com/v2/usercollection"


def _minutes_from_seconds(v) -> int | None:
    """Oura returns high-stress / high-recovery durations in seconds."""
    if v is None:
        return None
    try:
        return int(round(float(v) / 60))
    except (TypeError, ValueError):
        return None


def _client() -> httpx.Client:
    if not settings.oura_token:
        raise RuntimeError("OURA_TOKEN not configured")
    return httpx.Client(
        headers={"Authorization": f"Bearer {settings.oura_token}"},
        timeout=20,
    )


def _fetch(client: httpx.Client, endpoint: str, start: date, end: date) -> list[dict]:
    r = client.get(
        f"{BASE}/{endpoint}",
        params={"start_date": start.isoformat(), "end_date": end.isoformat()},
    )
    r.raise_for_status()
    return r.json().get("data", [])


def _fetch_soft(client: httpx.Client, endpoint: str, start: date, end: date) -> list[dict]:
    """Same as _fetch but returns [] if the endpoint 404s or 403s — some Oura
    accounts don't have data for every collection (e.g. vO2 max needs recent
    workouts, resilience takes weeks to compute)."""
    try:
        return _fetch(client, endpoint, start, end)
    except httpx.HTTPStatusError as e:
        if e.response.status_code in (403, 404, 422):
            log.info("Oura %s unavailable: HTTP %s", endpoint, e.response.status_code)
            return []
        raise


def sync(days: int = 7) -> int:
    """Wrapper that records sync health; inner `_sync` does the actual work."""
    with health.track("oura"):
        if not settings.oura_token:
            raise RuntimeError("OURA_TOKEN not configured")
        return _sync(days)


def _sync(days: int = 7) -> int:
    """Pull the last `days` days from Oura and upsert into oura_raw. Returns rows written."""
    end = date.today()
    start = end - timedelta(days=days)

    with _client() as c:
        readiness_data = _fetch(c, "daily_readiness", start, end)
        sleep_data = _fetch(c, "daily_sleep", start, end)
        activity_data = _fetch(c, "daily_activity", start, end)
        workouts_raw = _fetch(c, "workout", start, end)
        stress_data = _fetch_soft(c, "daily_stress", start, end)
        resilience_data = _fetch_soft(c, "daily_resilience", start, end)
        vo2_data = _fetch_soft(c, "vO2_max", start, end)
        tags_raw = _fetch_soft(c, "enhanced_tag", start, end)

    log.info(
        "Oura fetch counts — readiness=%d sleep=%d activity=%d workout=%d stress=%d resilience=%d vo2=%d tags=%d (range %s..%s)",
        len(readiness_data), len(sleep_data), len(activity_data), len(workouts_raw),
        len(stress_data), len(resilience_data), len(vo2_data), len(tags_raw),
        start, end,
    )
    if activity_data:
        log.info("Oura activity sample keys: %s", sorted((activity_data[0] or {}).keys()))

    readiness = {d["day"]: d for d in readiness_data if d.get("day")}
    sleep = {d["day"]: d for d in sleep_data if d.get("day")}
    activity = {d["day"]: d for d in activity_data if d.get("day")}
    stress = {d["day"]: d for d in stress_data if d.get("day")}
    resilience = {d["day"]: d for d in resilience_data if d.get("day")}
    vo2 = {d["day"]: d for d in vo2_data if d.get("day")}

    # group workouts by day
    workouts_by_day: dict[str, list[dict]] = {}
    for w in workouts_raw:
        day = (w.get("day") or w.get("start_datetime", "")[:10])
        workouts_by_day.setdefault(day, []).append(w)

    # group tags by start_day
    tags_by_day: dict[str, list[dict]] = {}
    for t in tags_raw:
        day = t.get("start_day") or (t.get("start_time") or "")[:10]
        if day:
            tags_by_day.setdefault(day, []).append({
                "type": t.get("tag_type_code"),
                "name": t.get("custom_name"),
                "comment": t.get("comment"),
            })

    now = datetime.utcnow().isoformat()
    all_days = (
        set(readiness) | set(sleep) | set(activity) | set(workouts_by_day)
        | set(stress) | set(resilience) | set(vo2) | set(tags_by_day)
    )
    written = 0

    with connect() as db:
        for day in sorted(all_days):
            r = readiness.get(day, {})
            s = sleep.get(day, {})
            a = activity.get(day, {})
            st = stress.get(day, {})
            res = resilience.get(day, {})
            v = vo2.get(day, {})
            db.execute(
                """
                INSERT INTO oura_raw (
                    date, readiness, sleep_score, hrv_avg,
                    total_burn, active_burn, workouts_json,
                    stress_high_min, recovery_high_min, resilience_level, vo2_max, tags_json,
                    fetched_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(date) DO UPDATE SET
                    readiness = excluded.readiness,
                    sleep_score = excluded.sleep_score,
                    hrv_avg = excluded.hrv_avg,
                    total_burn = excluded.total_burn,
                    active_burn = excluded.active_burn,
                    workouts_json = excluded.workouts_json,
                    stress_high_min = excluded.stress_high_min,
                    recovery_high_min = excluded.recovery_high_min,
                    resilience_level = excluded.resilience_level,
                    vo2_max = excluded.vo2_max,
                    tags_json = excluded.tags_json,
                    fetched_at = excluded.fetched_at
                """,
                (
                    day,
                    r.get("score"),
                    s.get("score"),
                    (r.get("contributors") or {}).get("hrv_balance"),
                    a.get("total_calories"),
                    a.get("active_calories"),
                    json.dumps(workouts_by_day.get(day, [])),
                    _minutes_from_seconds(st.get("stress_high")),
                    _minutes_from_seconds(st.get("recovery_high")),
                    res.get("level"),
                    v.get("vo2_max"),
                    json.dumps(tags_by_day.get(day, [])) if day in tags_by_day else None,
                    now,
                ),
            )
            # roll kcal_out into daily so the deficit calc has both sides
            db.execute(
                """
                INSERT INTO daily (date, kcal_out_est)
                VALUES (?, ?)
                ON CONFLICT(date) DO UPDATE SET
                    kcal_out_est = excluded.kcal_out_est
                """,
                (day, a.get("total_calories")),
            )
            written += 1

        # Ingest individual Oura workouts into the main workouts table.
        # Idempotent on (source='oura', event_key=start_datetime).
        _ingest_oura_workouts(db, workouts_raw)

    log.info("Oura sync: %d days", written)
    return written


# Oura's `activity` string → our normalized `kind` column.
_ACTIVITY_MAP = {
    "elliptical": "x-trainer",
    "cross_training": "x-trainer",
    "cross_country_running": "run",
    "running": "run",
    "walking": "walk",
    "cycling": "other",
    "swimming": "other",
}


def _duration_minutes(start_iso: str | None, end_iso: str | None) -> int | None:
    """Minutes between two ISO-8601 timestamps (incl. tz offset). None on bad input."""
    if not start_iso or not end_iso:
        return None
    try:
        s = datetime.fromisoformat(start_iso)
        e = datetime.fromisoformat(end_iso)
    except (TypeError, ValueError):
        return None
    secs = (e - s).total_seconds()
    if secs <= 0:
        return None
    return int(round(secs / 60))


def _ingest_oura_workouts(db, workouts_raw: list[dict]) -> list[dict]:
    """Insert each Oura workout into `workouts` (idempotent). Queue a Discord DM
    for any newly-inserted session. Returns the list of newly-inserted rows."""
    newly_inserted: list[dict] = []
    for w in workouts_raw:
        start_dt = w.get("start_datetime")
        if not start_dt:
            continue
        day = w.get("day") or start_dt[:10]
        activity = (w.get("activity") or "other").lower()
        kind = _ACTIVITY_MAP.get(activity, "other")
        duration = _duration_minutes(start_dt, w.get("end_datetime"))
        kcal = int(w.get("calories") or 0) or None
        hr = w.get("average_heart_rate")
        avg_hr = int(hr) if hr else None
        start_time_hhmm = start_dt[11:16] if len(start_dt) >= 16 else None
        source_label = (w.get("source") or "auto_detected").lower()  # auto_detected|confirmed|manual
        notes = f"oura · {activity} · {source_label}"

        cur = db.execute(
            """
            INSERT INTO workouts
                (date, source, event_key, kind, duration_min, kcal_burn,
                 avg_hr, start_time, notes, created_at)
            VALUES (?, 'oura', ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(source, event_key) DO UPDATE SET
                duration_min = excluded.duration_min,
                kcal_burn    = excluded.kcal_burn,
                avg_hr       = excluded.avg_hr,
                notes        = excluded.notes
            """,
            (day, start_dt, kind, duration, kcal, avg_hr,
             start_time_hhmm, notes, datetime.utcnow().isoformat()),
        )
        # changes() == 1 for new insert, 2 for conflict-update (SQLite quirk: 1 for both actually).
        # Safer: SELECT to check if created_at matches our timestamp.
        # Only DM for workouts that ended in the last 24 hours — gives
        # overnight DNS outages a chance to recover without us silently
        # dropping yesterday's session. _queue_workout_notification still
        # dedups on event_key, so safe to widen without risking duplicates.
        age_s: float | None = None
        try:
            end_dt = datetime.fromisoformat(w.get("end_datetime") or start_dt)
            age_s = (datetime.now(end_dt.tzinfo) - end_dt).total_seconds()
            fresh = age_s < 24 * 3600
        except (TypeError, ValueError) as parse_err:
            log.warning("Oura workout tz parse failed for %s: %s", start_dt, parse_err)
            fresh = False
        log.info(
            "Oura workout %s %s: age=%.1fh fresh=%s",
            kind, start_dt, (age_s or -1) / 3600, fresh,
        )
        if fresh:
            queued = _queue_workout_notification(
                db, start_dt, kind, duration, kcal, start_time_hhmm,
            )
            log.info("Oura workout %s notification queued=%s", start_dt, queued)
            if queued:
                newly_inserted.append({
                    "kind": kind, "duration": duration, "kcal": kcal,
                    "start": start_time_hhmm, "day": day,
                })
    return newly_inserted


def _queue_workout_notification(
    db,
    event_key: str,
    kind: str,
    duration: int | None,
    kcal: int | None,
    start_time: str | None,
) -> bool:
    """Idempotent: only queues once per Oura workout. Returns True if queued."""
    # Dedup by looking for a previous notification with the same event_key in the body.
    tag = f"[oura:{event_key}]"
    existing = db.execute(
        "SELECT 1 FROM pending_notifications WHERE body LIKE ? LIMIT 1",
        (f"%{tag}%",),
    ).fetchone()
    if existing:
        return False
    body_parts = [f"**{kind}**"]
    if start_time:
        body_parts.append(f"at {start_time}")
    if duration:
        body_parts.append(f"· {duration} min")
    if kcal:
        body_parts.append(f"· {kcal} kcal")
    body = "🏃 " + " ".join(body_parts) + f"\n{tag}"
    db.execute(
        """
        INSERT INTO pending_notifications (kind, title, body, created_at)
        VALUES ('workout', ?, ?, ?)
        """,
        ("Oura workout detected", body, datetime.utcnow().isoformat()),
    )
    return True


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    print(f"Wrote {sync()} rows")
