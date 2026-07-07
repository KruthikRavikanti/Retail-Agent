"""Purchasing and receiving services."""

from __future__ import annotations

from decimal import Decimal
import json
import sqlite3
from typing import Any

from .ids import next_purchase_order_id, next_receipt_id
from .resolver import normalize_text, resolve_product_or_sku


def reorder_below_reorder_point(
    conn: sqlite3.Connection, order_date: str = "2026-06-19"
) -> dict[str, Any]:
    """Create purchase orders for inventory at or below reorder point."""
    rows = conn.execute(
        """
        SELECT i.sku, i.on_hand_qty, i.reorder_point, i.reorder_qty,
               s.product_id, p.product_name
        FROM inventory i
        JOIN skus s ON s.sku = i.sku
        JOIN products p ON p.product_id = s.product_id
        WHERE i.on_hand_qty <= i.reorder_point
        ORDER BY i.sku
        """
    ).fetchall()
    if not rows:
        return {
            "ok": True,
            "status": "success",
            "purchase_orders": [],
            "message": "No inventory rows are at or below reorder point.",
        }

    grouped: dict[str, dict[str, Any]] = {}
    for row in rows:
        offer = _best_supplier_offer(conn, row["product_id"])
        if offer is None:
            return _error(
                "no_eligible_supplier",
                (
                    f"No supplier can deliver {row['product_name']} within "
                    "10 days."
                ),
            )
        grouped.setdefault(
            offer["supplier_id"],
            {
                "supplier_id": offer["supplier_id"],
                "supplier_name": offer["supplier_name"],
                "lines": [],
            },
        )["lines"].append(
            {
                "sku": row["sku"],
                "product_id": row["product_id"],
                "product_name": row["product_name"],
                "ordered_qty": int(row["reorder_qty"]),
                "unit_cost": offer["unit_cost"],
                "lead_time_days": offer["lead_time_days"],
            }
        )

    purchase_orders = []
    with conn:
        for group in grouped.values():
            po_id = next_purchase_order_id(conn)
            conn.execute(
                """
                INSERT INTO purchase_orders (po_id, supplier_id, order_date, status)
                VALUES (?, ?, ?, 'open')
                """,
                (po_id, group["supplier_id"], order_date),
            )
            for line_no, line in enumerate(group["lines"], start=1):
                conn.execute(
                    """
                    INSERT INTO purchase_order_lines
                        (po_id, line_no, sku, product_id, ordered_qty,
                         received_qty, unit_cost)
                    VALUES (?, ?, ?, ?, ?, 0, ?)
                    """,
                    (
                        po_id,
                        line_no,
                        line["sku"],
                        line["product_id"],
                        line["ordered_qty"],
                        str(line["unit_cost"]),
                    ),
                )
            purchase_orders.append({**group, "po_id": po_id, "status": "open"})

        _set_context_value(conn, "last_po_id", purchase_orders[-1]["po_id"])

    po_ids = ", ".join(po["po_id"] for po in purchase_orders)
    return {
        "ok": True,
        "status": "success",
        "purchase_orders": purchase_orders,
        "message": f"Created purchase order(s): {po_ids}.",
    }


def receive_purchase_order(
    conn: sqlite3.Connection,
    supplier_name: str | None = None,
    item_query: str | None = None,
    ordered_qty: int | None = None,
    received_qty: int | None = None,
    receipt_date: str = "2026-06-19",
    po_id: str | None = None,
) -> dict[str, Any]:
    """Receive inventory against an existing or inferred purchase order."""
    qty_result = _parse_positive_int(received_qty, "received_qty")
    if not qty_result["ok"]:
        return qty_result
    qty_received = qty_result["value"]

    match = _find_po_line(conn, po_id=po_id, supplier_name=supplier_name, item_query=item_query)
    if not match["ok"] and match["error"] == "po_not_found":
        infer_result = _create_inferred_po(
            conn,
            supplier_name=supplier_name,
            item_query=item_query,
            ordered_qty=ordered_qty,
            order_date=receipt_date,
        )
        if not infer_result["ok"]:
            return infer_result
        match = _find_po_line(
            conn,
            po_id=infer_result["po_id"],
            supplier_name=supplier_name,
            item_query=item_query,
        )
    if not match["ok"]:
        return match

    line = match["line"]
    remaining_qty = int(line["ordered_qty"]) - int(line["received_qty"])
    if qty_received > remaining_qty:
        return _error(
            "received_quantity_exceeds_ordered",
            (
                f"Only {remaining_qty} unit(s) remain open on "
                f"{line['po_id']} line {line['line_no']}."
            ),
        )

    receipt_id = next_receipt_id(conn)
    before_qty = _inventory_qty(conn, line["sku"])
    after_qty = before_qty + qty_received
    with conn:
        conn.execute(
            """
            UPDATE purchase_order_lines
            SET received_qty = received_qty + ?
            WHERE po_id = ? AND line_no = ?
            """,
            (qty_received, line["po_id"], line["line_no"]),
        )
        conn.execute(
            """
            UPDATE inventory
            SET on_hand_qty = on_hand_qty + ?
            WHERE sku = ?
            """,
            (qty_received, line["sku"]),
        )
        conn.execute(
            """
            INSERT INTO purchase_receipts
                (receipt_id, po_id, receipt_date, sku, received_qty)
            VALUES (?, ?, ?, ?, ?)
            """,
            (receipt_id, line["po_id"], receipt_date, line["sku"], qty_received),
        )
        status = _po_status(conn, line["po_id"])
        conn.execute(
            "UPDATE purchase_orders SET status = ? WHERE po_id = ?",
            (status, line["po_id"]),
        )
        _set_context_value(conn, "last_po_id", line["po_id"])

    return {
        "ok": True,
        "status": "success",
        "receipt_id": receipt_id,
        "po_id": line["po_id"],
        "po_status": status,
        "sku": line["sku"],
        "product_id": line["product_id"],
        "received_qty": qty_received,
        "ordered_qty": int(line["ordered_qty"]),
        "inventory_change": {
            "sku": line["sku"],
            "before": before_qty,
            "after": after_qty,
            "delta": qty_received,
        },
        "message": (
            f"Received {qty_received} of {line['ordered_qty']} {line['sku']} "
            f"on {line['po_id']}; PO is {status}."
        ),
    }


