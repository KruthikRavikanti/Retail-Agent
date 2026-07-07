"""Promotion creation service."""

from __future__ import annotations

from decimal import Decimal
import re
import sqlite3
from typing import Any

from .resolver import normalize_text, resolve_product_or_sku


CATEGORIES = {"apparel", "goods"}


def create_promotion(
    conn: sqlite3.Connection,
    scope_query: str,
    percent_off: Decimal | int | str,
    start_date: str,
    end_date: str,
    description: str | None = None,
) -> dict[str, Any]:
    """Create a percent-off promotion for a product or category scope."""
    scope = _resolve_scope(conn, scope_query)
    if not scope["ok"]:
        return scope

    percent = Decimal(str(percent_off))
    if percent <= 0 or percent >= 100:
        return _error("invalid_percent", "Percent off must be greater than 0 and less than 100.")
    if start_date > end_date:
        return _error("invalid_dates", "Promotion start_date must be on or before end_date.")

    promo_id = _next_promo_id(conn)
    percent_display = _decimal_display(percent)
    promo_description = description or f"{percent_display}% off {scope['display']}"

    with conn:
        conn.execute(
            """
            INSERT INTO promotions
                (promo_id, description, type, value, scope_type, scope_ref,
                 start_date, end_date)
            VALUES (?, ?, 'percent_off', ?, ?, ?, ?, ?)
            """,
            (
                promo_id,
                promo_description,
                str(percent),
                scope["scope_type"],
                scope["scope_ref"],
                start_date,
                end_date,
            ),
        )

    return {
        "ok": True,
        "status": "success",
        "promo_id": promo_id,
        "description": promo_description,
        "type": "percent_off",
        "value": percent,
        "scope_type": scope["scope_type"],
        "scope_ref": scope["scope_ref"],
        "start_date": start_date,
        "end_date": end_date,
        "message": (
            f"Created promotion {promo_id}: {percent_display}% off "
            f"{scope['display']} from {start_date} through {end_date}."
        ),
    }


def _resolve_scope(conn: sqlite3.Connection, scope_query: str) -> dict[str, Any]:
    normalized = normalize_text(scope_query)
    if normalized in CATEGORIES:
        return {
            "ok": True,
            "scope_type": "category",
            "scope_ref": normalized,
            "display": normalized,
        }

    if normalized.startswith("all "):
        normalized = normalized[4:]

    product_result = resolve_product_or_sku(conn, normalized, require_sku=False)
    if not product_result["ok"]:
        return _error(
            "promotion_scope_not_found",
            f"No product or category matched {scope_query!r}.",
        )

    product = product_result["product"]
    return {
        "ok": True,
        "scope_type": "product",
        "scope_ref": product["product_id"],
        "display": product["product_name"],
        "product": product,
    }


def _next_promo_id(conn: sqlite3.Connection) -> str:
    rows = conn.execute("SELECT promo_id FROM promotions").fetchall()
    pattern = re.compile(r"^PROMO-(\d+)$")
    max_seen = 0
    for row in rows:
        match = pattern.match(str(row["promo_id"]))
        if match:
            max_seen = max(max_seen, int(match.group(1)))
    return f"PROMO-{max_seen + 1:04d}"


def _decimal_display(value: Decimal) -> str:
    normalized = value.normalize()
    return format(normalized, "f")


def _error(error: str, message: str) -> dict[str, Any]:
    return {"ok": False, "status": "error", "error": error, "message": message}
