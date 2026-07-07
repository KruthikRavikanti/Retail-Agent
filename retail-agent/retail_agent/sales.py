"""Sales service for ringing up deterministic retail orders."""

from __future__ import annotations

from decimal import Decimal
import json
import sqlite3
from typing import Any

from .ids import next_order_id
from .pricing import line_total, money
from .resolver import resolve_customer, resolve_product_or_sku


VALID_PAYMENT_METHODS = {"cash", "card"}


def ring_up_sale(
    conn: sqlite3.Connection,
    items: list[dict[str, Any]],
    customer_name: str | None = None,
    walk_in: bool = False,
    payment_method: str | None = None,
    order_date: str = "2026-06-19",
    order_discount_pct: Decimal | int | str = 0,
) -> dict[str, Any]:
    """Create a sale, decrement inventory, and return a receipt object."""
    payment = payment_method.casefold().strip() if payment_method else None

    if not items:
        return _error("empty_sale", "At least one item is required.")

    clarification_issues: list[dict[str, Any]] = []
    fatal_errors: list[dict[str, Any]] = []

    if payment not in VALID_PAYMENT_METHODS:
        clarification_issues.append(
            {
                "field": "payment_method",
                "message": "payment method",
                "question": _payment_question(customer_name, walk_in),
                "options": ["cash", "card"],
            }
        )

    customer_id = None
    customer_display = "Walk-in"
    if not walk_in:
        if not customer_name:
            clarification_issues.append(
                {
                    "field": "customer_name",
                    "message": "customer or walk-in",
                    "question": "Who is the customer, or is this a walk-in sale?",
                    "options": ["walk-in"],
                }
            )
        else:
            customer_result = resolve_customer(conn, customer_name)
            if not customer_result["ok"]:
                fatal_errors.append(
                    {
                        "field": "customer_name",
                        "error": customer_result["error"],
                        "message": customer_result["message"],
                        "customer_resolution": customer_result,
                    }
                )
            else:
                customer_id = customer_result["customer_id"]
                customer_display = customer_result["display"]

    resolved_items = []
    for index, item in enumerate(items):
        quantity_result = _parse_quantity(item.get("quantity"))
        if not quantity_result["ok"]:
            fatal_errors.append({**quantity_result, "item_index": index + 1, "item": item})
            continue

        resolution = resolve_product_or_sku(
            conn,
            str(item.get("query", "")),
            color=item.get("color"),
            size=item.get("size"),
            require_sku=True,
        )
        if not resolution["ok"]:
            if resolution["error"] in {"sku_ambiguous", "invalid_size"}:
                field, option_values = _variant_clarification(index, resolution)
                clarification_issues.append(
                    {
                        "field": field,
                        "message": _variant_message(item, field),
                        "question": _variant_question(resolution),
                        "options": option_values,
                        "resolution": resolution,
                    }
                )
            else:
                fatal_errors.append(
                    {
                        "field": f"items[{index}]",
                        "error": resolution["error"],
                        "message": resolution["message"],
                        "resolution": resolution,
                    }
                )
            continue

        resolved_items.append(
            {
                "input": item,
                "quantity": quantity_result["quantity"],
                "resolution": resolution,
            }
        )

    if fatal_errors:
        first = fatal_errors[0]
        return {
            "ok": False,
            "status": "error",
            "error": first.get("error", "sale_validation_error"),
            "message": first.get("message", "Sale could not be completed."),
            "errors": fatal_errors,
        }

    if clarification_issues:
        return _combined_clarification(
            issues=clarification_issues,
            items=items,
            customer_name=customer_name,
            walk_in=walk_in,
            payment_method=payment if payment in VALID_PAYMENT_METHODS else None,
            order_date=order_date,
            order_discount_pct=order_discount_pct,
        )

    if payment is None:
        # Defensive guard for type-checkers; the clarification path above handles this.
        return _clarification("payment_method_required", "Payment method is required; use cash or card.")

    stock_check = _check_inventory(conn, resolved_items)
    if not stock_check["ok"]:
        return stock_check

    order_id = next_order_id(conn)
    receipt_lines = []
    subtotal = money("0")
    total_paid = money("0")
    inventory_changes = []

    try:
        with conn:
            conn.execute(
                """
                INSERT INTO orders
                    (order_id, order_date, customer_id, order_discount_pct,
                     payment_method)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    order_id,
                    order_date,
                    customer_id,
                    str(Decimal(str(order_discount_pct))),
                    payment,
                ),
            )

            for line_no, resolved in enumerate(resolved_items, start=1):
                sku_info = resolved["resolution"]["match"]
                qty = resolved["quantity"]
                pricing = line_total(
                    conn,
                    sku_info["sku"],
                    qty,
                    order_date,
                    order_discount_pct,
                )
                conn.execute(
                    """
                    INSERT INTO order_lines
                        (order_id, line_no, sku, quantity, unit_price)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        order_id,
                        line_no,
                        sku_info["sku"],
                        qty,
                        str(pricing["register_unit_price"]),
                    ),
                )
                conn.execute(
                    """
                    UPDATE inventory
                    SET on_hand_qty = on_hand_qty - ?
                    WHERE sku = ?
                    """,
                    (qty, sku_info["sku"]),
                )

                before_qty = stock_check["on_hand_by_sku"][sku_info["sku"]]
                after_qty = before_qty - stock_check["requested_by_sku"][
                    sku_info["sku"]
                ]
                inventory_changes.append(
                    {
                        "sku": sku_info["sku"],
                        "before": before_qty,
                        "after": after_qty,
                        "delta": -qty,
                    }
                )
                line = {
                    "line_no": line_no,
                    "sku": sku_info["sku"],
                    "product_name": sku_info["product_name"],
                    "color": sku_info["color"],
                    "size": sku_info["size"],
                    "quantity": qty,
                    "register_unit_price": pricing["register_unit_price"],
                    "paid_unit_price": pricing["paid_unit_price"],
                    "line_total": pricing["paid_line_total"],
                    "promotion": pricing["promotion"],
                }
                receipt_lines.append(line)
                subtotal = money(subtotal + pricing["register_line_total"])
                total_paid = money(total_paid + pricing["paid_line_total"])

            conn.execute(
                """
                INSERT INTO session_context (key, value_json)
                VALUES ('last_order_id', ?)
                ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json
                """,
                (json.dumps(order_id),),
            )
    except Exception:
        raise

    return {
        "ok": True,
        "status": "success",
        "order_id": order_id,
        "date": order_date,
        "customer_id": customer_id,
        "customer": customer_display,
        "payment_method": payment,
        "order_discount_pct": Decimal(str(order_discount_pct)),
        "line_items": receipt_lines,
        "subtotal": subtotal,
        "total_paid": total_paid,
        "inventory_changes": inventory_changes,
        "message": f"Created order {order_id} for {customer_display}: ${total_paid}.",
    }


