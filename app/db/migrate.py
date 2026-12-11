"""Minimal forward-only SQL migrator.

Applies every ``*.sql`` file in ``app/db/migrations`` exactly once, tracking
applied files in the ``schema_migrations`` table. Files run in filename order
(hence the ``001_`` prefix convention).
"""
from __future__ import annotations

from pathlib import Path

import asyncpg

from app.utils.logging import get_logger

log = get_logger(__name__)

MIGRATIONS_DIR = Path(__file__).parent / "migrations"

_BOOTSTRAP = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    filename   TEXT PRIMARY KEY,
    applied_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
"""


async def run_migrations(pool: asyncpg.Pool) -> int:
    applied = 0
    async with pool.acquire() as conn:
        await conn.execute(_BOOTSTRAP)
        done = {
            row["filename"]
            for row in await conn.fetch("SELECT filename FROM schema_migrations")
        }
        for path in sorted(MIGRATIONS_DIR.glob("*.sql")):
            if path.name in done:
                continue
            log.info("applying migration %s", path.name)
            async with conn.transaction():
                await conn.execute(path.read_text(encoding="utf-8"))
                await conn.execute(
                    "INSERT INTO schema_migrations (filename) VALUES ($1)", path.name
                )
            applied += 1
    if applied:
        log.info("applied %d migration(s)", applied)
    return applied
