"""Nightly SQLite backup: consistent online copy + prune old backups.

Run:  python -m weight_coach.backup   (from the api venv; used by weight-coach-backup.service)
"""
from __future__ import annotations

import sqlite3
import time
from datetime import datetime

from .config import settings

KEEP_DAYS = 30


def main() -> None:
    src_path = settings.db_path
    backup_dir = src_path.parent / "backups"
    backup_dir.mkdir(parents=True, exist_ok=True)
    dest_path = backup_dir / f"weight-{datetime.now():%Y%m%d}.db"

    src = sqlite3.connect(src_path)
    dest = sqlite3.connect(dest_path)
    try:
        src.backup(dest)  # safe while the API/worker are writing (WAL)
    finally:
        dest.close()
        src.close()

    # sanity check the copy
    chk = sqlite3.connect(dest_path)
    try:
        ok = chk.execute("PRAGMA integrity_check").fetchone()[0]
        n = chk.execute("SELECT count(*) FROM daily").fetchone()[0]
    finally:
        chk.close()
    if ok != "ok":
        raise SystemExit(f"backup integrity check failed: {ok}")

    cutoff = time.time() - KEEP_DAYS * 86400
    pruned = 0
    for f in backup_dir.glob("weight-*.db"):
        if f.stat().st_mtime < cutoff:
            f.unlink()
            pruned += 1
    print(f"backup ok: {dest_path} ({dest_path.stat().st_size} bytes, {n} daily rows), pruned {pruned}")


if __name__ == "__main__":
    main()
