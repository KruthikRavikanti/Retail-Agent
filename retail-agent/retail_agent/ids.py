"""Deterministic ID generation helpers."""

from __future__ import annotations

import re
import sqlite3


def next_prefixed_id(
    conn: sqlite3.Connection,
    *,
    table: str,
    column: str,
    prefix: str,
    width: int = 4,
) -> str:
    """Return the next ID matching ``PREFIX-0001`` style values."""
    pattern = re.compile(rf"^{re.escape(prefix)}-(\d+)$")
    rows = conn.execute(f"SELECT {column} FROM {table}").fetchall()
    max_seen = 0
    for row in rows:
        match = pattern.match(str(row[0]))
        if match:
            max_seen = max(max_seen, int(match.group(1)))
    return f"{prefix}-{max_seen + 1:0{width}d}"


def next_order_id(conn: sqlite3.Connection) -> str:
    return next_prefixed_id(
        conn, table="orders", column="order_id", prefix="O", width=4
    )


def next_return_id(conn: sqlite3.Connection) -> str:
    return next_prefixed_id(
        conn, table="returns", column="return_id", prefix="R", width=4
    )


def next_purchase_order_id(conn: sqlite3.Connection) -> str:
    return next_prefixed_id(
        conn, table="purchase_orders", column="po_id", prefix="PO", width=4
    )


def next_receipt_id(conn: sqlite3.Connection) -> str:
    return next_prefixed_id(
        conn, table="purchase_receipts", column="receipt_id", prefix="RCPT", width=4
    )


def next_promo_id(conn: sqlite3.Connection) -> str:
    return next_prefixed_id(
        conn, table="promotions", column="promo_id", prefix="PR", width=3
    )
