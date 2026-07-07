"""Ollama-backed planner that emits validated JSON tool calls."""

from __future__ import annotations

import json
import os
from typing import Any

from .tools import ALLOWED_TOOLS


TODAY = "2026-06-19"
LAST_MONTH_START = "2026-05-01"
LAST_MONTH_END = "2026-05-31"

PLAN_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "type": {"type": "string", "enum": ["tool_calls", "clarification", "unsupported"]},
        "message": {"type": "string"},
        "tool_calls": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "tool_name": {"type": "string", "enum": sorted(ALLOWED_TOOLS)},
                    "arguments": {"type": "object"},
                },
                "required": ["tool_name", "arguments"],
            },
        },
    },
    "required": ["type"],
}


SYSTEM_PROMPT = """
You are a planner for a retail store CLI agent. Convert the user's message into JSON tool calls only.
Do not answer the user directly unless asking for clarification. Do not calculate prices, refunds,
margins, supplier selection, stock-out results, or inventory changes. Python tools will do that.
Your job is only to extract intent and arguments.

Store facts:
- Today is 2026-06-19. "today" means 2026-06-19.
- "last month" means May 2026: start_date 2026-05-01 and end_date 2026-05-31.
- Product language: tee/tees/t-shirt/tshirt/shirt -> Classic Tee; hoodie/hoodies/pullover -> Pullover Hoodie; tote/canvas tote/bag -> Canvas Tote; mug/ceramic mug -> Ceramic Mug; socks/wool socks -> Wool Socks.
- Size normalization: small -> S, medium -> M, large -> L.
- Colors include Blue, Black, Gray, Navy.
- Walk-in means no customer. Payment methods are cash or card.
- Return conditions are good or damaged.

You will receive a session_summary object. Use it to resolve follow-up messages.
Session fields may include last_tool, last_order_id, last_return_id, last_po_id,
last_customer_name, last_item_context, last_inventory_query, last_analytics_query,
pending_tool_call, and pending_clarification.

If pending_tool_call exists, treat the user's new message as an answer to the pending
clarification unless the user clearly starts a new task. You may return a partial tool call
for the same tool with only the fields the user supplied; Python will merge it with the
pending call and validate the final result.

Multi-turn examples:
- Pending sale missing color/payment; user says "gray and card" -> return ring_up_sale with color Gray and payment_method card.
- Pending sale missing payment; user says "cash" -> return ring_up_sale with payment_method cash.
- Pending return missing condition; user says "good condition" -> return process_return with condition good.
- User says "now refund that" and last_order_id exists -> return process_return using last_order_id, but ask clarification if item or condition is missing.
- User says "receive the rest" and last_po_id exists -> return receive_purchase_order using last_po_id if enough information is available, otherwise ask clarification.
- User says "what about the tote?" after a stock or order discussion -> use last context if useful, but do not invent missing required fields.

Do not invent payment method. Do not invent color or size if ambiguous. Do not invent return
condition. Do not invent quantity unless singular wording clearly implies quantity 1. If
required information is missing, return a clarification JSON object.

Return JSON only, no markdown, no prose. Valid outputs:
{"type":"tool_calls","tool_calls":[{"tool_name":"ring_up_sale","arguments":{...}}]}
{"type":"clarification","message":"..."}
{"type":"unsupported","message":"..."}

Available tools and argument fields:
search_catalog: {"query": string, "color": string|null, "size": string|null, "category": string|null}
ring_up_sale: {"items":[{"query": string, "color": string|null, "size": string|null, "quantity": integer}], "customer_name": string|null, "walk_in": boolean, "payment_method": "cash"|"card"|null, "order_date": "YYYY-MM-DD", "order_discount_pct": number}
process_return: {"order_id": string|null, "item_query": string|null, "color": string|null, "size": string|null, "quantity": integer, "condition": "good"|"damaged"|null, "return_date": "YYYY-MM-DD"}
create_promotion: {"scope_query": string, "percent_off": number, "start_date": "YYYY-MM-DD", "end_date": "YYYY-MM-DD", "description": string|null}
reorder_below_reorder_point: {"order_date": "YYYY-MM-DD"}
receive_purchase_order: {"supplier_name": string|null, "item_query": string|null, "ordered_qty": integer|null, "received_qty": integer|null, "receipt_date": "YYYY-MM-DD", "po_id": string|null}
top_products_by_margin: {"start_date": "YYYY-MM-DD", "end_date": "YYYY-MM-DD", "limit": integer}
stockout_report: {"as_of_date": "YYYY-MM-DD", "threshold_days": integer}
get_order: {"order_id": string}
get_inventory: {"query": string|null}
"""