def _best_supplier_offer(
    conn: sqlite3.Connection, product_id: str
) -> dict[str, Any] | None:
    row = conn.execute(
        """
        SELECT so.supplier_id, sp.supplier_name, so.product_id, so.unit_cost,
               so.lead_time_days
        FROM supplier_offers so
        JOIN suppliers sp ON sp.supplier_id = so.supplier_id
        WHERE so.product_id = ?
          AND so.lead_time_days <= 10
        ORDER BY CAST(so.unit_cost AS REAL), so.lead_time_days, so.supplier_id
        LIMIT 1
        """,
        (product_id,),
    ).fetchone()
    if row is None:
        return None
    return {
        "supplier_id": row["supplier_id"],
        "supplier_name": row["supplier_name"],
        "product_id": row["product_id"],
        "unit_cost": Decimal(str(row["unit_cost"])),
        "lead_time_days": int(row["lead_time_days"]),
    }


def _find_po_line(
    conn: sqlite3.Connection,
    *,
    po_id: str | None,
    supplier_name: str | None,
    item_query: str | None,
) -> dict[str, Any]:
    params: list[Any] = []
    where = ["po.status IN ('open', 'partial')"]
    if po_id:
        where.append("po.po_id = ?")
        params.append(po_id)
    if supplier_name:
        supplier = _resolve_supplier(conn, supplier_name)
        if supplier is None:
            return _error("supplier_not_found", f"No supplier matched {supplier_name!r}.")
        where.append("po.supplier_id = ?")
        params.append(supplier["supplier_id"])

    product_id = None
    sku = None
    if item_query:
        product_result = resolve_product_or_sku(conn, item_query, require_sku=True)
        if product_result["ok"]:
            sku = product_result["sku"]
        else:
            product_result = resolve_product_or_sku(conn, item_query, require_sku=False)
            if not product_result["ok"]:
                return _error("item_not_found", f"No item matched {item_query!r}.")
            product_id = product_result["product"]["product_id"]

    if sku:
        where.append("pol.sku = ?")
        params.append(sku)
    elif product_id:
        where.append("pol.product_id = ?")
        params.append(product_id)

    rows = conn.execute(
        f"""
        SELECT po.po_id, po.supplier_id, po.order_date, po.status,
               pol.line_no, pol.sku, pol.product_id, pol.ordered_qty,
               pol.received_qty, pol.unit_cost
        FROM purchase_orders po
        JOIN purchase_order_lines pol ON pol.po_id = po.po_id
        WHERE {' AND '.join(where)}
          AND pol.received_qty < pol.ordered_qty
        ORDER BY po.po_id, pol.line_no
        """,
        params,
    ).fetchall()

    if not rows:
        return _error("po_not_found", "No matching open purchase order was found.")
    if len(rows) > 1:
        return {
            "ok": False,
            "status": "clarification_needed",
            "error": "po_ambiguous",
            "message": "Multiple open purchase order lines match; specify a PO id.",
            "options": [_po_line(row) for row in rows],
        }
    return {"ok": True, "line": _po_line(rows[0])}


