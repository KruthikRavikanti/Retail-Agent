"""Natural-language agent driven only by validated Ollama tool plans."""

from __future__ import annotations

import sqlite3
from typing import Any

from .llm_planner import OllamaPlanner, PlanValidationError, PlannerError, validate_plan
from .memory import (
    SessionMemory,
    delete_context,
    get_session_summary,
    set_context,
)
from .tools import execute_tool


class RetailAgent:
    def __init__(
        self,
        conn: sqlite3.Connection,
        llm_planner: OllamaPlanner | None = None,
    ) -> None:
        self.conn = conn
        self.memory = SessionMemory(conn)
        self.llm_planner = llm_planner

    def handle(self, user_text: str) -> str:
        text = user_text.strip()
        if not text:
            return "Please enter an instruction."
        self.memory.append_turn("user", text)

        response = self._handle_with_ollama(text)
        self.memory.append_turn("assistant", response)
        return response

    def _handle_with_ollama(self, text: str) -> str:
        try:
            planner = self.llm_planner or OllamaPlanner()
            plan = self._validate_plan_with_pending(
                planner.plan(text, session_summary=self._session_summary())
            )
        except PlannerError as exc:
            return str(exc)
        except PlanValidationError as exc:
            return f"Planner returned an invalid tool plan: {exc}"

        if plan["type"] == "clarification":
            set_context(self.conn, "pending_clarification", plan["message"])
            return plan["message"]
        if plan["type"] == "unsupported":
            return plan["message"]

        responses = []
        for call in plan["tool_calls"]:
            executable_call = self._merge_with_pending_if_needed(call)
            wrapped = execute_tool(
                self.conn,
                executable_call["tool_name"],
                executable_call["arguments"],
            )
            self._remember_wrapped_result(executable_call["tool_name"], wrapped)
            responses.append(wrapped["message"])
            if not wrapped["ok"] or wrapped["type"] in {"clarification", "error"}:
                if wrapped["type"] == "clarification":
                    self._store_pending_tool_call(executable_call, wrapped["message"])
                break
            self._clear_pending()
        return "\n\n".join(responses)

    def _validate_plan_with_pending(self, raw_plan: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(raw_plan, dict):
            return validate_plan(raw_plan)
        if raw_plan.get("type") != "tool_calls":
            return validate_plan(raw_plan)

        calls = raw_plan.get("tool_calls")
        if not isinstance(calls, list) or not calls:
            return validate_plan(raw_plan)

        pending = self.memory.get("pending_tool_call")
        merged_calls = []
        for call in calls:
            if (
                isinstance(call, dict)
                and pending
                and pending.get("tool_name") == call.get("tool_name")
            ):
                merged_calls.append(merge_pending_tool_call(pending, call))
            else:
                merged_calls.append(call)
        return validate_plan({"type": "tool_calls", "tool_calls": merged_calls})

    def _session_summary(self) -> dict[str, Any]:
        return get_session_summary(self.conn)

    def _merge_with_pending_if_needed(self, call: dict[str, Any]) -> dict[str, Any]:
        return call

    def _store_pending_tool_call(self, call: dict[str, Any], question: str) -> None:
        turn_count = len(self.memory.get("turns", []))
        pending = {
            "tool_name": call["tool_name"],
            "arguments": call["arguments"],
            "reason": "clarification_needed",
            "question": question,
            "created_at_turn": turn_count,
        }
        set_context(self.conn, "pending_tool_call", pending)
        set_context(self.conn, "pending_clarification", question)

    def _clear_pending(self) -> None:
        delete_context(self.conn, "pending_tool_call")
        delete_context(self.conn, "pending_clarification")

    def _remember_wrapped_result(self, tool_name: str, wrapped: dict[str, Any]) -> None:
        set_context(self.conn, "last_tool", tool_name)
        data = wrapped.get("data")
        if not isinstance(data, dict) or not data.get("ok"):
            return

        if tool_name == "ring_up_sale":
            set_context(self.conn, "last_order_id", data.get("order_id"))
            if data.get("customer") and data.get("customer") != "Walk-in":
                set_context(self.conn, "last_customer_name", data.get("customer"))
            if data.get("line_items"):
                last_item = data["line_items"][-1]
                set_context(self.conn, "last_item_context", last_item)
        elif tool_name == "process_return":
            set_context(self.conn, "last_return_id", data.get("return_id"))
            set_context(self.conn, "last_order_id", data.get("order_id"))
            set_context(
                self.conn,
                "last_item_context",
                {
                    "product_name": data.get("product_name"),
                    "sku": data.get("sku"),
                    "color": data.get("color"),
                    "size": data.get("size"),
                },
            )
        elif tool_name in {"reorder_below_reorder_point", "receive_purchase_order"}:
            po_id = data.get("po_id")
            if not po_id and data.get("purchase_orders"):
                po_id = data["purchase_orders"][-1]["po_id"]
            if po_id:
                set_context(self.conn, "last_po_id", po_id)
            if data.get("sku") or data.get("product_id"):
                set_context(
                    self.conn,
                    "last_item_context",
                    {
                        "sku": data.get("sku"),
                        "product_id": data.get("product_id"),
                    },
                )
        elif tool_name == "get_inventory":
            set_context(self.conn, "last_inventory_query", data)
        elif tool_name in {"top_products_by_margin", "stockout_report"}:
            set_context(self.conn, "last_analytics_query", {"tool_name": tool_name})


def merge_pending_tool_call(
    pending_tool_call: dict[str, Any], new_tool_call: dict[str, Any]
) -> dict[str, Any]:
    """Merge a partial follow-up tool call into a pending tool call."""
    merged = {
        "tool_name": pending_tool_call["tool_name"],
        "arguments": _deep_merge_arguments(
            pending_tool_call.get("arguments", {}),
            new_tool_call.get("arguments", {}),
        ),
    }
    return merged


def _deep_merge_arguments(
    pending_args: dict[str, Any], new_args: dict[str, Any]
) -> dict[str, Any]:
    merged = dict(pending_args)
    for key, value in new_args.items():
        if value is None:
            continue
        if key == "items" and isinstance(value, list):
            merged["items"] = _merge_items(merged.get("items", []), value)
        elif isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge_arguments(merged[key], value)
        else:
            merged[key] = value
    return merged


def _merge_items(
    pending_items: list[dict[str, Any]], new_items: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    if not pending_items:
        return new_items
    merged_items = [dict(item) for item in pending_items]
    for index, new_item in enumerate(new_items):
        if index >= len(merged_items):
            merged_items.append(dict(new_item))
            continue
        for key, value in new_item.items():
            if value is not None:
                merged_items[index][key] = value
    return merged_items
