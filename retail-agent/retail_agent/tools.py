"""Tool/action layer for the retail agent.

Tools are intentionally thin wrappers. They expose names and schemas for the
Ollama planner, then delegate all business rules to deterministic services.
"""

from __future__ import annotations

import sqlite3
from typing import Any, Callable

from .analytics import (
    format_margin_report,
    format_stockout_report,
    stockout_report as stockout_report_service,
    top_products_by_margin as top_products_by_margin_service,
)
from .promotions import create_promotion as create_promotion_service
from .purchasing import (
    receive_purchase_order as receive_purchase_order_service,
    reorder_below_reorder_point as reorder_below_reorder_point_service,
)
from .resolver import search_catalog as search_catalog_service
from .returns import format_return, process_return as process_return_service
from .sales import format_receipt, ring_up_sale as ring_up_sale_service


ToolFunc = Callable[..., dict[str, Any] | list[dict[str, Any]]]
ALLOWED_TOOLS = {
    "search_catalog",
    "ring_up_sale",
    "process_return",
    "create_promotion",
    "reorder_below_reorder_point",
    "receive_purchase_order",
    "top_products_by_margin",
    "stockout_report",
    "get_order",
    "get_inventory",
}


TOOL_SPECS: list[dict[str, Any]] = [
    {
        "name": "search_catalog",
        "description": "Search products and SKUs for clarification.",
        "parameters": {"query": "Catalog search text."},
    },
    {
        "name": "ring_up_sale",
        "description": "Create a sale and decrement inventory.",
        "parameters": {
            "items": "List of item queries with quantity/color/size.",
            "customer_name": "Optional customer name.",
            "walk_in": "True for walk-in sales.",
            "payment_method": "cash or card.",
            "order_date": "YYYY-MM-DD sale date.",
            "order_discount_pct": "Optional order-level discount percent.",
        },
    },
    {
        "name": "process_return",
        "description": "Return/refund an item from an order.",
        "parameters": {
            "order_id": "Original order id, optional if in memory.",
            "item_query": "Returned product/SKU description.",
            "color": "Optional color.",
            "size": "Optional size.",
            "quantity": "Quantity returned.",
            "condition": "good or damaged.",
            "return_date": "YYYY-MM-DD return date.",
        },
    },
    {
        "name": "create_promotion",
        "description": "Create a percent-off product/category promotion.",
        "parameters": {
            "scope_query": "Product/category scope.",
            "percent_off": "Discount percent.",
            "start_date": "Inclusive start date.",
            "end_date": "Inclusive end date.",
            "description": "Optional description.",
        },
    },
    {
        "name": "reorder_below_reorder_point",
        "description": "Create purchase orders for SKUs at/below reorder point.",
        "parameters": {"order_date": "YYYY-MM-DD PO date."},
    },
    {
        "name": "receive_purchase_order",
        "description": "Receive units against an open or inferred purchase order.",
        "parameters": {
            "supplier_name": "Supplier name.",
            "item_query": "Item received.",
            "ordered_qty": "Original ordered quantity if inferring PO.",
            "received_qty": "Received quantity.",
            "receipt_date": "YYYY-MM-DD receipt date.",
            "po_id": "Optional PO id.",
        },
    },
    {
        "name": "top_products_by_margin",
        "description": "Report product margin for a date range.",
        "parameters": {"start_date": "YYYY-MM-DD", "end_date": "YYYY-MM-DD", "limit": "Row limit."},
    },
    {
        "name": "stockout_report",
        "description": "Report products about to stock out.",
        "parameters": {"as_of_date": "YYYY-MM-DD", "threshold_days": "Days of cover threshold."},
    },
    {
        "name": "get_order",
        "description": "Fetch an order with lines.",
        "parameters": {"order_id": "Order id."},
    },
    {
        "name": "get_inventory",
        "description": "Fetch inventory, optionally filtered by item query.",
        "parameters": {"query": "Optional product/SKU query."},
    },
]


