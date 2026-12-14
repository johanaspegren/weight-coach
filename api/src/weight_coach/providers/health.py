"""Tiny helper for recording provider sync health.

Each sync wraps its work in `track(source)`; success clears the error, failure
records the exception message. The `sync_status` table is single-row-per-source
so later syncs overwrite the previous attempt — we only ever care about "did
the last try work, and how recently?".
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Iterator

from ..db import connect


def _now_utc() -> str:
    return datetime.now(timezone.utc).isoformat()


@contextmanager
def track(source: str) -> Iterator[None]:
    """Mark attempt → run body → mark success or error on exit."""
    with connect() as c:
        c.execute(
            "INSERT INTO sync_status(source, attempted_at) VALUES (?, ?) "
            "ON CONFLICT(source) DO UPDATE SET attempted_at=excluded.attempted_at",
            (source, _now_utc()),
        )
    try:
        yield
    except Exception as exc:
        with connect() as c:
            c.execute(
                "UPDATE sync_status SET error=? WHERE source=?",
                (str(exc)[:500], source),
            )
        raise
    with connect() as c:
        c.execute(
            "UPDATE sync_status SET succeeded_at=?, error=NULL WHERE source=?",
            (_now_utc(), source),
        )
