from __future__ import annotations

from pathlib import Path

import pytest

from retail_agent.agent import RetailAgent
from retail_agent.db import connect
from retail_agent.llm_planner import PlannerError
from retail_agent.seed import load_seed_data


PROJECT_ROOT = Path(__file__).resolve().parents[1]


class MockPlanner:
    def __init__(self, plans):
        self.plans = list(plans)
        self.session_summaries = []

    def plan(self, user_text, session_summary=None):
        self.session_summaries.append(session_summary or {})
        plan = self.plans.pop(0)
        if isinstance(plan, Exception):
            raise plan
        return plan


@pytest.fixture()
def conn(tmp_path):
    db = connect(tmp_path / "store.db")
    load_seed_data(db, PROJECT_ROOT / "data", reset=True)
    try:
        yield db
    finally:
        db.close()


def test_ollama_flow_visible_prompt_1_sale(conn):
    planner = MockPlanner(
        [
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
                                },
                                {"query": "Canvas Tote", "quantity": 1},
                            ],
                            "customer_name": None,
                            "walk_in": True,
                            "payment_method": "cash",
                            "order_date": "2026-06-19",
                            "order_discount_pct": 0,
                        },
                    }
                ],
            }
        ]
    )
    agent = RetailAgent(conn, llm_planner=planner)
    response = agent.handle("Ring this up")
    assert "Order O-1016" in response
    assert "Total paid: $68.00" in response


def test_ollama_flow_multi_step_promotion_then_sale(conn):
    planner = MockPlanner(
        [
            {
                "type": "tool_calls",
                "tool_calls": [
                    {
                        "tool_name": "create_promotion",
                        "arguments": {
                            "scope_query": "hoodies",
                            "percent_off": 20,
                            "start_date": "2026-06-20",
                            "end_date": "2026-06-22",
                            "description": "20% off hoodies",
                        },
                    },
                    {
                        "tool_name": "ring_up_sale",
                        "arguments": {
                            "items": [
                                {
                                    "query": "hoodie",
                                    "color": "Gray",
                                    "size": "M",
                                    "quantity": 1,
                                }
                            ],
                            "customer_name": None,
                            "walk_in": True,
                            "payment_method": "card",
                            "order_date": "2026-06-21",
                            "order_discount_pct": 0,
                        },
                    },
                ],
            }
        ]
    )
    agent = RetailAgent(conn, llm_planner=planner)
    response = agent.handle("Discount then sell")
    assert "PROMO-0001" in response
    assert "Total paid: $48.00" in response


def test_ollama_flow_return(conn):
    planner = MockPlanner(
        [
            {
                "type": "tool_calls",
                "tool_calls": [
                    {
                        "tool_name": "process_return",
                        "arguments": {
                            "order_id": "O-1006",
                            "item_query": "Canvas Tote",
                            "color": None,
                            "size": None,
                            "quantity": 1,
                            "condition": "damaged",
                            "return_date": "2026-06-19",
                        },
                    }
                ],
            }
        ]
    )
    agent = RetailAgent(conn, llm_planner=planner)
    response = agent.handle("Return the tote from O-1006")
    assert "Refund: $16.20" in response
    assert "not returned to sellable stock" in response


def test_invalid_tool_name_from_planner_is_rejected(conn):
    planner = MockPlanner(
        [
            {
                "type": "tool_calls",
                "tool_calls": [{"tool_name": "drop_tables", "arguments": {}}],
            }
        ]
    )
    agent = RetailAgent(conn, llm_planner=planner)
    response = agent.handle("do something unsafe")
    assert "invalid tool plan" in response
    assert "unknown tool" in response


def test_invalid_schema_returns_clean_error(conn):
    planner = MockPlanner([{"type": "tool_calls", "tool_calls": []}])
    agent = RetailAgent(conn, llm_planner=planner)
    response = agent.handle("bad output")
    assert "invalid tool plan" in response
    assert "non-empty" in response


def test_planner_clarification_is_returned_and_stored(conn):
    planner = MockPlanner([{"type": "clarification", "message": "Which color hoodie?"}])
    agent = RetailAgent(conn, llm_planner=planner)
    response = agent.handle("ring up a medium hoodie")
    assert response == "Which color hoodie?"
    assert agent.memory.get("pending_clarification") == "Which color hoodie?"


def test_followup_completion_uses_pending_context(conn):
    planner = MockPlanner(
        [
            {"type": "clarification", "message": "Cash or card?"},
            {
                "type": "tool_calls",
                "tool_calls": [
                    {
                        "tool_name": "ring_up_sale",
                        "arguments": {
                            "items": [{"query": "Canvas Tote", "quantity": 1}],
                            "customer_name": None,
                            "walk_in": True,
                            "payment_method": "cash",
                            "order_date": "2026-06-19",
                            "order_discount_pct": 0,
                        },
                    }
                ],
            },
        ]
    )
    agent = RetailAgent(conn, llm_planner=planner)
    assert agent.handle("Ring up a tote for a walk-in") == "Cash or card?"
    response = agent.handle("use cash")
    assert "Order O-1016" in response
    assert planner.session_summaries[-1]["pending_clarification"] == "Cash or card?"


def test_ollama_connection_failure_is_helpful(conn):
    planner = MockPlanner([PlannerError("Could not reach Ollama. Run: ollama pull llama3.1:8b")])
    agent = RetailAgent(conn, llm_planner=planner)
    response = agent.handle("Ring up a tote")
    assert "Could not reach Ollama" in response
    assert "ollama pull" in response
