"""Session memory stored in SQLite as JSON."""

from __future__ import annotations

import json
import sqlite3
from typing import Any


SESSION_SUMMARY_KEYS = (
    "last_tool",
    "last_order_id",
    "last_return_id",
    "last_po_id",
    "last_customer_name",
    "last_item_context",
    "last_inventory_query",
    "last_analytics_query",
    "pending_tool_call",
    "pending_clarification",
)


class SessionMemory:
    """Small key/value store for context that should survive a CLI session."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn

    def get(self, key: str, default: Any = None) -> Any:
        row = self.conn.execute(
            "SELECT value_json FROM session_context WHERE key = ?", (key,)
        ).fetchone()
        if row is None:
            return default
        return json.loads(row["value_json"])

    def set(self, key: str, value: Any) -> None:
        self.conn.execute(
            """
            INSERT INTO session_context (key, value_json)
            VALUES (?, ?)
            ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json
            """,
            (key, json.dumps(value, sort_keys=True, default=str)),
        )
        self.conn.commit()

    def append_turn(self, role: str, text: str) -> None:
        turns = self.get("turns", [])
        turns.append({"role": role, "text": text})
        self.set("turns", turns)

    def clear(self) -> None:
        self.conn.execute("DELETE FROM session_context")
        self.conn.commit()


def get_context(conn: sqlite3.Connection, key: str, default: Any = None) -> Any:
    row = conn.execute(
        "SELECT value_json FROM session_context WHERE key = ?", (key,)
    ).fetchone()
    if row is None:
        return default
    return json.loads(row["value_json"])


def set_context(conn: sqlite3.Connection, key: str, value: Any) -> None:
    conn.execute(
        """
        INSERT INTO session_context (key, value_json)
        VALUES (?, ?)
        ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json
        """,
        (key, json.dumps(value, sort_keys=True, default=str)),
    )
    conn.commit()


def delete_context(conn: sqlite3.Connection, key: str) -> None:
    conn.execute("DELETE FROM session_context WHERE key = ?", (key,))
    conn.commit()


def get_session_summary(conn: sqlite3.Connection) -> dict[str, Any]:
    return {key: get_context(conn, key) for key in SESSION_SUMMARY_KEYS}
