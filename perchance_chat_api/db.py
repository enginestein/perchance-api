from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any, Iterable, Optional, Sequence

import aiosqlite


SCHEMA = """
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS characters (
    id            TEXT PRIMARY KEY,
    name          TEXT NOT NULL,
    description   TEXT NOT NULL DEFAULT '',
    instruction   TEXT NOT NULL DEFAULT '',
    reminder      TEXT NOT NULL DEFAULT '',
    greeting      TEXT NOT NULL DEFAULT '',
    strict_rules  TEXT NOT NULL DEFAULT '[]',
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS lorebook (
    id           TEXT PRIMARY KEY,
    character_id TEXT NOT NULL REFERENCES characters(id) ON DELETE CASCADE,
    keys         TEXT NOT NULL DEFAULT '[]',
    content      TEXT NOT NULL DEFAULT '',
    comment      TEXT NOT NULL DEFAULT '',
    position     TEXT NOT NULL DEFAULT 'before',
    priority     INTEGER NOT NULL DEFAULT 0,
    enabled      INTEGER NOT NULL DEFAULT 1
);

CREATE INDEX IF NOT EXISTS idx_lorebook_character ON lorebook(character_id);

CREATE TABLE IF NOT EXISTS chats (
    id             TEXT PRIMARY KEY,
    title          TEXT NOT NULL DEFAULT '',
    character_ids  TEXT NOT NULL DEFAULT '[]',
    user_name      TEXT NOT NULL DEFAULT 'Anon',
    memory         TEXT NOT NULL DEFAULT '',
    settings       TEXT NOT NULL DEFAULT '{}',
    created_at     TEXT NOT NULL,
    updated_at     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS messages (
    id         TEXT PRIMARY KEY,
    chat_id    TEXT NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    seq        INTEGER NOT NULL,
    role       TEXT NOT NULL,
    speaker    TEXT NOT NULL DEFAULT '',
    content    TEXT NOT NULL DEFAULT '',
    image_id   TEXT,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_messages_chat_seq ON messages(chat_id, seq);

CREATE TABLE IF NOT EXISTS images (
    id               TEXT PRIMARY KEY,
    chat_id          TEXT,
    prompt           TEXT NOT NULL,
    negative_prompt  TEXT NOT NULL DEFAULT '',
    shape            TEXT NOT NULL DEFAULT 'square',
    resolution       TEXT NOT NULL DEFAULT '768x768',
    seed             INTEGER NOT NULL DEFAULT -1,
    file_extension   TEXT NOT NULL DEFAULT 'png',
    width            INTEGER NOT NULL DEFAULT 0,
    height           INTEGER NOT NULL DEFAULT 0,
    data_url         TEXT,
    provider         TEXT NOT NULL DEFAULT '',
    created_at       TEXT NOT NULL
);
"""


class Database:
    """Thin async SQLite wrapper. All values are bound parameters."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.conn: Optional[aiosqlite.Connection] = None

    async def connect(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = await aiosqlite.connect(str(self.path))
        self.conn.row_factory = sqlite3.Row
        await self.conn.executescript(SCHEMA)
        await self.conn.commit()

    async def close(self) -> None:
        if self.conn is not None:
            await self.conn.close()
            self.conn = None

    async def __aenter__(self) -> "Database":
        await self.connect()
        return self

    async def __aexit__(self, *_: Any) -> None:
        await self.close()

    def _require(self) -> aiosqlite.Connection:
        if self.conn is None:
            raise RuntimeError("Database is not connected")
        return self.conn

    async def execute(self, sql: str, params: Sequence[Any] = ()) -> None:
        await self._require().execute(sql, tuple(params))
        await self._require().commit()

    async def executemany(self, sql: str, rows: Iterable[Sequence[Any]]) -> None:
        await self._require().executemany(sql, [tuple(r) for r in rows])
        await self._require().commit()

    async def fetchone(self, sql: str, params: Sequence[Any] = ()) -> Optional[dict]:
        cur = await self._require().execute(sql, tuple(params))
        row = await cur.fetchone()
        await cur.close()
        return dict(row) if row is not None else None

    async def fetchall(self, sql: str, params: Sequence[Any] = ()) -> list[dict]:
        cur = await self._require().execute(sql, tuple(params))
        rows = await cur.fetchall()
        await cur.close()
        return [dict(r) for r in rows]
