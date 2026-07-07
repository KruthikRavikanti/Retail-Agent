from __future__ import annotations

from pathlib import Path

import pytest

from retail_agent.agent import RetailAgent
from retail_agent.db import connect
from retail_agent.seed import load_seed_data


PROJECT_ROOT = Path(__file__).resolve().parents[1]


class MockPlanner:
    def __init__(self, plans):
        self.plans = list(plans)
        self.session_summaries = []

    def plan(self, user_text, session_summary=None):
        self.session_summaries.append(session_summary or {})
        return self.plans.pop(0)


@pytest.fixture()
def conn(tmp_path):
    db = connect(tmp_path / "store.db")
    load_seed_data(db, PROJECT_ROOT / "data", reset=True)
    try:
        yield db
    finally:
        db.close()


def test_ambiguous_hoodie_sale_then_gray_and_card(conn):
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
                                    "query": "hoodie",
                                    "size": "M",
                                    "color": None,
                                    "quantity": 1,
                                }
                            ],
                            "customer_name": "Sarah Chen",
                            "walk_in": False,
                            "payment_method": None,
                            "order_date": "2026-06-19",
                            "order_discount_pct": 0,
                        },
                    }
                ],
            },
            {
                "type": "tool_calls",
                "tool_calls": [
                    {
                        "tool_name": "ring_up_sale",
                        "arguments": {
                            "items": [
                                {
                                    "query": "hoodie",
                                    "size": "M",
                                    "color": "Gray",
                                    "quantity": 1,
                                }
                            ],
                            "payment_method": "card",
                        },
                    }
                ],
            },
        ]
    )
    agent = RetailAgent(conn, llm_planner=planner)

    response = agent.handle("Ring up a hoodie in medium for Sarah Chen.")
    assert "hoodie color" in response
    assert "payment method" in response
    assert "Gray Medium" in response
    assert "Navy Medium" in response
    assert "cash or card" in response
    assert agent.memory.get("pending_tool_call")["tool_name"] == "ring_up_sale"

    response = agent.handle("Gray and card.")
    assert "Order O-1016" in response
    assert "Pullover Hoodie (Gray, M)" in response
    assert agent.memory.get("pending_tool_call") is None
    assert agent.memory.get("pending_clarification") is None
    assert planner.session_summaries[-1]["pending_tool_call"]["tool_name"] == "ring_up_sale"


def test_card_then_gray_completes_pending_hoodie_sale(conn):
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
                                    "query": "hoodie",
                                    "size": "M",
                                    "color": None,
                                    "quantity": 1,
                                }
                            ],
                            "customer_name": "Sarah Chen",
                            "walk_in": False,
                            "payment_method": None,
                            "order_date": "2026-06-19",
                        },
                    }
                ],
            },
            {
                "type": "tool_calls",
                "tool_calls": [
                    {"tool_name": "ring_up_sale", "arguments": {"payment_method": "card"}}
                ],
            },
            {
                "type": "tool_calls",
                "tool_calls": [
                    {
                        "tool_name": "ring_up_sale",
                        "arguments": {
                            "items": [
                                {
                                    "query": "hoodie",
                                    "size": "M",
                                    "color": "Gray",
                                    "quantity": 1,
                                }
                            ]
                        },
                    }
                ],
            },
        ]
    )
    agent = RetailAgent(conn, llm_planner=planner)
    before_gray = conn.execute(
        "SELECT on_hand_qty FROM inventory WHERE sku = 'HOOD-GRY-M'"
    ).fetchone()[0]

    response = agent.handle("Ring up a hoodie in medium for Sarah Chen.")
    assert "hoodie color" in response and "payment method" in response
    assert _order_count(conn, "O-1016") == 0
    assert conn.execute(
        "SELECT on_hand_qty FROM inventory WHERE sku = 'HOOD-GRY-M'"
    ).fetchone()[0] == before_gray

    response = agent.handle("card")
    assert "hoodie color" in response
    assert "payment method" not in response
    assert _order_count(conn, "O-1016") == 0

    response = agent.handle("Gray")
    assert "Order O-1016" in response
    assert "Payment: card" in response
    assert "Pullover Hoodie (Gray, M)" in response
    assert conn.execute(
        "SELECT on_hand_qty FROM inventory WHERE sku = 'HOOD-GRY-M'"
    ).fetchone()[0] == before_gray - 1


