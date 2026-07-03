"""
Хранилище клиентов (подписок) на SQLite — ядро мультитенантности.

Каждый клиент = строка с уникальным токеном. По токену отдаётся персональная
подписка `/sub/<token>` со своим сроком действия. Продавец создаёт/продлевает/
отзывает клиентов через админ-панель или API (а значит — и через Telegram-бота).
"""

from __future__ import annotations

import os
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("DATA_DIR", "/data" if Path("/data").exists() else HERE / "data"))
DB_PATH = DATA_DIR / "users.db"


def _conn() -> sqlite3.Connection:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(DB_PATH, timeout=10)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    return c


def init_db() -> None:
    with _conn() as c:
        c.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                id           INTEGER PRIMARY KEY AUTOINCREMENT,
                token        TEXT UNIQUE NOT NULL,
                name         TEXT NOT NULL,
                created_at   TEXT NOT NULL,
                expire_at    TEXT,
                enabled      INTEGER NOT NULL DEFAULT 1,
                include_free INTEGER NOT NULL DEFAULT 1,
                note         TEXT DEFAULT ''
            )
            """
        )


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _parse(s: str | None) -> datetime | None:
    return datetime.fromisoformat(s) if s else None


def _row(r: sqlite3.Row) -> dict:
    d = dict(r)
    d["enabled"] = bool(d["enabled"])
    d["include_free"] = bool(d["include_free"])
    exp = _parse(d["expire_at"])
    now = _now()
    if not d["enabled"]:
        d["status"] = "disabled"
    elif exp is not None and exp <= now:
        d["status"] = "expired"
    else:
        d["status"] = "active"
    d["days_left"] = int((exp - now).total_seconds() // 86400) if exp else None
    d["expire_unix"] = int(exp.timestamp()) if exp else 0
    return d


# ----------------------------- CRUD -----------------------------------------


def create_user(name: str, days: int | None = None, include_free: bool = True, note: str = "") -> dict:
    token = secrets.token_urlsafe(16)
    created = _now()
    expire = (created + timedelta(days=days)).isoformat() if days else None
    with _conn() as c:
        cur = c.execute(
            "INSERT INTO users(token,name,created_at,expire_at,enabled,include_free,note)"
            " VALUES(?,?,?,?,1,?,?)",
            (token, name, created.isoformat(), expire, 1 if include_free else 0, note),
        )
        uid = cur.lastrowid
    return get_by_id(uid)


def get_by_id(uid: int) -> dict | None:
    with _conn() as c:
        r = c.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
    return _row(r) if r else None


def get_by_token(token: str) -> dict | None:
    with _conn() as c:
        r = c.execute("SELECT * FROM users WHERE token=?", (token,)).fetchone()
    return _row(r) if r else None


def list_users() -> list[dict]:
    with _conn() as c:
        rows = c.execute("SELECT * FROM users ORDER BY id DESC").fetchall()
    return [_row(r) for r in rows]


def extend_user(uid: int, days: int) -> dict | None:
    u = get_by_id(uid)
    if not u:
        return None
    base = _parse(u["expire_at"])
    now = _now()
    if base is None or base < now:
        base = now
    new_expire = (base + timedelta(days=days)).isoformat()
    with _conn() as c:
        c.execute("UPDATE users SET expire_at=?, enabled=1 WHERE id=?", (new_expire, uid))
    return get_by_id(uid)


def set_enabled(uid: int, enabled: bool) -> dict | None:
    with _conn() as c:
        c.execute("UPDATE users SET enabled=? WHERE id=?", (1 if enabled else 0, uid))
    return get_by_id(uid)


def delete_user(uid: int) -> None:
    with _conn() as c:
        c.execute("DELETE FROM users WHERE id=?", (uid,))


def is_active(u: dict | None) -> bool:
    if not u or not u["enabled"]:
        return False
    exp = _parse(u["expire_at"])
    return exp is None or exp > _now()


def stats() -> dict:
    users = list_users()
    return {
        "total": len(users),
        "active": sum(1 for u in users if u["status"] == "active"),
        "expired": sum(1 for u in users if u["status"] == "expired"),
        "disabled": sum(1 for u in users if u["status"] == "disabled"),
    }
