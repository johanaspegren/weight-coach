#!/usr/bin/env python3
"""Recreate timestamped weight history in weigh_ins.

1. legacy rows whose Tuya snapshot (raw_json) has the shadow weight time become
   real readings (source 'tuya', event_key = shadow time in ms, same key the
   poller uses); the date-only legacy row is removed.
2. Smart Life screenshot recovery (downloaded_data/smartlife-recovery/
   readings-grouped.csv) is imported as source 'smartlife-ocr' (pending review,
   kept separate so it can be filtered or deleted:
   DELETE FROM weigh_ins WHERE source='smartlife-ocr').
3. Plausibility: a reading > MAX_DEV_KG from the median of other readings within
   +-3 days is skipped (stale cloud values re-reported at night, OCR errors).
All imported rows are marked discord_notified_at so the bot does not DM them.
Idempotent. Usage (repo root):
  PYTHONPATH=api/src api/.venv/bin/python scripts/backfill-weigh-ins.py [--apply]
"""
import argparse
import csv
import json
import statistics
from datetime import datetime, timedelta, timezone
from pathlib import Path

from weight_coach.db import connect, migrate
from weight_coach.weights import TZ, project_daily, record_weight

OCR_CSV = Path("downloaded_data/smartlife-recovery/readings-grouped.csv")
MAX_DEV_KG = 3.0


def tuya_weight_time_ms(blob):
    for p in blob.get("properties") or []:
        if (p.get("code") or "").lower() == "weight" and p.get("time"):
            return int(p["time"])
    return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="write (default: dry run)")
    args = ap.parse_args()
    migrate()
    now = datetime.now(timezone.utc).isoformat()

    candidates = []  # dicts: source, key, day, dt(aware), kg, raw, legacy_id
    with connect() as c:
        for r in c.execute("SELECT * FROM weigh_ins WHERE source = 'legacy' AND raw_json IS NOT NULL"):
            try:
                blob = json.loads(r["raw_json"])
            except ValueError:
                continue
            t_ms = tuya_weight_time_ms(blob)
            if not t_ms or blob.get("weight_kg") != r["weight_kg"]:
                continue
            dt = datetime.fromtimestamp(t_ms / 1000, tz=timezone.utc)
            if dt.astimezone(TZ).date().isoformat() != r["date"]:
                continue
            candidates.append(dict(source="tuya", key=str(t_ms), day=r["date"], dt=dt,
                                   kg=r["weight_kg"], raw=blob, legacy_id=r["id"]))
    # readings already known (DB rows of other sources + tuya candidates), keyed by local minute
    known = {(x["day"], x["dt"].astimezone(TZ).strftime("%H:%M"), x["kg"]) for x in candidates}
    with connect() as c:
        for r in c.execute("SELECT date, measured_at, weight_kg FROM weigh_ins "
                           "WHERE measured_at IS NOT NULL AND source != 'smartlife-ocr'"):
            known.add((r["date"], datetime.fromisoformat(r["measured_at"]).astimezone(TZ).strftime("%H:%M"),
                       r["weight_kg"]))
    if OCR_CSV.exists():
        for row in csv.DictReader(OCR_CSV.open()):
            kg = float(row["weight_kg"])
            if not row["date"] or not row["local_time"] or not (20 < kg < 300):
                continue
            if (row["date"], row["local_time"], kg) in known:
                continue  # same reading already known (Tuya snapshot, scale-sniffer)
            dt = datetime.fromisoformat(f"{row['date']}T{row['local_time']}").replace(tzinfo=TZ)
            candidates.append(dict(source="smartlife-ocr", key=f"{row['date']}T{row['local_time']}/{kg}",
                                   day=row["date"], dt=dt, kg=kg, legacy_id=None,
                                   raw={"source_files": row["source_files"],
                                        "occurrences": int(row["occurrences"] or 1),
                                        "note": "OCR from Smart Life screenshots, pending review"}))

    # plausibility against all other known timestamped readings (+ candidates)
    with connect() as c:
        existing = [(datetime.fromisoformat(r["measured_at"]), r["weight_kg"]) for r in
                    c.execute("SELECT measured_at, weight_kg FROM weigh_ins WHERE measured_at IS NOT NULL")]
    pool = existing + [(x["dt"], x["kg"]) for x in candidates]
    keep, skipped = [], []
    for x in candidates:
        near = [kg for dt, kg in pool if abs((dt - x["dt"]).total_seconds()) <= 3 * 86400
                and not (dt == x["dt"] and kg == x["kg"])]
        if len(near) >= 2 and abs(x["kg"] - statistics.median(near)) > MAX_DEV_KG:
            skipped.append((x, statistics.median(near)))
        else:
            keep.append(x)

    with connect() as c:
        before = {r["date"]: r["weight_kg"] for r in c.execute("SELECT date, weight_kg FROM daily")}
        c.execute("BEGIN")  # one transaction: the bot never sees un-notified rows
        try:
            new = 0
            days = set()
            for x in keep:
                exists = c.execute("SELECT 1 FROM weigh_ins WHERE source = ? AND event_key = ?",
                                   (x["source"], x["key"])).fetchone()
                if not exists:
                    record_weight(c, day=x["day"], weight_kg=x["kg"], source=x["source"],
                                  measured_at=x["dt"], event_key=x["key"], raw=x["raw"])
                    new += 1
                c.execute("UPDATE weigh_ins SET discord_notified_at = COALESCE(discord_notified_at, ?) "
                          "WHERE source = ? AND event_key = ?", (now, x["source"], x["key"]))
                if x["legacy_id"]:
                    c.execute("DELETE FROM weigh_ins WHERE id = ?", (x["legacy_id"],))
                days.add(x["day"])
            for d in days:
                project_daily(c, d)
            after = {r["date"]: r["weight_kg"] for r in c.execute("SELECT date, weight_kg FROM daily")}
            by_src = [tuple(r) for r in c.execute("SELECT source, count(*) FROM weigh_ins GROUP BY source")]
            from weight_coach.weights import morning_readings
            mornings = morning_readings(c)
            if args.apply:
                c.execute("COMMIT")
            else:
                c.execute("ROLLBACK")
        except Exception:
            c.execute("ROLLBACK")
            raise

    changed = sorted(d for d in after if before.get(d) != after[d])
    print(f"{'APPLIED' if args.apply else 'DRY RUN'}: {len(keep)} readings kept "
          f"({sum(x['source']=='tuya' for x in keep)} tuya, {sum(x['source']=='smartlife-ocr' for x in keep)} ocr), "
          f"{new} new rows")
    for x, med in skipped:
        print(f"  skipped implausible: {x['source']} {x['dt'].astimezone(TZ):%Y-%m-%d %H:%M} "
              f"{x['kg']} kg (median nearby {med:.1f})")
    print(f"weigh_ins by source after: {by_src}")
    print(f"days with a morning weight: {len(mornings)} "
          f"({min(mornings) if mornings else '-'} .. {max(mornings) if mornings else '-'})")
    print(f"daily.weight_kg changed on {len(changed)} days (new days: {sum(1 for d in changed if d not in before)})")
    for d in [d for d in changed if d in before][:15]:
        print(f"  {d}: {before[d]} -> {after[d]}")


if __name__ == "__main__":
    main()