def call_tool(conn: sqlite3.Connection, name: str, params: dict[str, Any]) -> Any:
    tools: dict[str, ToolFunc] = {
        "search_catalog": lambda **kwargs: search_catalog(conn, **kwargs),
        "ring_up_sale": lambda **kwargs: ring_up_sale(conn, **kwargs),
        "process_return": lambda **kwargs: process_return(conn, **kwargs),
        "create_promotion": lambda **kwargs: create_promotion(conn, **kwargs),
        "reorder_below_reorder_point": lambda **kwargs: reorder_below_reorder_point(conn, **kwargs),
        "receive_purchase_order": lambda **kwargs: receive_purchase_order(conn, **kwargs),
        "top_products_by_margin": lambda **kwargs: top_products_by_margin(conn, **kwargs),
        "stockout_report": lambda **kwargs: stockout_report(conn, **kwargs),
        "get_order": lambda **kwargs: get_order(conn, **kwargs),
        "get_inventory": lambda **kwargs: get_inventory(conn, **kwargs),
    }
    if name not in tools:
        raise ValueError(f"Unknown tool: {name}")
    return tools[name](**params)


def execute_tool(conn: sqlite3.Connection, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    if tool_name not in ALLOWED_TOOLS:
        return {
            "ok": False,
            "type": "error",
            "message": f"Unknown tool: {tool_name}",
            "data": {},
        }
    try:
        result = call_tool(conn, tool_name, arguments)
    except Exception as exc:
        return {
            "ok": False,
            "type": "error",
            "message": f"Could not execute {tool_name}: {exc}",
            "data": {},
        }
    return _wrap_tool_result(tool_name, result)


def format_tool_result(name: str, result: Any) -> str:
    if isinstance(result, dict) and "data" in result and "type" in result:
        if result["type"] == "error":
            return f"Error: {result['message']}"
        if result["type"] == "clarification":
            return f"Clarification Needed: {result['message']}"
        return result["message"]
    if name == "ring_up_sale":
        return format_receipt(result)
    if name == "process_return":
        return format_return(result)
    if name == "top_products_by_margin":
        return format_margin_report(result)
    if name == "stockout_report":
        return format_stockout_report(result)
    if name == "reorder_below_reorder_point":
        return _format_reorder_result(result)
    if name == "receive_purchase_order":
        return _format_receive_result(result)
    if name == "create_promotion":
        return _format_promotion_result(result)
    if isinstance(result, dict) and "message" in result:
        return result["message"]
    if name == "search_catalog":
        if not result:
            return "No catalog matches found."
        lines = ["Catalog matches:"]
        for row in result:
            variant = ", ".join(v for v in (row.get("color"), row.get("size")) if v)
            suffix = f" ({variant})" if variant else ""
            lines.append(f"- {row['sku']}: {row['product_name']}{suffix}")
        return "\n".join(lines)
    return str(result)


def _wrap_tool_result(tool_name: str, result: Any) -> dict[str, Any]:
    if tool_name == "ring_up_sale":
        result_type = "receipt"
    elif tool_name == "process_return":
        result_type = "return"
    elif tool_name == "create_promotion":
        result_type = "promotion"
    elif tool_name in {"reorder_below_reorder_point", "receive_purchase_order"}:
        result_type = "purchase_order"
    elif tool_name in {"top_products_by_margin", "stockout_report"}:
        result_type = "analytics"
    elif tool_name in {"get_inventory", "search_catalog"}:
        result_type = "inventory"
    else:
        result_type = "order"

    ok = True
    status = None
    if isinstance(result, dict):
        ok = bool(result.get("ok", True))
        status = result.get("status")
        message = format_tool_result(tool_name, result)
    else:
        message = format_tool_result(tool_name, result)
    if status == "clarification_needed":
        result_type = "clarification"
    elif not ok:
        result_type = "error"
    return {"ok": ok, "type": result_type, "message": message, "data": result}


def _format_reorder_result(result: dict[str, Any]) -> str:
    if not result.get("ok"):
        return f"Error: {result.get('message', 'Could not create purchase orders.')}"
    if not result.get("purchase_orders"):
        return result["message"]
    lines = ["Created purchase order summary:"]
    for po in result["purchase_orders"]:
        lines.append(f"- {po['po_id']} to {po['supplier_name']} ({po['status']})")
        for item in po["lines"]:
            lines.append(
                f"  {item['ordered_qty']} x {item['sku']} "
                f"at ${item['unit_cost']} each, lead time {item['lead_time_days']} days"
            )
    return "\n".join(lines)


def _format_receive_result(result: dict[str, Any]) -> str:
    if not result.get("ok"):
        status = result.get("status", "error").replace("_", " ").title()
        return f"{status}: {result.get('message', 'Could not receive purchase order.')}"
    change = result["inventory_change"]
    return "\n".join(
        [
            f"Receipt {result['receipt_id']} for {result['po_id']}",
            f"Received {result['received_qty']} of {result['ordered_qty']} {result['sku']}.",
            f"Inventory: {change['before']} -> {change['after']}",
            f"PO is {result['po_status']}.",
        ]
    )


def _format_promotion_result(result: dict[str, Any]) -> str:
    if not result.get("ok"):
        return f"Error: {result.get('message', 'Could not create promotion.')}"
    return (
        f"Created promotion {result['promo_id']}: {result['value']}% off "
        f"{result['scope_type']} {result['scope_ref']} from "
        f"{result['start_date']} through {result['end_date']}."
    )


def search_catalog(conn: sqlite3.Connection, query: str) -> list[dict[str, Any]]:
    return search_catalog_service(conn, query)


def ring_up_sale(conn: sqlite3.Connection, **params: Any) -> dict[str, Any]:
    return ring_up_sale_service(conn, **params)


def process_return(conn: sqlite3.Connection, **params: Any) -> dict[str, Any]:
    return process_return_service(conn, **params)


def create_promotion(conn: sqlite3.Connection, **params: Any) -> dict[str, Any]:
    return create_promotion_service(conn, **params)


def reorder_below_reorder_point(conn: sqlite3.Connection, **params: Any) -> dict[str, Any]:
    return reorder_below_reorder_point_service(conn, **params)


def receive_purchase_order(conn: sqlite3.Connection, **params: Any) -> dict[str, Any]:
    return receive_purchase_order_service(conn, **params)


def top_products_by_margin(
    conn: sqlite3.Connection, start_date: str, end_date: str, limit: int = 5
) -> list[dict[str, Any]]:
    return top_products_by_margin_service(conn, start_date, end_date, limit)


def stockout_report(
    conn: sqlite3.Connection, as_of_date: str = "2026-06-19", threshold_days: int = 14
) -> list[dict[str, Any]]:
    return stockout_report_service(conn, as_of_date, threshold_days)


def get_order(conn: sqlite3.Connection, order_id: str) -> dict[str, Any]:
    order = conn.execute(
        """
        SELECT order_id, order_date, customer_id, order_discount_pct, payment_method
        FROM orders
        WHERE order_id = ?
        """,
        (order_id,),
    ).fetchone()
    if order is None:
        return {"ok": False, "status": "error", "message": f"No order found for {order_id}."}
    lines = conn.execute(
        """
        SELECT ol.line_no, ol.sku, p.product_name, s.color, s.size,
               ol.quantity, ol.unit_price
        FROM order_lines ol
        JOIN skus s ON s.sku = ol.sku
        JOIN products p ON p.product_id = s.product_id
        WHERE ol.order_id = ?
        ORDER BY ol.line_no
        """,
        (order_id,),
    ).fetchall()
    return {
        "ok": True,
        "order_id": order["order_id"],
        "order_date": order["order_date"],
        "customer_id": order["customer_id"],
        "order_discount_pct": order["order_discount_pct"],
        "payment_method": order["payment_method"],
        "lines": [dict(row) for row in lines],
        "message": f"Order {order_id} has {len(lines)} line item(s).",
    }


def get_inventory(conn: sqlite3.Connection, query: str | None = None) -> dict[str, Any]:
    params: list[Any] = []
    where = ""
    if query:
        where = """
        WHERE lower(i.sku) LIKE lower(?)
           OR lower(p.product_name) LIKE lower(?)
           OR lower(p.category) LIKE lower(?)
        """
        like = f"%{query}%"
        params.extend([like, like, like])
    rows = conn.execute(
        f"""
        SELECT i.sku, p.product_name, s.color, s.size, i.on_hand_qty,
               i.reorder_point, i.reorder_qty
        FROM inventory i
        JOIN skus s ON s.sku = i.sku
        JOIN products p ON p.product_id = s.product_id
        {where}
        ORDER BY p.product_name, s.color, s.size, i.sku
        """,
        params,
    ).fetchall()
    return {
        "ok": True,
        "rows": [dict(row) for row in rows],
        "message": f"Found {len(rows)} inventory row(s).",
    }