def format_receipt(result: dict[str, Any]) -> str:
    """Format a sale result for CLI output."""
    if not result.get("ok"):
        status = result.get("status", "error").replace("_", " ").title()
        message = result.get("message", "Sale could not be completed.")
        lines = [f"{status}: {message}"]
        resolution = result.get("resolution")
        if resolution and resolution.get("options"):
            lines.append("Options:")
            for option in resolution["options"]:
                variant = _variant_text(option)
                lines.append(f"- {option['sku']}: {option['product_name']}{variant}")
        return "\n".join(lines)

    lines = [
        f"Order {result['order_id']} - {result['date']}",
        f"Customer: {result['customer']}",
        f"Payment: {result['payment_method']}",
        "Items:",
    ]
    for item in result["line_items"]:
        variant = _variant_text(item)
        lines.append(
            "- "
            f"{item['quantity']} x {item['product_name']}{variant} "
            f"({item['sku']}) @ ${item['register_unit_price']} "
            f"paid ${item['paid_unit_price']} = ${item['line_total']}"
        )
    lines.extend(
        [
            f"Subtotal: ${result['subtotal']}",
            f"Total paid: ${result['total_paid']}",
            result["message"],
        ]
    )
    return "\n".join(lines)


def _parse_quantity(value: Any) -> dict[str, Any]:
    try:
        quantity = int(value)
    except (TypeError, ValueError):
        return _error("invalid_quantity", "Item quantity must be a positive integer.")
    if quantity <= 0:
        return _error("invalid_quantity", "Item quantity must be a positive integer.")
    return {"ok": True, "quantity": quantity}


def _check_inventory(
    conn: sqlite3.Connection, resolved_items: list[dict[str, Any]]
) -> dict[str, Any]:
    requested_by_sku: dict[str, int] = {}
    for item in resolved_items:
        sku = item["resolution"]["sku"]
        requested_by_sku[sku] = requested_by_sku.get(sku, 0) + item["quantity"]

    on_hand_by_sku = {}
    shortages = []
    for sku, requested_qty in requested_by_sku.items():
        row = conn.execute(
            "SELECT on_hand_qty FROM inventory WHERE sku = ?", (sku,)
        ).fetchone()
        on_hand = int(row["on_hand_qty"]) if row else 0
        on_hand_by_sku[sku] = on_hand
        if on_hand < requested_qty:
            shortages.append(
                {
                    "sku": sku,
                    "requested_qty": requested_qty,
                    "on_hand_qty": on_hand,
                }
            )

    if shortages:
        shortage_text = ", ".join(
            f"{s['sku']} requested {s['requested_qty']} but only "
            f"{s['on_hand_qty']} on hand"
            for s in shortages
        )
        return {
            "ok": False,
            "status": "error",
            "error": "insufficient_stock",
            "message": f"Insufficient stock: {shortage_text}.",
            "shortages": shortages,
        }

    return {
        "ok": True,
        "requested_by_sku": requested_by_sku,
        "on_hand_by_sku": on_hand_by_sku,
    }


