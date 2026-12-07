"""Timestamped weight storage and morning-only projections.

Date-only entries are retained, but never silently classified as morning.
All timestamped values are normalized to UTC; day/hour selection uses Stockholm.
Morning = first reading in [MORNING_START_HOUR, 12:00) local time, so a
reading just after midnight is not taken as that day's morning weight.
"""
import json
from datetime import datetime, timedelta, timezone
from uuid import uuid4
from zoneinfo import ZoneInfo

from .config import settings

TZ = ZoneInfo('Europe/Stockholm')
MORNING_END_HOUR = 12


def local_today():
    return datetime.now(TZ).date()


def is_morning(measured_at):
    if not measured_at:
        return False
    hour = datetime.fromisoformat(measured_at).astimezone(TZ).hour
    return settings.morning_start_hour <= hour < MORNING_END_HOUR


def morning_readings(c):
    result = {}
    for row in c.execute('SELECT * FROM weigh_ins WHERE measured_at IS NOT NULL ORDER BY measured_at, id'):
        if not is_morning(row['measured_at']):
            continue
        day = datetime.fromisoformat(row['measured_at']).astimezone(TZ).date().isoformat()
        if day not in result:
            result[day] = dict(row)
    return result


def rolling_average(readings, day):
    start = (day - timedelta(days=6)).isoformat()
    values = [r['weight_kg'] for d, r in readings.items() if start <= d <= day.isoformat()]
    # Do not carry an old trend across an unobserved day or travel gap.
    value = round(sum(values) / len(values), 2) if len(values) >= 3 and day.isoformat() in readings else None
    return value, len(values)


def project_daily(c, day):
    """daily.weight_kg remains a compatibility projection: first morning if
    known, otherwise latest recorded value. Dashboard uses morning-only data."""
    entries = c.execute('SELECT * FROM weigh_ins WHERE date = ? ORDER BY measured_at, created_at, id', (day,)).fetchall()
    if not entries:
        return None
    mornings = [r for r in entries if is_morning(r['measured_at'])]
    selected = mornings[0] if mornings else max(entries, key=lambda r: (r['measured_at'] or '', r['created_at']))
    c.execute('''INSERT INTO daily(date, weight_kg) VALUES (?, ?)
        ON CONFLICT(date) DO UPDATE SET weight_kg=excluded.weight_kg''', (day, selected['weight_kg']))
    return selected


def record_weight(c, *, day, weight_kg, source, measured_at=None, event_key=None, raw=None):
    if measured_at is not None:
        if measured_at.tzinfo is None or measured_at.utcoffset() is None:
            raise ValueError('Measurement timestamp must include a timezone')
        local = measured_at.astimezone(TZ)
        if local.date().isoformat() != day:
            raise ValueError('Measurement timestamp and date disagree in Europe/Stockholm')
        timestamp = measured_at.astimezone(timezone.utc).isoformat(timespec='milliseconds')
    else:
        timestamp = None
    key = event_key or str(uuid4())
    ident = str(uuid4())
    c.execute('SAVEPOINT record_weight')
    try:
        cursor = c.execute('''INSERT INTO weigh_ins
            (id, source, event_key, date, measured_at, weight_kg, raw_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(source, event_key) DO UPDATE SET raw_json = COALESCE(excluded.raw_json, weigh_ins.raw_json)
        ''', (ident, source, key, day, timestamp, weight_kg,
              json.dumps(raw) if raw is not None else None, datetime.now(timezone.utc).isoformat()))
        project_daily(c, day)
        c.execute('RELEASE record_weight')
        return cursor.rowcount
    except Exception:
        c.execute('ROLLBACK TO record_weight')
        c.execute('RELEASE record_weight')
        raise


def weight_summary(c):
    today = local_today()
    readings = {d:r for d,r in morning_readings(c).items() if d <= today.isoformat()}
    latest_day = max(readings, default=None)
    trend, count = rolling_average(readings, today)
    last = c.execute('''SELECT * FROM weigh_ins WHERE source != 'legacy'
        ORDER BY COALESCE(measured_at, created_at) DESC LIMIT 1''').fetchone()
    latest = readings[latest_day] if latest_day else None
    # Health of whichever scale source is active (tuya poller or LAN scale-sniffer heartbeat).
    health = c.execute("SELECT * FROM sync_status ORDER BY attempted_at DESC LIMIT 1").fetchone()
    health = dict(health) if health else None
    sync_stale = not health or not health['succeeded_at'] or (
        datetime.now(timezone.utc) - datetime.fromisoformat(health['succeeded_at'])
    ).total_seconds() > 20 * 60
    return {
        'scale_sync': health,
        'scale_sync_stale': sync_stale,
        'today_weight_kg': readings.get(today.isoformat(), {}).get('weight_kg'),
        'latest_weight_kg': latest['weight_kg'] if latest else None,
        'latest_weight_date': latest_day,
        'morning_average_7d_kg': trend,
        'morning_average_7d_count': count,
        'weight_stale': latest_day is None or (today - datetime.fromisoformat(latest_day).date()).days >= 2,
        'last_weigh_in': dict(last) if last else None,
    }
