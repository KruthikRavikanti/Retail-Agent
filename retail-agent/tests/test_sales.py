from __future__ import annotations

from decimal import Decimal
from pathlib import Path
import tempfile
import unittest

from retail_agent.db import connect
from retail_agent.sales import ring_up_sale
from retail_agent.seed import load_seed_data


PROJECT_ROOT = Path(__file__).resolve().parents[1]


class SalesTests(unittest.TestCase):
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

    def test_ring_up_walk_in_tee_and_tote(self) -> None:
        result = ring_up_sale(
            self.conn,
            [
                {
                    "query": "Classic Tee",
                    "color": "Blue",
                    "size": "M",
                    "quantity": 2,
                },
                {"query": "Canvas Tote", "quantity": 1},
            ],
            walk_in=True,
            payment_method="cash",
            order_date="2026-06-19",
        )

        self.assertTrue(result["ok"])
        self.assertEqual(result["order_id"], "O-1016")
        self.assertEqual(result["customer"], "Walk-in")
        self.assertEqual(result["subtotal"], Decimal("68.00"))
        self.assertEqual(result["total_paid"], Decimal("68.00"))
        self.assertEqual(self.inventory_qty("TEE-BLU-M"), 20)
        self.assertEqual(self.inventory_qty("TOTE"), 3)

        order = self.conn.execute(
            "SELECT order_id, customer_id, payment_method FROM orders WHERE order_id = ?",
            (result["order_id"],),
        ).fetchone()
        self.assertIsNotNone(order)
        self.assertIsNone(order["customer_id"])
        self.assertEqual(order["payment_method"], "cash")

        last_order = self.conn.execute(
            "SELECT value_json FROM session_context WHERE key = 'last_order_id'"
        ).fetchone()
        self.assertEqual(last_order["value_json"], '"O-1016"')

    def test_ring_up_ten_canvas_totes_fails_without_mutating_inventory(self) -> None:
        before = self.inventory_qty("TOTE")
        result = ring_up_sale(
            self.conn,
            [{"query": "Canvas Tote", "quantity": 10}],
            walk_in=True,
            payment_method="cash",
        )

        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "insufficient_stock")
        self.assertEqual(self.inventory_qty("TOTE"), before)
        count = self.conn.execute(
            "SELECT COUNT(*) FROM orders WHERE order_id = 'O-1016'"
        ).fetchone()[0]
        self.assertEqual(count, 0)

    def test_ring_up_medium_hoodie_for_sarah_requires_color(self) -> None:
        result = ring_up_sale(
            self.conn,
            [{"query": "hoodie", "size": "medium", "quantity": 1}],
            customer_name="Sarah Chen",
            payment_method="card",
        )

        self.assertFalse(result["ok"])
        self.assertEqual(result["status"], "clarification_needed")
        self.assertEqual(result["error"], "sku_ambiguous")
        self.assertEqual(
            {option["sku"] for option in result["resolution"]["options"]},
            {"HOOD-GRY-M", "HOOD-NVY-M"},
        )

    def test_customer_lookup_for_sarah_chen_works(self) -> None:
        result = ring_up_sale(
            self.conn,
            [{"query": "Wool Socks", "quantity": 1}],
            customer_name="Sarah Chen",
            payment_method="card",
        )

        self.assertTrue(result["ok"])
        self.assertEqual(result["customer_id"], "C-001")
        self.assertEqual(result["customer"], "Sarah Chen")

    def test_missing_payment_method_returns_clarification(self) -> None:
        result = ring_up_sale(
            self.conn,
            [{"query": "Canvas Tote", "quantity": 1}],
            walk_in=True,
        )

        self.assertFalse(result["ok"])
        self.assertEqual(result["status"], "clarification_needed")
        self.assertEqual(result["error"], "payment_method_required")


if __name__ == "__main__":
    unittest.main()
