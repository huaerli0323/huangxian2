"""SQLite 持久化：会话、消息、工具日志与规划过的航线。"""
from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime
from pathlib import Path

import settings

DATA_DIR = settings.DATA_DIR
ROUTES_DIR = DATA_DIR / "routes"
DB_PATH = Path(os.environ.get("DB_PATH") or (DATA_DIR / "route_agent.db"))


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    ROUTES_DIR.mkdir(parents=True, exist_ok=True)
    with _connect() as conn:
        conn.execute(
            """CREATE TABLE IF NOT EXISTS conversations (
                id TEXT PRIMARY KEY, title TEXT, created_at TEXT, updated_at TEXT
            )"""
        )
        conn.execute(
            """CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                conv_id TEXT, role TEXT, content TEXT,
                logs_json TEXT, created_at TEXT
            )"""
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_messages_conv ON messages(conv_id, id)")
        conn.execute(
            """CREATE TABLE IF NOT EXISTS routes (
                id TEXT PRIMARY KEY,
                name TEXT,
                shape TEXT,
                safety_passed INTEGER,
                route_json TEXT,
                params_json TEXT,
                saved INTEGER DEFAULT 0,
                save_result_json TEXT,
                created_at TEXT
            )"""
        )


# ---------- 会话 ----------
def new_conversation(conv_id: str, title: str = "新对话") -> dict:
    now = _now()
    with _connect() as conn:
        conn.execute("INSERT INTO conversations VALUES (?,?,?,?)", (conv_id, title, now, now))
    return get_conversation(conv_id)


def list_conversations() -> list[dict]:
    with _connect() as conn:
        rows = conn.execute(
            "SELECT id, title, created_at, updated_at FROM conversations ORDER BY updated_at DESC, rowid DESC LIMIT 60"
        ).fetchall()
    return [dict(row) for row in rows]


def get_conversation(conv_id: str) -> dict | None:
    with _connect() as conn:
        conv = conn.execute("SELECT * FROM conversations WHERE id=?", (conv_id,)).fetchone()
        rows = conn.execute("SELECT * FROM messages WHERE conv_id=? ORDER BY id", (conv_id,)).fetchall()
    if not conv:
        return None
    messages = []
    for row in rows:
        try:
            logs = json.loads(row["logs_json"]) if row["logs_json"] else []
        except ValueError:
            logs = []
        messages.append(
            {
                "role": row["role"],
                "content": row["content"],
                "logs": logs,
                "created_at": row["created_at"],
            }
        )
    return {**dict(conv), "messages": messages}


def add_message(conv_id: str, role: str, content: str, logs: list | None = None) -> None:
    now = _now()
    with _connect() as conn:
        conn.execute(
            "INSERT INTO messages (conv_id, role, content, logs_json, created_at) VALUES (?,?,?,?,?)",
            (conv_id, role, content, json.dumps(logs or [], ensure_ascii=False, default=str), now),
        )
        conn.execute("UPDATE conversations SET updated_at=? WHERE id=?", (now, conv_id))
        if role == "user":
            count = conn.execute(
                "SELECT COUNT(*) FROM messages WHERE conv_id=? AND role='user'", (conv_id,)
            ).fetchone()[0]
            if count == 1:
                title = " ".join((content or "").split())[:24] or "新对话"
                conn.execute("UPDATE conversations SET title=? WHERE id=?", (title, conv_id))


def delete_conversation(conv_id: str) -> None:
    with _connect() as conn:
        conn.execute("DELETE FROM messages WHERE conv_id=?", (conv_id,))
        conn.execute("DELETE FROM conversations WHERE id=?", (conv_id,))


# ---------- 航线 ----------
def add_route(route: dict, params: dict | None = None) -> None:
    route_id = route.get("route_id")
    if not route_id:
        return
    with _connect() as conn:
        conn.execute(
            """INSERT OR REPLACE INTO routes
               (id, name, shape, safety_passed, route_json, params_json, saved, save_result_json, created_at)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (
                route_id,
                route.get("route_name") or "Agent 航线",
                route.get("shape") or "circle",
                1 if route.get("safety_passed") else 0,
                json.dumps(route, ensure_ascii=False, default=str),
                json.dumps(params or {}, ensure_ascii=False, default=str),
                0,
                None,
                route.get("created_at") or _now(),
            ),
        )


def _route_from_row(row: sqlite3.Row | None) -> dict | None:
    if row is None:
        return None
    try:
        route = json.loads(row["route_json"] or "{}")
    except ValueError:
        route = {}
    try:
        params = json.loads(row["params_json"] or "{}")
    except ValueError:
        params = {}
    try:
        save_result = json.loads(row["save_result_json"]) if row["save_result_json"] else None
    except ValueError:
        save_result = None
    return {
        "id": row["id"],
        "name": row["name"],
        "shape": row["shape"],
        "safety_passed": bool(row["safety_passed"]),
        "saved": bool(row["saved"]),
        "save_result": save_result,
        "created_at": row["created_at"],
        "route": route,
        "params": params,
    }


def get_route(route_id: str) -> dict | None:
    with _connect() as conn:
        row = conn.execute("SELECT * FROM routes WHERE id=?", (route_id,)).fetchone()
    return _route_from_row(row)


def latest_route() -> dict | None:
    with _connect() as conn:
        row = conn.execute("SELECT * FROM routes ORDER BY rowid DESC LIMIT 1").fetchone()
    return _route_from_row(row)


def list_routes(limit: int = 20) -> list[dict]:
    with _connect() as conn:
        rows = conn.execute("SELECT * FROM routes ORDER BY rowid DESC LIMIT ?", (limit,)).fetchall()
    out = []
    for row in rows:
        item = _route_from_row(row)
        if not item:
            continue
        route = item.pop("route")
        item.pop("params", None)
        stats = route.get("stats") or {}
        item.update(
            {
                "waypoint_count": len(route.get("waypoints") or []),
                "altitude": (route.get("waypoints") or [{}])[0].get("alt"),
                "distance_m": stats.get("distance_m"),
                "issues": route.get("issues") or [],
            }
        )
        out.append(item)
    return out


def mark_route_saved(route_id: str, result: dict) -> None:
    with _connect() as conn:
        conn.execute(
            "UPDATE routes SET saved=?, save_result_json=? WHERE id=?",
            (1 if result.get("ok") else 0, json.dumps(result, ensure_ascii=False, default=str), route_id),
        )
