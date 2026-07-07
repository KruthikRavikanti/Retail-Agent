"""Returns service for refunding prior sales."""

from __future__ import annotations

from decimal import Decimal
import json
import sqlite3
from typing import Any

from .ids import next_return_id
from .pricing import money
from .resolver import normalize_size, normalize_text, resolve_product_or_sku


VALID_CONDITIONS = {"good", "damaged"}


def process_return(
    conn: sqlite3.Connection,
    order_id: str | None = None,
    item_query: str | None = None,
    color: str | None = None,
    size: str | None = None,
    quantity: int = 1,
    condition: str | None = None,
    return_date: str = "2026-06-19",
) -> dict[str, Any]:
    """Process a return against a prior order."""
    resolved_order_id = order_id or _last_context_value(conn, "last_order_id")
    if not resolved_order_id:
        return _clarification(
            "order_required",
            "Specify an order id, or return after an order has been selected.",
        )

    normalized_condition = _normalize_condition(condition)
    if normalized_condition not in VALID_CONDITIONS:
        return _clarification(
            "condition_required",
            "Return condition is required; use good or damaged.",
        )

    quantity_result = _parse_quantity(quantity)
    if not quantity_result["ok"]:
        return quantity_result
    requested_qty = quantity_result["quantity"]

    order = conn.execute(
        """
        SELECT order_id, order_date, customer_id, order_discount_pct, payment_method
        FROM orders
        WHERE order_id = ?
        """,
        (resolved_order_id,),
    ).fetchone()
    if order is None:
        return _error("order_not_found", f"No order found for {resolved_order_id}.")

    match_result = _match_order_sku(
        conn,
        resolved_order_id,
        item_query=item_query,
        color=color,
        size=size,
    )
    if not match_result["ok"]:
        return match_result

    matched = match_result["match"]
    returnable_qty = _returnable_quantity(conn, resolved_order_id, matched["sku"])
    if requested_qty > returnable_qty:
        return _error(
            "return_quantity_exceeds_available",
            (
                f"Only {returnable_qty} unit(s) of {matched['sku']} are "
                f"returnable from order {resolved_order_id}."
            ),
            sku=matched["sku"],
            requested_qty=requested_qty,
            returnable_qty=returnable_qty,
        )

    paid_unit_price = money(
        Decimal(str(matched["unit_price"]))
        * (
            Decimal("1")
            - Decimal(str(order["order_discount_pct"])) / Decimal("100")
        )
    )
    refund_amount = money(paid_unit_price * requested_qty)
    return_id = next_return_id(conn)
    before_qty = _inventory_qty(conn, matched["sku"])
    after_qty = (
        before_qty + requested_qty
        if normalized_condition == "good"
        else before_qty
    )

    with conn:
        conn.execute(
            """
            INSERT INTO returns
                (return_id, return_date, order_id, sku, quantity, condition,
                 refund_amount)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                return_id,
                return_date,
                resolved_order_id,
                matched["sku"],
                requested_qty,
                normalized_condition,
                str(refund_amount),
            ),
        )
        if normalized_condition == "good":
            conn.execute(
                """
                UPDATE inventory
                SET on_hand_qty = on_hand_qty + ?
                WHERE sku = ?
                """,
                (requested_qty, matched["sku"]),
            )
        _set_context_value(conn, "last_return_id", return_id)
        _set_context_value(conn, "last_order_id", resolved_order_id)

    stock_message = (
        "returned to sellable stock"
        if normalized_condition == "good"
        else "not returned to sellable stock"
    )
    return {
        "ok": True,
        "status": "success",
        "return_id": return_id,
        "return_date": return_date,
        "order_id": resolved_order_id,
        "sku": matched["sku"],
        "product_name": matched["product_name"],
        "color": matched["color"],
        "size": matched["size"],
        "quantity": requested_qty,
        "condition": normalized_condition,
        "register_unit_price": money(matched["unit_price"]),
        "paid_unit_price": paid_unit_price,
        "refund_amount": refund_amount,
        "returnable_before": returnable_qty,
        "inventory_change": {
            "sku": matched["sku"],
            "before": before_qty,
            "after": after_qty,
            "delta": requested_qty if normalized_condition == "good" else 0,
        },
        "message": (
            f"Processed return {return_id} for order {resolved_order_id}: "
            f"refund ${refund_amount}; {matched['sku']} {stock_message}."
        ),
    }


def format_return(result: dict[str, Any]) -> str:
    """Format a return result for CLI output."""
    if not result.get("ok"):
        status = result.get("status", "error").replace("_", " ").title()
        lines = [f"{status}: {result.get('message', 'Return failed.')}"]
        if result.get("options"):
            lines.append("Options:")
            for option in result["options"]:
                variant = _variant_text(option)
                lines.append(
                    f"- {option['sku']}: {option['product_name']}{variant}, "
                    f"returnable {option['returnable_qty']}"
                )
        return "\n".join(lines)

    variant = _variant_text(result)
    return "\n".join(
        [
            f"Return {result['return_id']} - {result['return_date']}",
            f"Order: {result['order_id']}",
            (
                f"Item: {result['quantity']} x {result['product_name']}"
                f"{variant} ({result['sku']})"
            ),
            f"Condition: {result['condition']}",
            f"Refund: ${result['refund_amount']}",
            result["message"],
        ]
    )


def _match_order_sku(
    conn: sqlite3.Connection,
    order_id: str,
    *,
    item_query: str | None,
    color: str | None,
    size: str | None,
) -> dict[str, Any]:
    rows = _order_line_rows(conn, order_id)
    if not rows:
        return _error("order_has_no_lines", f"Order {order_id} has no line items.")

    product_id = None
    if item_query:
        product_result = resolve_product_or_sku(
            conn, item_query, require_sku=False
        )
        if not product_result["ok"]:
            return {
                "ok": False,
                "status": "error",
                "error": product_result["error"],
                "message": product_result["message"],
                "resolution": product_result,
            }
        product_id = product_result["product"]["product_id"]

    inferred_color = color or _infer_color_from_text(item_query, rows)
    inferred_size = size or _infer_size_from_text(item_query)
    target_color = normalize_text(inferred_color)
    target_size = normalize_size(inferred_size)
    if inferred_size and target_size is None:
        return _clarification(
            "invalid_size",
            "Unsupported size; use S/small, M/medium, or L/large.",
        )

    matches = []
    for row in rows:
        candidate = _line_candidate(row)
        if product_id and candidate["product_id"] != product_id:
            continue
        if target_color and normalize_text(candidate["color"]) != target_color:
            continue
        if target_size and candidate["size"] != target_size:
            continue
        matches.append(candidate)

    if not matches:
        return _error(
            "return_item_not_found",
            f"No matching item was found on order {order_id}.",
        )

    grouped = _group_candidates(matches)
    if len(grouped) > 1:
        return {
            "ok": False,
            "status": "clarification_needed",
            "error": "return_item_ambiguous",
            "message": "Multiple order lines could match; specify the item more clearly.",
            "options": [
                {
                    **candidate,
                    "returnable_qty": _returnable_quantity(
                        conn, order_id, candidate["sku"]
                    ),
                }
                for candidate in grouped
            ],
        }

    return {"ok": True, "match": grouped[0]}


def _order_line_rows(conn: sqlite3.Connection, order_id: str) -> list[sqlite3.Row]:
    return conn.execute(
        """
        SELECT ol.order_id, ol.line_no, ol.sku, ol.quantity, ol.unit_price,
               s.product_id, s.color, s.size, p.product_name, p.category
        FROM order_lines ol
        JOIN skus s ON s.sku = ol.sku
        JOIN products p ON p.product_id = s.product_id
        WHERE ol.order_id = ?
        ORDER BY ol.line_no
        """,
        (order_id,),
    ).fetchall()


def _line_candidate(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "line_no": row["line_no"],
        "sku": row["sku"],
        "product_id": row["product_id"],
        "product_name": row["product_name"],
        "category": row["category"],
        "color": row["color"],
        "size": row["size"],
        "sold_qty": int(row["quantity"]),
        "unit_price": row["unit_price"],
    }


def _group_candidates(candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_key: dict[tuple[str, str], dict[str, Any]] = {}
    for candidate in candidates:
        key = (candidate["sku"], str(candidate["unit_price"]))
        if key not in by_key:
            by_key[key] = dict(candidate)
        else:
            by_key[key]["sold_qty"] += candidate["sold_qty"]
    return list(by_key.values())


def _returnable_quantity(
    conn: sqlite3.Connection, order_id: str, sku: str
) -> int:
    sold_qty = conn.execute(
        """
        SELECT COALESCE(SUM(quantity), 0)
        FROM order_lines
        WHERE order_id = ? AND sku = ?
        """,
        (order_id, sku),
    ).fetchone()[0]
    returned_qty = conn.execute(
        """
        SELECT COALESCE(SUM(quantity), 0)
        FROM returns
        WHERE order_id = ? AND sku = ?
        """,
        (order_id, sku),
    ).fetchone()[0]
    return int(sold_qty) - int(returned_qty)


def _inventory_qty(conn: sqlite3.Connection, sku: str) -> int:
    row = conn.execute(
        "SELECT on_hand_qty FROM inventory WHERE sku = ?", (sku,)
    ).fetchone()
    return int(row["on_hand_qty"]) if row else 0


def _last_context_value(conn: sqlite3.Connection, key: str) -> Any:
    row = conn.execute(
        "SELECT value_json FROM session_context WHERE key = ?", (key,)
    ).fetchone()
    if row is None:
        return None
    return json.loads(row["value_json"])


def _set_context_value(conn: sqlite3.Connection, key: str, value: Any) -> None:
    conn.execute(
        """
        INSERT INTO session_context (key, value_json)
        VALUES (?, ?)
        ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json
        """,
        (key, json.dumps(value, sort_keys=True)),
    )


def _infer_size_from_text(text: str | None) -> str | None:
    tokens = normalize_text(text).split()
    for token in tokens:
        size = normalize_size(token)
        if size:
            return size
    return None


def _infer_color_from_text(
    text: str | None, rows: list[sqlite3.Row]
) -> str | None:
    normalized = normalize_text(text)
    if not normalized:
        return None
    colors = {
        row["color"]
        for row in rows
        if row["color"] and normalize_text(row["color"]) in normalized.split()
    }
    return next(iter(colors)) if len(colors) == 1 else None


def _parse_quantity(value: Any) -> dict[str, Any]:
    try:
        quantity = int(value)
    except (TypeError, ValueError):
        return _error("invalid_quantity", "Return quantity must be positive.")
    if quantity <= 0:
        return _error("invalid_quantity", "Return quantity must be positive.")
    return {"ok": True, "quantity": quantity}


def _normalize_condition(condition: str | None) -> str | None:
    normalized = normalize_text(condition)
    if not normalized:
        return None
    tokens = set(normalized.split())
    if "damaged" in tokens:
        return "damaged"
    if "good" in tokens:
        return "good"
    return normalized


def _variant_text(item: dict[str, Any]) -> str:
    parts = [value for value in (item.get("color"), item.get("size")) if value]
    return f" ({', '.join(parts)})" if parts else ""


def _clarification(error: str, message: str) -> dict[str, Any]:
    return {
        "ok": False,
        "status": "clarification_needed",
        "error": error,
        "message": message,
    }


def _error(error: str, message: str, **extra: Any) -> dict[str, Any]:
    return {
        "ok": False,
        "status": "error",
        "error": error,
        "message": message,
        **extra,
    }
