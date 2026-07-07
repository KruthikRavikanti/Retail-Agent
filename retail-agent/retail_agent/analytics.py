"""Analytics reports for margins and stock-out risk."""

from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
import sqlite3
from typing import Any


CENT = Decimal("0.01")
NORTHWIND_COSTS = {
    "P-TEE": Decimal("10.00"),
    "P-HOOD": Decimal("28.00"),
    "P-TOTE": Decimal("7.00"),
    "P-MUG": Decimal("5.00"),
    "P-SOCK": Decimal("3.00"),
}


def top_products_by_margin(
    conn: sqlite3.Connection, start_date: str, end_date: str, limit: int = 5
) -> list[dict[str, Any]]:
    """Return products sorted by gross margin over a date range."""
    products = _product_map(conn)
    metrics = {
        product_id: {
            "product_id": product_id,
            "product_name": product["product_name"],
            "units_kept_sold": 0,
            "revenue": money("0"),
            "cost": money("0"),
            "margin": money("0"),
        }
        for product_id, product in products.items()
    }

    sold_rows = conn.execute(
        """
        SELECT o.order_id, o.order_discount_pct, ol.sku, ol.quantity,
               ol.unit_price, s.product_id
        FROM orders o
        JOIN order_lines ol ON ol.order_id = o.order_id
        JOIN skus s ON s.sku = ol.sku
        WHERE o.order_date >= ?
          AND o.order_date <= ?
        ORDER BY o.order_id, ol.line_no
        """,
        (start_date, end_date),
    ).fetchall()

    paid_unit_by_order_sku: dict[tuple[str, str], Decimal] = {}
    for row in sold_rows:
        product_id = row["product_id"]
        paid_unit = _paid_unit_price(row["unit_price"], row["order_discount_pct"])
        paid_unit_by_order_sku[(row["order_id"], row["sku"])] = paid_unit
        quantity = int(row["quantity"])
        metrics[product_id]["units_kept_sold"] += quantity
        metrics[product_id]["revenue"] = money(
            metrics[product_id]["revenue"] + paid_unit * quantity
        )
        metrics[product_id]["cost"] = money(
            metrics[product_id]["cost"] + _unit_cost(product_id) * quantity
        )

    good_returns = conn.execute(
        """
        SELECT r.order_id, r.sku, r.quantity, s.product_id
        FROM returns r
        JOIN orders o ON o.order_id = r.order_id
        JOIN skus s ON s.sku = r.sku
        WHERE r.condition = 'good'
          AND o.order_date >= ?
          AND o.order_date <= ?
        ORDER BY r.return_date, r.return_id
        """,
        (start_date, end_date),
    ).fetchall()

    for row in good_returns:
        key = (row["order_id"], row["sku"])
        paid_unit = paid_unit_by_order_sku.get(key)
        if paid_unit is None:
            continue
        product_id = row["product_id"]
        quantity = int(row["quantity"])
        metrics[product_id]["units_kept_sold"] -= quantity
        metrics[product_id]["revenue"] = money(
            metrics[product_id]["revenue"] - paid_unit * quantity
        )
        metrics[product_id]["cost"] = money(
            metrics[product_id]["cost"] - _unit_cost(product_id) * quantity
        )

    for row in metrics.values():
        row["margin"] = money(row["revenue"] - row["cost"])

    results = list(metrics.values())
    results.sort(
        key=lambda row: (row["margin"], row["revenue"], row["product_name"]),
        reverse=True,
    )
    return results[:limit]


