"""Upgradarr's own records: checks, measurements of existing files, and an audit log. One SQLite file."""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from typing import Any

_SCHEMA = """
CREATE TABLE IF NOT EXISTS checks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created REAL NOT NULL,
    instance TEXT NOT NULL DEFAULT '',
    stage TEXT NOT NULL DEFAULT '',          -- before-import | after-import | in-queue | library check
    media_key TEXT NOT NULL DEFAULT '',
    media_id INTEGER,
    title TEXT NOT NULL DEFAULT '',
    release_name TEXT NOT NULL DEFAULT '',
    download_id TEXT NOT NULL DEFAULT '',
    queue_id INTEGER,
    download_path TEXT NOT NULL DEFAULT '',
    new_path TEXT NOT NULL DEFAULT '',
    old_path TEXT NOT NULL DEFAULT '',
    verdict TEXT NOT NULL DEFAULT '',
    confidence TEXT NOT NULL DEFAULT '',
    headline TEXT NOT NULL DEFAULT '',
    state TEXT NOT NULL DEFAULT 'done',      -- done | held | blocked | released | rejected
    action TEXT NOT NULL DEFAULT '',
    detail TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS checks_download ON checks (instance, download_id);
CREATE TABLE IF NOT EXISTS library (
    id INTEGER PRIMARY KEY, created REAL NOT NULL, data TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS baselines (
    key TEXT PRIMARY KEY,
    created REAL NOT NULL,
    path TEXT NOT NULL,
    size INTEGER,
    facts TEXT NOT NULL,
    raw TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS grabs (
    key TEXT PRIMARY KEY,
    created REAL NOT NULL,
    data TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS imports (         -- the last import of each movie or episode; never pruned
    key TEXT PRIMARY KEY, data TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created REAL NOT NULL,
    check_id INTEGER,
    action TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT ''
);
"""

_CHECK_COLUMNS = ("instance", "stage", "media_key", "media_id", "title", "release_name", "download_id", "queue_id",
                  "download_path", "new_path", "old_path", "verdict", "confidence", "headline", "state", "action")


