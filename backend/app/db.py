from __future__ import annotations

import json
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

from .config import DB_PATH, ensure_dirs


def connect() -> sqlite3.Connection:
    ensure_dirs()
    conn = sqlite3.connect(str(DB_PATH), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


@contextmanager
def db() -> Iterator[sqlite3.Connection]:
    conn = connect()
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db() -> None:
    with db() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL UNIQUE COLLATE NOCASE,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT 'admin',
                created_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS apps (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                url TEXT NOT NULL,
                server_name TEXT DEFAULT 'local',
                description TEXT DEFAULT '',
                icon TEXT DEFAULT '◆',
                category TEXT DEFAULT 'Utilities',
                health_url TEXT DEFAULT '',
                created_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS servers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE,
                hostname TEXT DEFAULT '',
                ip TEXT DEFAULT '',
                os_name TEXT DEFAULT '',
                notes TEXT DEFAULT '',
                agent_url TEXT DEFAULT '',
                created_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS sessions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                description TEXT DEFAULT '',
                command TEXT NOT NULL,
                workdir TEXT DEFAULT '',
                exit_command TEXT NOT NULL DEFAULT '',
                enabled_boot INTEGER NOT NULL DEFAULT 0,
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS audit (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts INTEGER NOT NULL,
                username TEXT,
                action TEXT NOT NULL,
                detail TEXT DEFAULT ''
            );
            """
        )
        cols = {r[1] for r in conn.execute("PRAGMA table_info(servers)").fetchall()}
        if "agent_token" not in cols:
            conn.execute("ALTER TABLE servers ADD COLUMN agent_token TEXT DEFAULT ''")
        if "last_seen" not in cols:
            conn.execute("ALTER TABLE servers ADD COLUMN last_seen INTEGER DEFAULT 0")
        if "last_metrics" not in cols:
            conn.execute("ALTER TABLE servers ADD COLUMN last_metrics TEXT DEFAULT ''")
        sess_cols = {r[1] for r in conn.execute("PRAGMA table_info(sessions)").fetchall()}
        if "exit_command" not in sess_cols:
            conn.execute(
                "ALTER TABLE sessions ADD COLUMN exit_command TEXT NOT NULL DEFAULT ''"
            )


def row_to_dict(row: Optional[sqlite3.Row]) -> Optional[Dict[str, Any]]:
    if row is None:
        return None
    return {k: row[k] for k in row.keys()}


def audit(username: str, action: str, detail: str = "") -> None:
    with db() as conn:
        conn.execute(
            "INSERT INTO audit (ts, username, action, detail) VALUES (?, ?, ?, ?)",
            (int(time.time()), username, action, detail[:2000]),
        )
