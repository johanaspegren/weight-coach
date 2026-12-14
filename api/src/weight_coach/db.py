import json
import sqlite3
from datetime import datetime, timezone
from contextlib import contextmanager
from pathlib import Path

from .config import settings


SCHEMA = """
CREATE TABLE IF NOT EXISTS daily (
    date TEXT PRIMARY KEY,
    weight_kg REAL,
    waist_cm REAL,
    kcal_in_est INTEGER,
    kcal_out_est INTEGER,
    deficit_kcal INTEGER,
    notes TEXT,
    scale_json TEXT
);

CREATE TABLE IF NOT EXISTS sync_status (
    source TEXT PRIMARY KEY,
    attempted_at TEXT NOT NULL,
    succeeded_at TEXT,
    error TEXT
);

CREATE TABLE IF NOT EXISTS weigh_ins (
    id TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    event_key TEXT NOT NULL,
    date TEXT NOT NULL,
    measured_at TEXT,               -- UTC ISO timestamp; NULL for date-only legacy/manual entries
    weight_kg REAL NOT NULL CHECK(weight_kg > 20 AND weight_kg < 300),
    raw_json TEXT,
    created_at TEXT NOT NULL,
    UNIQUE(source, event_key)
);
CREATE INDEX IF NOT EXISTS idx_weigh_ins_date ON weigh_ins(date, measured_at);

CREATE TABLE IF NOT EXISTS garmin_raw (
    date TEXT PRIMARY KEY,
    body_battery INTEGER,       -- 0..100 (max of the day)
    sleep_score INTEGER,        -- 0..100
    hrv_ms REAL,                -- last-night HRV, ms
    resting_hr INTEGER,         -- bpm
    stress_avg INTEGER,         -- 0..100
    total_burn INTEGER,         -- kcal
    active_burn INTEGER,        -- kcal
    steps INTEGER,
    workouts_json TEXT,
    fetched_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS oura_raw (
    date TEXT PRIMARY KEY,
    readiness INTEGER,
    sleep_score INTEGER,
    hrv_avg REAL,
    total_burn INTEGER,
    active_burn INTEGER,
    workouts_json TEXT,
    stress_high_min INTEGER,
    recovery_high_min INTEGER,
    resilience_level TEXT,
    vo2_max REAL,
    tags_json TEXT,
    fetched_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS meals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    date TEXT NOT NULL,
    source TEXT NOT NULL,           -- 'checkin' | 'manual' | 'template'
    category TEXT,                  -- 'breakfast' | 'lunch' | 'dinner' | 'snack'
    raw_text TEXT,
    parsed_json TEXT,
    kcal INTEGER,
    protein_g REAL,
    carbs_g REAL,
    fat_g REAL,
    food_groups TEXT,               -- comma-separated tags
    template_id INTEGER,
    created_at TEXT NOT NULL,
    FOREIGN KEY (template_id) REFERENCES meal_templates(id)
);
CREATE INDEX IF NOT EXISTS idx_meals_date ON meals(date);

CREATE TABLE IF NOT EXISTS meal_templates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    signature TEXT NOT NULL UNIQUE,     -- normalized food-item key
    display_name TEXT NOT NULL,
    kcal INTEGER,
    protein_g REAL,
    carbs_g REAL,
    fat_g REAL,
    food_groups TEXT,
    day_type TEXT,                       -- 'weekday' | 'weekend' | 'any'
    occurrences INTEGER NOT NULL DEFAULT 1,
    last_seen TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS checkins (
    date TEXT PRIMARY KEY,
    transcript TEXT NOT NULL,
    summary TEXT,
    tomorrow_plan TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS coach_notes (
    week_ending TEXT PRIMARY KEY,
    summary TEXT NOT NULL,
    adjustments_json TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS workouts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    date TEXT NOT NULL,
    source TEXT NOT NULL,           -- 'manual' | 'oura' | 'garmin' | 'discord' | 'web'
    event_key TEXT,                 -- stable id from the source (e.g. Oura start_datetime) for idempotent ingest
    kind TEXT NOT NULL,             -- 'x-trainer' | 'run' | 'walk' | 'other'
    duration_min INTEGER,
    kcal_burn INTEGER,
    avg_hr INTEGER,
    start_time TEXT,                -- HH:MM in local timezone, optional
    notes TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_workouts_date ON workouts(date);
-- NOTE: the unique (source, event_key) index is created in migrate() AFTER
-- the ALTER TABLE migrations that add event_key, so existing databases without
-- that column don't trip over the CREATE INDEX before they get it.

CREATE TABLE IF NOT EXISTS pending_notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,             -- 'workout' | 'weight' | 'general'
    title TEXT NOT NULL,
    body TEXT NOT NULL,
    created_at TEXT NOT NULL,
    sent_at TEXT,
    error TEXT
);
CREATE INDEX IF NOT EXISTS idx_pending_unsent ON pending_notifications(sent_at) WHERE sent_at IS NULL;

CREATE TABLE IF NOT EXISTS push_subs (
    endpoint TEXT PRIMARY KEY,
    p256dh TEXT NOT NULL,
    auth TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""


def _ensure_parent(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)


@contextmanager
def connect():
    path = settings.db_path
    _ensure_parent(path)
    conn = sqlite3.connect(path, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    try:
        yield conn
    finally:
        conn.close()


# Idempotent ADD COLUMN migrations for existing databases. SQLite raises if the
# column already exists — swallow that specific error only.
_COLUMN_MIGRATIONS: list[tuple[str, str, str]] = [
    ("workouts", "event_key", "TEXT"),
    ("workouts", "start_time", "TEXT"),
    ("oura_raw", "stress_high_min", "INTEGER"),
    ("oura_raw", "recovery_high_min", "INTEGER"),
    ("oura_raw", "resilience_level", "TEXT"),
    ("oura_raw", "vo2_max", "REAL"),
    ("oura_raw", "tags_json", "TEXT"),
    ("daily", "scale_json", "TEXT"),
    ("weigh_ins", "discord_notified_at", "TEXT"),
]


def _add_missing_columns(conn) -> None:
    for table, col, typ in _COLUMN_MIGRATIONS:
        try:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {typ}")
        except sqlite3.OperationalError as e:
            if "duplicate column name" not in str(e).lower():
                raise


def _import_scale_sniffer_weighings(c) -> None:
    """One-off: readings stored by the first scale-sniffer version (table
    `weighings`, local timestamps) move into weigh_ins. Idempotent via
    UNIQUE(source, event_key); event_key = measured_at in UTC, the same key
    POST /weight derives, so later retries from the Zero are still de-duplicated."""
    from .weights import project_daily

    if not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='weighings'").fetchone():
        return
    cols = {r[1] for r in c.execute("PRAGMA table_info(weighings)")}
    days = set()
    for r in c.execute("SELECT * FROM weighings").fetchall():
        m = datetime.fromisoformat(r["measured_at"]).astimezone(timezone.utc)
        cur = c.execute(
            """INSERT OR IGNORE INTO weigh_ins
               (id, source, event_key, date, measured_at, weight_kg, raw_json, created_at, discord_notified_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                f"weighings:{r['id']}", r["source"], m.isoformat(), r["date"],
                m.isoformat(timespec="milliseconds"), r["weight_kg"],
                json.dumps({"impedance": r["impedance"]}) if r["impedance"] is not None else None,
                datetime.fromisoformat(r["created_at"]).astimezone(timezone.utc).isoformat(),
                r["discord_notified_at"] if "discord_notified_at" in cols else None,
            ),
        )
        if cur.rowcount:
            days.add(r["date"])
    for d in sorted(days):
        project_daily(c, d)


