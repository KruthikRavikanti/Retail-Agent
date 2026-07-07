from __future__ import annotations

import pytest

from retail_agent.llm_planner import PlanValidationError, validate_plan


def test_validate_plan_accepts_sale_tool_call():
    plan = validate_plan(
        {
            "type": "tool_calls",
            "tool_calls": [
                {
                    "tool_name": "ring_up_sale",
                    "arguments": {
                        "items": [
                            {
                                "query": "Classic Tee",
                                "color": "Blue",
                                "size": "M",
                                "quantity": 2,
                            }
                        ],
                        "customer_name": None,
                        "walk_in": True,
                        "payment_method": "cash",
                        "order_date": "today",
                    },
                }
            ],
        }
    )
    args = plan["tool_calls"][0]["arguments"]
    assert args["order_date"] == "2026-06-19"
    assert args["order_discount_pct"] == 0


def test_validate_plan_rejects_unknown_tool():
    with pytest.raises(PlanValidationError, match="unknown tool"):
        validate_plan(
            {
                "type": "tool_calls",
                "tool_calls": [{"tool_name": "delete_database", "arguments": {}}],
            }
        )


def test_validate_plan_rejects_unknown_arguments():
    with pytest.raises(PlanValidationError, match="unknown argument"):
        validate_plan(
            {
                "type": "tool_calls",
                "tool_calls": [
                    {
                        "tool_name": "get_order",
                        "arguments": {"order_id": "O-1001", "drop": True},
                    }
                ],
            }
        )


def test_validate_plan_clarification():
    plan = validate_plan({"type": "clarification", "message": "Which color?"})
    assert plan == {"type": "clarification", "message": "Which color?"}


def test_validate_margin_last_month_defaults():
    plan = validate_plan(
        {
            "type": "tool_calls",
            "tool_calls": [
                {
                    "tool_name": "top_products_by_margin",
                    "arguments": {"start_date": "last month", "end_date": "last month"},
                }
            ],
        }
    )
    args = plan["tool_calls"][0]["arguments"]
    assert args["start_date"] == "2026-05-01"
    assert args["end_date"] == "2026-05-31"
    assert args["limit"] == 5