def _create_inferred_po(
    conn: sqlite3.Connection,
    *,
    supplier_name: str | None,
    item_query: str | None,
    ordered_qty: int | None,
    order_date: str,
) -> dict[str, Any]:
    if not supplier_name or not item_query or ordered_qty is None:
        return _error(
            "po_not_found",
            "No matching open purchase order was found.",
        )

    ordered_result = _parse_positive_int(ordered_qty, "ordered_qty")
    if not ordered_result["ok"]:
        return ordered_result
    supplier = _resolve_supplier(conn, supplier_name)
    if supplier is None:
        return _error("supplier_not_found", f"No supplier matched {supplier_name!r}.")
    sku_result = resolve_product_or_sku(conn, item_query, require_sku=True)
    if not sku_result["ok"]:
        return {
            "ok": False,
            "status": "clarification_needed",
            "error": sku_result["error"],
            "message": sku_result["message"],
            "resolution": sku_result,
        }

    offer = conn.execute(
        """
        SELECT unit_cost
        FROM supplier_offers
        WHERE supplier_id = ? AND product_id = ?
        """,
        (supplier["supplier_id"], sku_result["match"]["product_id"]),
    ).fetchone()
    if offer is None:
        return _error(
            "supplier_offer_not_found",
            (
                f"{supplier['supplier_name']} does not supply "
                f"{sku_result['match']['product_name']}."
            ),
        )

    po_id = next_purchase_order_id(conn)
    with conn:
        conn.execute(
            """
            INSERT INTO purchase_orders (po_id, supplier_id, order_date, status)
            VALUES (?, ?, ?, 'open')
            """,
            (po_id, supplier["supplier_id"], order_date),
        )
        conn.execute(
            """
            INSERT INTO purchase_order_lines
                (po_id, line_no, sku, product_id, ordered_qty, received_qty,
                 unit_cost)
            VALUES (?, 1, ?, ?, ?, 0, ?)
            """,
            (
                po_id,
                sku_result["sku"],
                sku_result["match"]["product_id"],
                ordered_result["value"],
                offer["unit_cost"],
            ),
        )
        _set_context_value(conn, "last_po_id", po_id)

    return {"ok": True, "po_id": po_id}


def _resolve_supplier(
    conn: sqlite3.Connection, supplier_name: str
) -> dict[str, Any] | None:
    normalized = normalize_text(supplier_name)
    rows = conn.execute(
        "SELECT supplier_id, supplier_name FROM suppliers ORDER BY supplier_id"
    ).fetchall()
    exact = [
        row
        for row in rows
        if normalize_text(row["supplier_name"]) == normalized
        or normalize_text(row["supplier_id"]) == normalized
    ]
    if exact:
        return {"supplier_id": exact[0]["supplier_id"], "supplier_name": exact[0]["supplier_name"]}
    contains = [
        row
        for row in rows
        if normalized and normalized in normalize_text(row["supplier_name"])
    ]
    if len(contains) == 1:
        return {
            "supplier_id": contains[0]["supplier_id"],
            "supplier_name": contains[0]["supplier_name"],
        }
    return None


def _po_line(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "po_id": row["po_id"],
        "supplier_id": row["supplier_id"],
        "order_date": row["order_date"],
        "status": row["status"],
        "line_no": int(row["line_no"]),
        "sku": row["sku"],
        "product_id": row["product_id"],
        "ordered_qty": int(row["ordered_qty"]),
        "received_qty": int(row["received_qty"]),
        "unit_cost": Decimal(str(row["unit_cost"])),
    }


def _po_status(conn: sqlite3.Connection, po_id: str) -> str:
    rows = conn.execute(
        """
        SELECT ordered_qty, received_qty
        FROM purchase_order_lines
        WHERE po_id = ?
        """,
        (po_id,),
    ).fetchall()
    total_ordered = sum(int(row["ordered_qty"]) for row in rows)
    total_received = sum(int(row["received_qty"]) for row in rows)
    if total_received == 0:
        return "open"
    if total_received < total_ordered:
        return "partial"
    return "received"


def _inventory_qty(conn: sqlite3.Connection, sku: str) -> int:
    row = conn.execute(
        "SELECT on_hand_qty FROM inventory WHERE sku = ?", (sku,)
    ).fetchone()
    return int(row["on_hand_qty"]) if row else 0


def _parse_positive_int(value: Any, field_name: str) -> dict[str, Any]:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return _error("invalid_quantity", f"{field_name} must be a positive integer.")
    if parsed <= 0:
        return _error("invalid_quantity", f"{field_name} must be a positive integer.")
    return {"ok": True, "value": parsed}


def _set_context_value(conn: sqlite3.Connection, key: str, value: Any) -> None:
    conn.execute(
        """
        INSERT INTO session_context (key, value_json)
        VALUES (?, ?)
        ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json
        """,
        (key, json.dumps(value, sort_keys=True)),
    )


def _error(error: str, message: str) -> dict[str, Any]:
    return {"ok": False, "status": "error", "error": error, "message": message}