def migrate() -> None:
    with connect() as c:
        c.executescript(SCHEMA)
        _add_missing_columns(c)
        # Indexes that depend on columns added by _add_missing_columns.
        # Note the FULL unique index (no WHERE) — a partial index can't be
        # the target of ON CONFLICT without matching its filter clause,
        # and SQLite's NULL != NULL rule means pre-event_key manual rows
        # with (source='manual', event_key=NULL) don't conflict with each other.
        c.execute("DROP INDEX IF EXISTS idx_workouts_src_key")  # drop old partial
        c.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_workouts_src_key "
            "ON workouts(source, event_key)"
        )
        _import_scale_sniffer_weighings(c)  # before legacy: avoids date-only duplicates
        # Preserve old daily values without inventing measurement timestamps.
        c.execute("""
            INSERT OR IGNORE INTO weigh_ins
                (id, source, event_key, date, weight_kg, raw_json, created_at)
            SELECT 'legacy:' || date, 'legacy', date, date, weight_kg, scale_json,
                   strftime('%Y-%m-%dT%H:%M:%f+00:00', 'now')
            FROM daily
            WHERE weight_kg IS NOT NULL
              AND NOT EXISTS (SELECT 1 FROM weigh_ins w WHERE w.date = daily.date)
        """)


if __name__ == "__main__":
    migrate()
    print(f"Migrated {settings.db_path}")
