from __future__ import annotations

from decimal import Decimal
from pathlib import Path
import tempfile
import unittest

from retail_agent.analytics import (
    format_margin_report,
    format_stockout_report,
    stockout_report,
    top_products_by_margin,
)
from retail_agent.db import connect
from retail_agent.seed import load_seed_data


PROJECT_ROOT = Path(__file__).resolve().parents[1]


class AnalyticsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.conn = connect(Path(self.tmpdir.name) / "store.db")
        load_seed_data(self.conn, PROJECT_ROOT / "data", reset=True)

    def tearDown(self) -> None:
        self.conn.close()
        self.tmpdir.cleanup()

    def test_top_five_products_by_margin_last_month(self) -> None:
        result = top_products_by_margin(
            self.conn, "2026-05-01", "2026-05-31", limit=5
        )

        self.assertEqual(len(result), 5)
        margins = [row["margin"] for row in result]
        self.assertEqual(margins, sorted(margins, reverse=True))
        self.assertEqual([row["product_name"] for row in result][0], "Classic Tee")
        self.assertEqual(result[0]["units_kept_sold"], 30)
        self.assertEqual(result[0]["margin"], Decimal("420.00"))
        self.assertIn("Classic Tee", format_margin_report(result))

    def test_stockout_report_flags_canvas_tote(self) -> None:
        result = stockout_report(self.conn)
        names = {row["product_name"] for row in result}

        self.assertIn("Canvas Tote", names)
        tote = next(row for row in result if row["product_name"] == "Canvas Tote")
        self.assertTrue(tote["below_reorder_point"])
        self.assertEqual(tote["total_on_hand"], 4)
        self.assertEqual(tote["monthly_units"], 10)
        self.assertLess(tote["days_of_cover"], Decimal("14"))
        self.assertIn("Canvas Tote", format_stockout_report(result))

    def test_products_with_zero_may_velocity_do_not_crash(self) -> None:
        self.conn.execute(
            "INSERT INTO products (product_id, product_name, category) VALUES (?, ?, ?)",
            ("P-ZERO", "Zero Velocity Item", "goods"),
        )
        self.conn.execute(
            """
            INSERT INTO skus (sku, product_id, color, size, retail_price)
            VALUES (?, ?, NULL, NULL, ?)
            """,
            ("ZERO", "P-ZERO", "5.00"),
        )
        self.conn.execute(
            """
            INSERT INTO inventory (sku, on_hand_qty, reorder_point, reorder_qty)
            VALUES (?, ?, ?, ?)
            """,
            ("ZERO", 100, 10, 20),
        )
        self.conn.commit()

        result = stockout_report(self.conn)
        self.assertNotIn("Zero Velocity Item", {row["product_name"] for row in result})

    def test_variant_products_are_aggregated_at_product_level(self) -> None:
        margin = top_products_by_margin(
            self.conn, "2026-05-01", "2026-05-31", limit=5
        )
        tee = next(row for row in margin if row["product_name"] == "Classic Tee")
        hoodie = next(row for row in margin if row["product_name"] == "Pullover Hoodie")
        self.assertEqual(tee["units_kept_sold"], 30)
        self.assertEqual(hoodie["units_kept_sold"], 9)

        self.conn.execute(
            "UPDATE inventory SET reorder_point = 10 WHERE sku = 'HOOD-GRY-M'"
        )
        self.conn.commit()
        stockout = stockout_report(self.conn)
        hoodie_stockout = next(
            row for row in stockout if row["product_name"] == "Pullover Hoodie"
        )
        self.assertEqual(hoodie_stockout["total_on_hand"], 30)
        self.assertEqual(hoodie_stockout["monthly_units"], 10)


if __name__ == "__main__":
    unittest.main()