def _variant_text(item: dict[str, Any]) -> str:
    parts = [value for value in (item.get("color"), item.get("size")) if value]
    return f" ({', '.join(parts)})" if parts else ""


def _combined_clarification(
    *,
    issues: list[dict[str, Any]],
    items: list[dict[str, Any]],
    customer_name: str | None,
    walk_in: bool,
    payment_method: str | None,
    order_date: str,
    order_discount_pct: Decimal | int | str,
) -> dict[str, Any]:
    ordered_issues = _order_clarification_issues(issues)
    missing_fields = [issue["field"] for issue in ordered_issues]
    options = {issue["field"]: issue.get("options", []) for issue in ordered_issues}
    message = _combined_message(ordered_issues)
    error = "sale_clarification_needed"
    resolution = None
    if len(ordered_issues) == 1:
        issue = ordered_issues[0]
        if issue.get("resolution"):
            resolution = issue["resolution"]
            error = resolution.get("error", error)
        elif issue["field"] == "payment_method":
            error = "payment_method_required"
        elif issue["field"] == "customer_name":
            error = "customer_required"
    pending_arguments = {
        "items": [_normalize_pending_item(item) for item in items],
        "customer_name": customer_name,
        "walk_in": walk_in,
        "payment_method": payment_method,
        "order_date": order_date,
        "order_discount_pct": order_discount_pct,
    }
    return {
        "ok": False,
        "type": "clarification",
        "status": "clarification_needed",
        "clarification_needed": True,
        "error": error,
        "message": message,
        "missing_fields": missing_fields,
        "options": options,
        "issues": ordered_issues,
        "resolution": resolution,
        "pending_tool_call": {
            "tool_name": "ring_up_sale",
            "arguments": pending_arguments,
        },
    }


def _order_clarification_issues(issues: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(issues, key=lambda issue: 1 if issue["field"] == "payment_method" else 0)


def _normalize_pending_item(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "query": item.get("query"),
        "color": item.get("color"),
        "size": item.get("size"),
        "quantity": item.get("quantity", 1),
    }


def _combined_message(issues: list[dict[str, Any]]) -> str:
    field_labels = [issue["message"] for issue in issues]
    if len(field_labels) == 1:
        prefix = f"I need the {field_labels[0]}."
    else:
        prefix = f"I need the {_join_phrase(field_labels)}."
    questions = " ".join(issue["question"] for issue in issues if issue.get("question"))
    return f"{prefix} {questions}".strip()


def _join_phrase(values: list[str]) -> str:
    if len(values) == 1:
        return values[0]
    if len(values) == 2:
        return f"{values[0]} and {values[1]}"
    return f"{', '.join(values[:-1])}, and {values[-1]}"


def _payment_question(customer_name: str | None, walk_in: bool) -> str:
    payer = "the customer"
    if walk_in:
        payer = "the walk-in customer"
    elif customer_name:
        payer = customer_name
    return f"Should {payer} pay cash or card?"


def _variant_clarification(
    index: int, resolution: dict[str, Any]
) -> tuple[str, list[str]]:
    options = resolution.get("options", [])
    colors = _unique_non_null(option.get("color") for option in options)
    sizes = _unique_non_null(option.get("size") for option in options)
    if len(colors) > 1:
        return f"items[{index}].color", colors
    if len(sizes) > 1:
        return f"items[{index}].size", sizes
    return f"items[{index}].variant", [option.get("sku") for option in options]


def _variant_message(item: dict[str, Any], field: str) -> str:
    query = str(item.get("query") or "item").lower()
    if field.endswith(".color"):
        return f"{query} color"
    if field.endswith(".size"):
        return f"{query} size"
    return f"{query} variant"


def _variant_question(resolution: dict[str, Any]) -> str:
    options = resolution.get("options", [])
    option_text = [_option_display(option) for option in options]
    if option_text:
        return f"Did you want {_join_phrase(option_text)}?"
    return resolution.get("message", "Which variant did you want?")


def _option_display(option: dict[str, Any]) -> str:
    parts = [
        _display_size(value) if key == "size" else value
        for key, value in (("color", option.get("color")), ("size", option.get("size")))
        if value
    ]
    return " ".join(parts) if parts else str(option.get("sku"))


def _display_size(value: str) -> str:
    return {"S": "Small", "M": "Medium", "L": "Large"}.get(value, value)


def _unique_non_null(values: Any) -> list[str]:
    seen = []
    for value in values:
        if value is not None and value not in seen:
            seen.append(value)
    return seen


def _clarification(error: str, message: str) -> dict[str, Any]:
    return {
        "ok": False,
        "status": "clarification_needed",
        "error": error,
        "message": message,
    }


def _error(error: str, message: str) -> dict[str, Any]:
    return {
        "ok": False,
        "status": "error",
        "error": error,
        "message": message,
    }