class Store:
    def __init__(self, path: str):
        if path != ":memory:":
            os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        with self._lock:
            self._db.executescript(_SCHEMA)
            self._db.commit()

    def close(self) -> None:
        with self._lock:
            self._db.close()

    # ---- library -------------------------------------------------------------------------
    def save_library(self, rows: list[dict[str, Any]], problems: list[str], names: str = "") -> None:
        with self._lock:
            self._db.execute("INSERT OR REPLACE INTO library (id, created, data) VALUES (1, ?, ?)",
                             (time.time(), json.dumps({"rows": rows, "problems": problems, "names": names})))
            self._db.commit()

    def get_library(self) -> dict[str, Any] | None:
        with self._lock:
            row = self._db.execute("SELECT created, data FROM library WHERE id = 1").fetchone()
        return {"created": row["created"], **json.loads(row["data"])} if row else None

    # ---- checks --------------------------------------------------------------------------
    def add_check(self, detail: dict[str, Any] | None = None, **fields: Any) -> int:
        unknown = set(fields) - set(_CHECK_COLUMNS)
        if unknown:
            raise KeyError(f"unknown check fields: {sorted(unknown)}")
        columns = ["created", "detail", *fields]
        values = [time.time(), json.dumps(detail or {}), *fields.values()]
        with self._lock:
            cursor = self._db.execute(
                f"INSERT INTO checks ({', '.join(columns)}) VALUES ({', '.join('?' for _ in columns)})", values)
            self._db.commit()
            return int(cursor.lastrowid)

    def update_check(self, check_id: int, detail: dict[str, Any] | None = None, **fields: Any) -> None:
        unknown = set(fields) - set(_CHECK_COLUMNS)
        if unknown:
            raise KeyError(f"unknown check fields: {sorted(unknown)}")
        if detail is not None:
            fields = {**fields, "detail": json.dumps(detail)}
        if not fields:
            return
        with self._lock:
            self._db.execute(f"UPDATE checks SET {', '.join(f'{k} = ?' for k in fields)} WHERE id = ?",
                             [*fields.values(), check_id])
            self._db.commit()

    @staticmethod
    def _row(row: sqlite3.Row | None) -> dict[str, Any] | None:
        if row is None:
            return None
        data = dict(row)
        try:
            data["detail"] = json.loads(data.get("detail") or "{}")
        except json.JSONDecodeError:
            data["detail"] = {}
        return data

    def get_check(self, check_id: int) -> dict[str, Any] | None:
        with self._lock:
            return self._row(self._db.execute("SELECT * FROM checks WHERE id = ?", (check_id,)).fetchone())

    def find_check(self, instance: str, download_id: str) -> dict[str, Any] | None:
        if not download_id:
            return None
        with self._lock:
            return self._row(self._db.execute(
                "SELECT * FROM checks WHERE instance = ? AND lower(download_id) = lower(?) ORDER BY id DESC LIMIT 1",
                (instance, download_id)).fetchone())

    def last_check(self, instance: str, media_key: str) -> dict[str, Any] | None:
        """The newest check of what the app has for this movie or episode, not of a download that is waiting."""
        with self._lock:
            return self._row(self._db.execute(
                "SELECT * FROM checks WHERE instance = ? AND media_key = ? AND stage IN ('after-import', 'library check') "
                "ORDER BY id DESC LIMIT 1", (instance, media_key)).fetchone())

    def list_checks(self, limit: int = 100, state: str | None = None, verdict: str | None = None) -> list[dict[str, Any]]:
        query, args = "SELECT * FROM checks", []
        where = []
        if state:
            where.append("state = ?")
            args.append(state)
        if verdict:
            where.append("verdict = ?")
            args.append(verdict)
        if where:
            query += " WHERE " + " AND ".join(where)
        query += " ORDER BY id DESC LIMIT ?"
        args.append(int(limit))
        with self._lock:
            return [self._row(r) for r in self._db.execute(query, args).fetchall()]  # type: ignore[misc]

    def counts(self) -> dict[str, int]:
        with self._lock:
            rows = self._db.execute("SELECT verdict, COUNT(*) AS n FROM checks GROUP BY verdict").fetchall()
        return {r["verdict"]: r["n"] for r in rows}

    def prune(self, keep: int) -> None:
        """Forget the oldest records of Upgradarr's own history. Never touches a held check."""
        with self._lock:
            self._db.execute(
                "DELETE FROM checks WHERE state NOT IN ('held', 'blocked') AND id NOT IN (SELECT id FROM checks ORDER BY id DESC LIMIT ?)",
                (int(keep),))
            self._db.execute("DELETE FROM grabs WHERE created < ?", (time.time() - 60 * 86400,))
            self._db.execute("DELETE FROM baselines WHERE created < ?", (time.time() - 60 * 86400,))
            self._db.commit()

    def clear_finished(self) -> int:
        """Forget every check that is not waiting for a decision. Only Upgradarr's own list changes."""
        with self._lock:
            cursor = self._db.execute("DELETE FROM checks WHERE state NOT IN ('held', 'blocked')")
            self._db.execute("DELETE FROM audit WHERE check_id IS NOT NULL AND check_id NOT IN (SELECT id FROM checks)")
            self._db.commit()
            return int(cursor.rowcount or 0)

    # ---- baselines: measurements of files that are about to be replaced --------------------
    def save_baseline(self, key: str, path: str, size: int | None, facts: dict[str, Any], raw: dict[str, Any]) -> None:
        with self._lock:
            self._db.execute("INSERT OR REPLACE INTO baselines (key, created, path, size, facts, raw) VALUES (?,?,?,?,?,?)",
                             (key, time.time(), path, size, json.dumps(facts), json.dumps(raw)))
            self._db.commit()

    def get_baseline(self, key: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._db.execute("SELECT * FROM baselines WHERE key = ?", (key,)).fetchone()
        if row is None:
            return None
        data = dict(row)
        data["facts"] = json.loads(data["facts"])
        data["raw"] = json.loads(data["raw"])
        return data

    def drop_baseline(self, key: str) -> None:
        with self._lock:
            self._db.execute("DELETE FROM baselines WHERE key = ?", (key,))
            self._db.commit()

    # ---- grabs: what the app told us when it grabbed a release -----------------------------
    def save_grab(self, key: str, data: dict[str, Any]) -> None:
        with self._lock:
            self._db.execute("INSERT OR REPLACE INTO grabs (key, created, data) VALUES (?,?,?)",
                             (key, time.time(), json.dumps(data)))
            self._db.commit()

    def get_grab(self, key: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._db.execute("SELECT data FROM grabs WHERE key = ?", (key,)).fetchone()
        return json.loads(row["data"]) if row else None

    def save_import(self, key: str, record: dict[str, Any]) -> None:
        with self._lock:
            self._db.execute("INSERT OR REPLACE INTO imports (key, data) VALUES (?,?)", (key, json.dumps(record)))
            self._db.commit()

    def get_import(self, key: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._db.execute("SELECT data FROM imports WHERE key = ?", (key,)).fetchone()
        return json.loads(row["data"]) if row else None

    # ---- audit ---------------------------------------------------------------------------
    def add_audit(self, check_id: int | None, action: str, detail: str = "") -> None:
        with self._lock:
            self._db.execute("INSERT INTO audit (created, check_id, action, detail) VALUES (?,?,?,?)",
                             (time.time(), check_id, action, detail))
            self._db.commit()

    def list_audit(self, check_id: int | None = None, limit: int = 200) -> list[dict[str, Any]]:
        with self._lock:
            if check_id is None:
                rows = self._db.execute("SELECT * FROM audit ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
            else:
                rows = self._db.execute("SELECT * FROM audit WHERE check_id = ? ORDER BY id", (check_id,)).fetchall()
        return [dict(r) for r in rows]