def stockout_report(
    conn: sqlite3.Connection,
    as_of_date: str = "2026-06-19",
    threshold_days: int | Decimal = 14,
) -> list[dict[str, Any]]:
    """Return products at risk of stocking out."""
    del as_of_date  # Assignment fixes the velocity window to May 2026.
    threshold = Decimal(str(threshold_days))

    inventory_rows = conn.execute(
        """
        SELECT p.product_id, p.product_name, i.sku, i.on_hand_qty,
               i.reorder_point
        FROM products p
        JOIN skus s ON s.product_id = p.product_id
        JOIN inventory i ON i.sku = s.sku
        ORDER BY p.product_name, i.sku
        """
    ).fetchall()
    by_product: dict[str, dict[str, Any]] = {}
    for row in inventory_rows:
        product = by_product.setdefault(
            row["product_id"],
            {
                "product_id": row["product_id"],
                "product_name": row["product_name"],
                "total_on_hand": 0,
                "monthly_units": 0,
                "days_of_cover": None,
                "below_reorder_point": False,
                "below_reorder_skus": [],
                "reason": [],
            },
        )
        product["total_on_hand"] += int(row["on_hand_qty"])
        if int(row["on_hand_qty"]) <= int(row["reorder_point"]):
            product["below_reorder_point"] = True
            product["below_reorder_skus"].append(row["sku"])

    may_units = conn.execute(
        """
        SELECT s.product_id, COALESCE(SUM(ol.quantity), 0) AS units
        FROM orders o
        JOIN order_lines ol ON ol.order_id = o.order_id
        JOIN skus s ON s.sku = ol.sku
        WHERE o.order_date >= '2026-05-01'
          AND o.order_date <= '2026-05-31'
        GROUP BY s.product_id
        """
    ).fetchall()
    for row in may_units:
        by_product[row["product_id"]]["monthly_units"] = int(row["units"])

    flagged = []
    for product in by_product.values():
        monthly_units = product["monthly_units"]
        if monthly_units > 0:
            daily_velocity = Decimal(monthly_units) / Decimal("30")
            product["days_of_cover"] = (
                Decimal(product["total_on_hand"]) / daily_velocity
            ).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)

        reasons = []
        if product["below_reorder_point"]:
            sku_list = ", ".join(product["below_reorder_skus"])
            reasons.append(f"SKU at or below reorder point: {sku_list}")
        if (
            product["days_of_cover"] is not None
            and product["days_of_cover"] < threshold
        ):
            reasons.append(
                f"fewer than {threshold_days} days of cover "
                f"({product['days_of_cover']})"
            )
        product["reason"] = "; ".join(reasons)
        if reasons:
            flagged.append(product)

    flagged.sort(
        key=lambda row: (
            row["days_of_cover"] is None,
            row["days_of_cover"] if row["days_of_cover"] is not None else Decimal("999999"),
            row["product_name"],
        )
    )
    return flagged


def format_margin_report(result: list[dict[str, Any]]) -> str:
    if not result:
        return "No product margin data found for that period."
    lines = ["Top products by profit margin:"]
    for index, row in enumerate(result, start=1):
        lines.append(
            f"{index}. {row['product_name']}: margin ${row['margin']} "
            f"on ${row['revenue']} revenue, {row['units_kept_sold']} units kept sold"
        )
    return "\n".join(lines)


def format_stockout_report(result: list[dict[str, Any]]) -> str:
    if not result:
        return "No products are about to stock out."
    lines = ["Products about to stock out:"]
    for row in result:
        cover = (
            "n/a"
            if row["days_of_cover"] is None
            else f"{row['days_of_cover']} days"
        )
        lines.append(
            f"- {row['product_name']}: {row['total_on_hand']} on hand, "
            f"{row['monthly_units']} sold in May, cover {cover}; {row['reason']}"
        )
    return "\n".join(lines)


def money(value: Decimal | int | str) -> Decimal:
    return Decimal(str(value)).quantize(CENT, rounding=ROUND_HALF_UP)


def _paid_unit_price(unit_price: str, order_discount_pct: str) -> Decimal:
    return money(
        Decimal(str(unit_price))
        * (Decimal("1") - Decimal(str(order_discount_pct)) / Decimal("100"))
    )


def _unit_cost(product_id: str) -> Decimal:
    return NORTHWIND_COSTS[product_id]


def _product_map(conn: sqlite3.Connection) -> dict[str, dict[str, Any]]:
    rows = conn.execute(
        "SELECT product_id, product_name, category FROM products ORDER BY product_id"
    ).fetchall()
    return {
        row["product_id"]: {
            "product_id": row["product_id"],
            "product_name": row["product_name"],
            "category": row["category"],
        }
        for row in rows
    }