class PlannerError(Exception):
    """Raised when Ollama cannot produce a plan."""


class PlanValidationError(Exception):
    """Raised when model output is not a valid plan."""


class OllamaPlanner:
    def __init__(self, model: str | None = None, host: str | None = None) -> None:
        self.model = model or os.environ.get("OLLAMA_MODEL", "llama3.1:8b")
        self.host = host or os.environ.get("OLLAMA_HOST", "http://localhost:11434")
        try:
            from ollama import Client
        except Exception as exc:  # pragma: no cover - environment dependent
            raise PlannerError(
                "The ollama Python package is not installed. Run pip install -r requirements.txt."
            ) from exc
        self.client = Client(host=self.host)

    def plan(self, user_text: str, session_summary: dict | None = None) -> dict:
        messages = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {
                "role": "user",
                "content": json.dumps(
                    {
                        "user_text": user_text,
                        "session_summary": session_summary or {},
                    },
                    sort_keys=True,
                ),
            },
        ]
        try:
            try:
                response = self.client.chat(
                    model=self.model,
                    messages=messages,
                    format=PLAN_SCHEMA,
                    stream=False,
                )
            except TypeError:
                response = self.client.chat(
                    model=self.model,
                    messages=messages,
                    format="json",
                    stream=False,
                )
        except Exception as exc:
            raise PlannerError(
                "Ollama is required for natural-language planning. Please run:\n"
                "ollama pull llama3.1:8b\n"
                "ollama serve\n"
                "Then restart the agent."
            ) from exc

        content = _response_content(response)
        try:
            return json.loads(content)
        except json.JSONDecodeError as exc:
            raise PlanValidationError("Planner returned invalid JSON.") from exc


def validate_plan(plan: dict) -> dict:
    if not isinstance(plan, dict):
        raise PlanValidationError("Planner output must be a JSON object.")
    allowed_top = {"type", "tool_calls", "message"}
    unknown = set(plan) - allowed_top
    if unknown:
        raise PlanValidationError(f"Unknown top-level plan key(s): {sorted(unknown)}.")

    plan_type = plan.get("type")
    if plan_type not in {"tool_calls", "clarification", "unsupported"}:
        raise PlanValidationError("Plan type must be tool_calls, clarification, or unsupported.")
    if plan_type in {"clarification", "unsupported"}:
        message = plan.get("message")
        if not isinstance(message, str) or not message.strip():
            raise PlanValidationError(f"{plan_type} plans require a message.")
        return {"type": plan_type, "message": message.strip()}

    calls = plan.get("tool_calls")
    if not isinstance(calls, list) or not calls:
        raise PlanValidationError("tool_calls plan requires a non-empty tool_calls list.")
    normalized_calls = []
    for index, call in enumerate(calls, start=1):
        if not isinstance(call, dict):
            raise PlanValidationError(f"Tool call {index} must be an object.")
        if set(call) - {"tool_name", "arguments"}:
            raise PlanValidationError(f"Tool call {index} has unknown keys.")
        tool_name = call.get("tool_name")
        if tool_name not in ALLOWED_TOOLS:
            raise PlanValidationError(f"Tool call {index} uses unknown tool {tool_name!r}.")
        arguments = call.get("arguments")
        if not isinstance(arguments, dict):
            raise PlanValidationError(f"Tool call {index} arguments must be an object.")
        normalized_calls.append(
            {"tool_name": tool_name, "arguments": _validate_arguments(tool_name, arguments)}
        )
    return {"type": "tool_calls", "tool_calls": normalized_calls}