def test_gray_then_card_completes_pending_hoodie_sale(conn):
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
                                    "query": "hoodie",
                                    "size": "M",
                                    "color": None,
                                    "quantity": 1,
                                }
                            ],
                            "customer_name": "Sarah Chen",
                            "walk_in": False,
                            "payment_method": None,
                            "order_date": "2026-06-19",
                        },
                    }
                ],
            },
            {
                "type": "tool_calls",
                "tool_calls": [
                    {
                        "tool_name": "ring_up_sale",
                        "arguments": {
                            "items": [
                                {
                                    "query": "hoodie",
                                    "size": "M",
                                    "color": "Gray",
                                    "quantity": 1,
                                }
                            ]
                        },
                    }
                ],
            },
            {
                "type": "tool_calls",
                "tool_calls": [
                    {"tool_name": "ring_up_sale", "arguments": {"payment_method": "card"}}
                ],
            },
        ]
    )
    agent = RetailAgent(conn, llm_planner=planner)

    agent.handle("Ring up a hoodie in medium for Sarah Chen.")
    response = agent.handle("Gray")
    assert "payment method" in response
    assert "hoodie color" not in response
    assert _order_count(conn, "O-1016") == 0

    response = agent.handle("card")
    assert "Order O-1016" in response
    assert "Pullover Hoodie (Gray, M)" in response


def test_navy_cash_immediately_completes_and_never_defaults_to_gray(conn):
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
                                    "query": "hoodie",
                                    "size": "M",
                                    "color": None,
                                    "quantity": 1,
                                }
                            ],
                            "customer_name": "Sarah Chen",
                            "walk_in": False,
                            "payment_method": None,
                            "order_date": "2026-06-19",
                        },
                    }
                ],
            },
            {
                "type": "tool_calls",
                "tool_calls": [
                    {
                        "tool_name": "ring_up_sale",
                        "arguments": {
                            "items": [
                                {
                                    "query": "hoodie",
                                    "size": "M",
                                    "color": "Navy",
                                    "quantity": 1,
                                }
                            ],
                            "payment_method": "cash",
                        },
                    }
                ],
            },
        ]
    )
    agent = RetailAgent(conn, llm_planner=planner)
    before_gray = conn.execute(
        "SELECT on_hand_qty FROM inventory WHERE sku = 'HOOD-GRY-M'"
    ).fetchone()[0]
    before_navy = conn.execute(
        "SELECT on_hand_qty FROM inventory WHERE sku = 'HOOD-NVY-M'"
    ).fetchone()[0]

    agent.handle("Ring up a hoodie in medium for Sarah Chen.")
    response = agent.handle("Navy cash")
    assert "Order O-1016" in response
    assert "Pullover Hoodie (Navy, M)" in response
    assert "Payment: cash" in response
    assert conn.execute(
        "SELECT on_hand_qty FROM inventory WHERE sku = 'HOOD-GRY-M'"
    ).fetchone()[0] == before_gray
    assert conn.execute(
        "SELECT on_hand_qty FROM inventory WHERE sku = 'HOOD-NVY-M'"
    ).fetchone()[0] == before_navy - 1


def test_missing_payment_method_then_cash(conn):
    planner = MockPlanner(
        [
            {
                "type": "tool_calls",
                "tool_calls": [
                    {
                        "tool_name": "ring_up_sale",
                        "arguments": {
                            "items": [{"query": "Canvas Tote", "quantity": 1}],
                            "customer_name": None,
                            "walk_in": True,
                            "payment_method": None,
                            "order_date": "2026-06-19",
                        },
                    }
                ],
            },
            {
                "type": "tool_calls",
                "tool_calls": [
                    {
                        "tool_name": "ring_up_sale",
                        "arguments": {"payment_method": "cash"},
                    }
                ],
            },
        ]
    )
    agent = RetailAgent(conn, llm_planner=planner)

    assert "payment method" in agent.handle("Ring up one Canvas Tote for a walk-in.").lower()
    response = agent.handle("cash.")
    assert "Order O-1016" in response
    assert "Payment: cash" in response


def test_followup_refund_uses_last_order_then_condition_completion(conn):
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
                                    "query": "hoodie",
                                    "color": "Gray",
                                    "size": "M",
                                    "quantity": 1,
                                }
                            ],
                            "customer_name": None,
                            "walk_in": True,
                            "payment_method": "card",
                            "order_date": "2026-06-19",
                            "order_discount_pct": 0,
                        },
                    }
                ],
            },
            {
                "type": "tool_calls",
                "tool_calls": [
                    {
                        "tool_name": "process_return",
                        "arguments": {
                            "order_id": "O-1016",
                            "item_query": None,
                            "color": None,
                            "size": None,
                            "quantity": 1,
                            "condition": None,
                            "return_date": "2026-06-19",
                        },
                    }
                ],
            },
            {
                "type": "tool_calls",
                "tool_calls": [
                    {
                        "tool_name": "process_return",
                        "arguments": {
                            "item_query": "hoodie",
                            "color": "Gray",
                            "size": "M",
                            "condition": "good",
                        },
                    }
                ],
            },
        ]
    )
    agent = RetailAgent(conn, llm_planner=planner)

    assert "Order O-1016" in agent.handle("Ring up one gray medium hoodie for a walk-in paying card.")
    assert agent.memory.get("last_order_id") == "O-1016"

    response = agent.handle("now refund that")
    assert "condition" in response.lower()
    assert planner.session_summaries[-1]["last_order_id"] == "O-1016"

    response = agent.handle("the hoodie, good condition")
    assert "Refund: $60.00" in response
    assert "returned to sellable stock" in response
    assert agent.memory.get("pending_tool_call") is None


