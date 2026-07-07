"""Deterministic pricing engine for SKUs and promotions."""

from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
import sqlite3
from typing import Any


CENT = Decimal("0.01")


def money(value: Decimal | int | str) -> Decimal:
    """Convert a value to cents using Decimal ROUND_HALF_UP."""
    return Decimal(str(value)).quantize(CENT, rounding=ROUND_HALF_UP)


def active_promotions_for_sku(
    conn: sqlite3.Connection, sku: str, sale_date: str
) -> list[dict[str, Any]]:
    """Return active product/category promotions for a SKU on a sale date."""
    sku_row = conn.execute(
        """
        SELECT s.sku, s.product_id, p.category
        FROM skus s
        JOIN products p ON p.product_id = s.product_id
        WHERE s.sku = ?
        """,
        (sku,),
    ).fetchone()
    if sku_row is None:
        raise ValueError(f"Unknown SKU: {sku}")

    rows = conn.execute(
        """
        SELECT promo_id, description, type, value, scope_type, scope_ref,
               start_date, end_date
        FROM promotions
        WHERE start_date <= ?
          AND end_date >= ?
          AND (
              (scope_type = 'product' AND scope_ref = ?)
              OR (scope_type = 'category' AND scope_ref = ?)
          )
        ORDER BY promo_id
        """,
        (sale_date, sale_date, sku_row["product_id"], sku_row["category"]),
    ).fetchall()
    return [_promotion(row) for row in rows]


def price_sku(
    conn: sqlite3.Connection,
    sku: str,
    sale_date: str,
    order_discount_pct: Decimal | int | str = 0,
) -> dict[str, Any]:
    """Price one unit of a SKU for a sale date and order-level discount."""
    row = conn.execute(
        """
        SELECT s.sku, s.product_id, p.product_name, p.category, s.retail_price
        FROM skus s
        JOIN products p ON p.product_id = s.product_id
        WHERE s.sku = ?
        """,
        (sku,),
    ).fetchone()
    if row is None:
        raise ValueError(f"Unknown SKU: {sku}")

    retail_price = money(row["retail_price"])
    best_price = retail_price
    best_promotion = None
    promotion_candidates = []

    for promo in active_promotions_for_sku(conn, sku, sale_date):
        promo_price = _apply_promotion(retail_price, promo)
        promotion_candidates.append({**promo, "promotional_unit_price": promo_price})
        if promo_price < best_price:
            best_price = promo_price
            best_promotion = {**promo, "promotional_unit_price": promo_price}

    register_unit_price = money(best_price)
    discount_pct = Decimal(str(order_discount_pct))
    paid_unit_price = money(
        register_unit_price * (Decimal("1") - (discount_pct / Decimal("100")))
    )

    return {
        "sku": row["sku"],
        "product_id": row["product_id"],
        "product_name": row["product_name"],
        "category": row["category"],
        "sale_date": sale_date,
        "retail_price": retail_price,
        "register_unit_price": register_unit_price,
        "order_discount_pct": discount_pct,
        "paid_unit_price": paid_unit_price,
        "promotion": best_promotion,
        "active_promotions": promotion_candidates,
    }


def line_total(
    conn: sqlite3.Connection,
    sku: str,
    quantity: int,
    sale_date: str,
    order_discount_pct: Decimal | int | str = 0,
) -> dict[str, Any]:
    """Price a line quantity using per-unit half-up discount rounding."""
    unit = price_sku(conn, sku, sale_date, order_discount_pct)
    qty = int(quantity)
    return {
        **unit,
        "quantity": qty,
        "register_line_total": money(unit["register_unit_price"] * qty),
        "paid_line_total": money(unit["paid_unit_price"] * qty),
    }


def _apply_promotion(
    retail_price: Decimal, promotion: dict[str, Any]
) -> Decimal:
    if promotion["type"] != "percent_off":
        raise ValueError(f"Unsupported promotion type: {promotion['type']}")
    percent = Decimal(str(promotion["value"]))
    return money(retail_price * (Decimal("1") - percent / Decimal("100")))


def _promotion(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "promo_id": row["promo_id"],
        "description": row["description"],
        "type": row["type"],
        "value": Decimal(str(row["value"])),
        "scope_type": row["scope_type"],
        "scope_ref": row["scope_ref"],
        "start_date": row["start_date"],
        "end_date": row["end_date"],
    }