def _validate_arguments(tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
    validators = {
        "search_catalog": _validate_search_catalog,
        "ring_up_sale": _validate_ring_up_sale,
        "process_return": _validate_process_return,
        "create_promotion": _validate_create_promotion,
        "reorder_below_reorder_point": _validate_reorder,
        "receive_purchase_order": _validate_receive,
        "top_products_by_margin": _validate_margin,
        "stockout_report": _validate_stockout,
        "get_order": _validate_get_order,
        "get_inventory": _validate_get_inventory,
    }
    return validators[tool_name](args)


def _reject_unknown(args: dict[str, Any], allowed: set[str], tool_name: str) -> None:
    unknown = set(args) - allowed
    if unknown:
        raise PlanValidationError(f"{tool_name} received unknown argument(s): {sorted(unknown)}.")


def _nullable_str(value: Any, name: str) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        return _normalize_date_words(value.strip())
    raise PlanValidationError(f"{name} must be a string or null.")


def _required_str(args: dict[str, Any], name: str) -> str:
    value = args.get(name)
    if not isinstance(value, str) or not value.strip():
        raise PlanValidationError(f"{name} is required.")
    return _normalize_date_words(value.strip())


def _int(value: Any, name: str, *, default: int | None = None) -> int:
    if value is None and default is not None:
        return default
    if isinstance(value, bool) or not isinstance(value, int):
        raise PlanValidationError(f"{name} must be an integer.")
    return value


def _number(value: Any, name: str, *, default: int | float | None = None) -> int | float:
    if value is None and default is not None:
        return default
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise PlanValidationError(f"{name} must be a number.")
    return value


def _date(value: Any, name: str, *, default: str | None = None) -> str:
    if value is None and default is not None:
        return default
    if not isinstance(value, str):
        raise PlanValidationError(f"{name} must be a date string.")
    value = _normalize_date_words(value.strip())
    if value == "last month":
        raise PlanValidationError(f"{name} cannot be last month; use explicit start/end dates.")
    if not value:
        raise PlanValidationError(f"{name} is required.")
    return value


def _normalize_date_words(value: str) -> str:
    lowered = value.casefold()
    if lowered == "today":
        return TODAY
    return value


def _validate_search_catalog(args: dict[str, Any]) -> dict[str, Any]:
    _reject_unknown(args, {"query", "color", "size", "category"}, "search_catalog")
    return {"query": _required_str(args, "query")}


def _validate_ring_up_sale(args: dict[str, Any]) -> dict[str, Any]:
    allowed = {"items", "customer_name", "walk_in", "payment_method", "order_date", "order_discount_pct"}
    _reject_unknown(args, allowed, "ring_up_sale")
    items = args.get("items")
    if not isinstance(items, list) or not items:
        raise PlanValidationError("ring_up_sale requires non-empty items.")
    normalized_items = []
    for i, item in enumerate(items, start=1):
        if not isinstance(item, dict):
            raise PlanValidationError(f"ring_up_sale item {i} must be an object.")
        _reject_unknown(item, {"query", "color", "size", "quantity"}, "ring_up_sale item")
        normalized_items.append(
            {
                "query": _required_str(item, "query"),
                "color": _nullable_str(item.get("color"), "color"),
                "size": _nullable_str(item.get("size"), "size"),
                "quantity": _int(item.get("quantity"), "quantity", default=1),
            }
        )
    payment = args.get("payment_method")
    if payment is not None and payment not in {"cash", "card"}:
        raise PlanValidationError("payment_method must be cash, card, or null.")
    return {
        "items": normalized_items,
        "customer_name": _nullable_str(args.get("customer_name"), "customer_name"),
        "walk_in": bool(args.get("walk_in", False)),
        "payment_method": payment,
        "order_date": _date(args.get("order_date"), "order_date", default=TODAY),
        "order_discount_pct": _number(args.get("order_discount_pct"), "order_discount_pct", default=0),
    }


def _validate_process_return(args: dict[str, Any]) -> dict[str, Any]:
    allowed = {"order_id", "item_query", "color", "size", "quantity", "condition", "return_date"}
    _reject_unknown(args, allowed, "process_return")
    condition = args.get("condition")
    if condition is not None and condition not in {"good", "damaged"}:
        raise PlanValidationError("condition must be good, damaged, or null.")
    return {
        "order_id": _nullable_str(args.get("order_id"), "order_id"),
        "item_query": _nullable_str(args.get("item_query"), "item_query"),
        "color": _nullable_str(args.get("color"), "color"),
        "size": _nullable_str(args.get("size"), "size"),
        "quantity": _int(args.get("quantity"), "quantity", default=1),
        "condition": condition,
        "return_date": _date(args.get("return_date"), "return_date", default=TODAY),
    }


def _validate_create_promotion(args: dict[str, Any]) -> dict[str, Any]:
    allowed = {"scope_query", "percent_off", "start_date", "end_date", "description"}
    _reject_unknown(args, allowed, "create_promotion")
    return {
        "scope_query": _required_str(args, "scope_query"),
        "percent_off": _number(args.get("percent_off"), "percent_off"),
        "start_date": _date(args.get("start_date"), "start_date"),
        "end_date": _date(args.get("end_date"), "end_date"),
        "description": _nullable_str(args.get("description"), "description"),
    }


def _validate_reorder(args: dict[str, Any]) -> dict[str, Any]:
    _reject_unknown(args, {"order_date"}, "reorder_below_reorder_point")
    return {"order_date": _date(args.get("order_date"), "order_date", default=TODAY)}


def _validate_receive(args: dict[str, Any]) -> dict[str, Any]:
    allowed = {"supplier_name", "item_query", "ordered_qty", "received_qty", "receipt_date", "po_id"}
    _reject_unknown(args, allowed, "receive_purchase_order")
    return {
        "supplier_name": _nullable_str(args.get("supplier_name"), "supplier_name"),
        "item_query": _nullable_str(args.get("item_query"), "item_query"),
        "ordered_qty": None if args.get("ordered_qty") is None else _int(args.get("ordered_qty"), "ordered_qty"),
        "received_qty": None if args.get("received_qty") is None else _int(args.get("received_qty"), "received_qty"),
        "receipt_date": _date(args.get("receipt_date"), "receipt_date", default=TODAY),
        "po_id": _nullable_str(args.get("po_id"), "po_id"),
    }


def _validate_margin(args: dict[str, Any]) -> dict[str, Any]:
    _reject_unknown(args, {"start_date", "end_date", "limit"}, "top_products_by_margin")
    start = args.get("start_date")
    end = args.get("end_date")
    if start == "last month" or end == "last month":
        start, end = LAST_MONTH_START, LAST_MONTH_END
    return {
        "start_date": _date(start, "start_date", default=LAST_MONTH_START),
        "end_date": _date(end, "end_date", default=LAST_MONTH_END),
        "limit": _int(args.get("limit"), "limit", default=5),
    }


def _validate_stockout(args: dict[str, Any]) -> dict[str, Any]:
    _reject_unknown(args, {"as_of_date", "threshold_days"}, "stockout_report")
    return {
        "as_of_date": _date(args.get("as_of_date"), "as_of_date", default=TODAY),
        "threshold_days": _int(args.get("threshold_days"), "threshold_days", default=14),
    }


def _validate_get_order(args: dict[str, Any]) -> dict[str, Any]:
    _reject_unknown(args, {"order_id"}, "get_order")
    return {"order_id": _required_str(args, "order_id")}


def _validate_get_inventory(args: dict[str, Any]) -> dict[str, Any]:
    _reject_unknown(args, {"query"}, "get_inventory")
    return {"query": _nullable_str(args.get("query"), "query")}


def _response_content(response: Any) -> str:
    if isinstance(response, dict):
        message = response.get("message", {})
        if isinstance(message, dict):
            return str(message.get("content", ""))
    message = getattr(response, "message", None)
    if isinstance(message, dict):
        return str(message.get("content", ""))
    content = getattr(message, "content", None)
    if content is not None:
        return str(content)
    return str(response)