def test_return_missing_condition_then_damaged(conn):
    before = conn.execute("SELECT on_hand_qty FROM inventory WHERE sku = 'TOTE'").fetchone()[0]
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
                            "quantity": 1,
                            "condition": None,
                            "return_date": "2026-06-19",
                        },
                    }
                ],
            },
            {
                "type": "tool_calls",
                "tool_calls": [
                    {
                        "tool_name": "process_return",
                        "arguments": {"condition": "damaged"},
                    }
                ],
            },
        ]
    )
    agent = RetailAgent(conn, llm_planner=planner)

    assert "condition" in agent.handle("Return the Canvas Tote from order O-1006.").lower()
    response = agent.handle("damaged.")
    assert "Refund: $16.20" in response
    after = conn.execute("SELECT on_hand_qty FROM inventory WHERE sku = 'TOTE'").fetchone()[0]
    assert after == before


def test_receive_the_rest_uses_last_po(conn):
    planner = MockPlanner(
        [
            {
                "type": "tool_calls",
                "tool_calls": [
                    {
                        "tool_name": "receive_purchase_order",
                        "arguments": {
                            "supplier_name": "Northwind",
                            "item_query": "Canvas Tote",
                            "ordered_qty": 50,
                            "received_qty": 40,
                            "receipt_date": "2026-06-19",
                            "po_id": None,
                        },
                    }
                ],
            },
            {
                "type": "tool_calls",
                "tool_calls": [
                    {
                        "tool_name": "receive_purchase_order",
                        "arguments": {
                            "po_id": "PO-0001",
                            "received_qty": 10,
                            "receipt_date": "2026-06-19",
                        },
                    }
                ],
            },
        ]
    )
    agent = RetailAgent(conn, llm_planner=planner)

    assert "PO is partial" in agent.handle("50 totes were ordered and 40 arrived.")
    assert agent.memory.get("last_po_id") == "PO-0001"
    response = agent.handle("receive the rest")
    assert "Received 10 of 50 TOTE" in response
    assert "PO is received" in response
    assert planner.session_summaries[-1]["last_po_id"] == "PO-0001"


def test_new_task_overrides_pending_and_clears_it(conn):
    planner = MockPlanner(
        [
            {
                "type": "tool_calls",
                "tool_calls": [
                    {
                        "tool_name": "ring_up_sale",
                        "arguments": {
                            "items": [{"query": "Canvas Tote", "quantity": 1}],
                            "customer_name": None,
                            "walk_in": True,
                            "payment_method": None,
                            "order_date": "2026-06-19",
                        },
                    }
                ],
            },
            {
                "type": "tool_calls",
                "tool_calls": [
                    {
                        "tool_name": "stockout_report",
                        "arguments": {
                            "as_of_date": "2026-06-19",
                            "threshold_days": 14,
                        },
                    }
                ],
            },
        ]
    )
    agent = RetailAgent(conn, llm_planner=planner)

    assert "payment method" in agent.handle("Ring up one tote for a walk-in.").lower()
    assert agent.memory.get("pending_tool_call") is not None
    response = agent.handle("Actually, what's about to stock out?")
    assert "Canvas Tote" in response
    assert agent.memory.get("pending_tool_call") is None


def test_session_summary_is_passed_to_planner(conn):
    planner = MockPlanner(
        [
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
                        },
                    }
                ],
            },
            {"type": "unsupported", "message": "No-op"},
        ]
    )
    agent = RetailAgent(conn, llm_planner=planner)

    agent.handle("Ring up a tote.")
    agent.handle("What about that?")
    assert planner.session_summaries[-1]["last_order_id"] == "O-1016"
    assert planner.session_summaries[-1]["last_item_context"]["sku"] == "TOTE"


def _order_count(conn, order_id: str) -> int:
    return conn.execute(
        "SELECT COUNT(*) FROM orders WHERE order_id = ?", (order_id,)
    ).fetchone()[0]
