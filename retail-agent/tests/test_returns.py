from __future__ import annotations

from decimal import Decimal
from pathlib import Path
import json
import tempfile
import unittest

from retail_agent.db import connect
from retail_agent.returns import process_return
from retail_agent.seed import load_seed_data


PROJECT_ROOT = Path(__file__).resolve().parents[1]


class ReturnsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.conn = connect(Path(self.tmpdir.name) / "store.db")
        load_seed_data(self.conn, PROJECT_ROOT / "data", reset=True)

    def tearDown(self) -> None:
        self.conn.close()
        self.tmpdir.cleanup()

    def inventory_qty(self, sku: str) -> int:
        row = self.conn.execute(
            "SELECT on_hand_qty FROM inventory WHERE sku = ?", (sku,)
        ).fetchone()
        return int(row["on_hand_qty"])

    def test_sarah_returns_one_navy_large_hoodie_good(self) -> None:
        before = self.inventory_qty("HOOD-NVY-L")
        result = process_return(
            self.conn,
            order_id="O-1006",
            item_query="hoodie",
            color="Navy",
            size="Large",
            quantity=1,
            condition="good",
        )

        self.assertTrue(result["ok"])
        self.assertEqual(result["return_id"], "R-2002")
        self.assertEqual(result["refund_amount"], Decimal("54.00"))
        self.assertEqual(result["paid_unit_price"], Decimal("54.00"))
        self.assertEqual(self.inventory_qty("HOOD-NVY-L"), before + 1)

    def test_return_canvas_tote_from_o1006_damaged(self) -> None:
        before = self.inventory_qty("TOTE")
        result = process_return(
            self.conn,
            order_id="O-1006",
            item_query="Canvas Tote",
            quantity=1,
            condition="damaged",
        )

        self.assertTrue(result["ok"])
        self.assertEqual(result["refund_amount"], Decimal("16.20"))
        self.assertEqual(result["paid_unit_price"], Decimal("16.20"))
        self.assertEqual(self.inventory_qty("TOTE"), before)

    def test_cannot_return_more_than_remaining_returnable_quantity(self) -> None:
        result = process_return(
            self.conn,
            order_id="O-1006",
            item_query="hoodie",
            color="Navy",
            size="Large",
            quantity=2,
            condition="good",
        )

        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "return_quantity_exceeds_available")
        self.assertEqual(result["returnable_qty"], 1)

    def test_missing_condition_asks_clarification(self) -> None:
        result = process_return(
            self.conn,
            order_id="O-1006",
            item_query="Canvas Tote",
            quantity=1,
        )

        self.assertFalse(result["ok"])
        self.assertEqual(result["status"], "clarification_needed")
        self.assertEqual(result["error"], "condition_required")

    def test_uses_last_order_id_when_order_id_is_omitted(self) -> None:
        self.conn.execute(
            """
            INSERT INTO session_context (key, value_json)
            VALUES ('last_order_id', ?)
            """,
            (json.dumps("O-1006"),),
        )
        self.conn.commit()

        result = process_return(
            self.conn,
            item_query="Canvas Tote",
            quantity=1,
            condition="damaged",
        )

        self.assertTrue(result["ok"])
        self.assertEqual(result["order_id"], "O-1006")
        self.assertEqual(result["refund_amount"], Decimal("16.20"))

        last_return = self.conn.execute(
            "SELECT value_json FROM session_context WHERE key = 'last_return_id'"
        ).fetchone()
        self.assertEqual(json.loads(last_return["value_json"]), result["return_id"])


if __name__ == "__main__":
    unittest.main()
