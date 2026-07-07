from __future__ import annotations

from decimal import Decimal
from pathlib import Path
import tempfile
import unittest

from retail_agent.db import connect
from retail_agent.pricing import price_sku
from retail_agent.promotions import create_promotion
from retail_agent.purchasing import receive_purchase_order, reorder_below_reorder_point
from retail_agent.sales import ring_up_sale
from retail_agent.seed import load_seed_data


PROJECT_ROOT = Path(__file__).resolve().parents[1]


class PromotionsPurchasingTests(unittest.TestCase):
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

    def test_reorder_below_reorder_point_creates_po_for_low_stock_skus(self) -> None:
        result = reorder_below_reorder_point(self.conn, order_date="2026-06-19")

        self.assertTrue(result["ok"])
        self.assertEqual(len(result["purchase_orders"]), 1)
        po = result["purchase_orders"][0]
        self.assertEqual(po["supplier_id"], "SUP-NW")
        self.assertEqual([line["sku"] for line in po["lines"]], ["TOTE"])
        self.assertEqual(po["lines"][0]["ordered_qty"], 50)

        db_line = self.conn.execute(
            """
            SELECT po.supplier_id, pol.sku, pol.ordered_qty, pol.received_qty
            FROM purchase_orders po
            JOIN purchase_order_lines pol ON pol.po_id = po.po_id
            WHERE pol.sku = 'TOTE'
            """
        ).fetchone()
        self.assertEqual(db_line["supplier_id"], "SUP-NW")
        self.assertEqual(db_line["ordered_qty"], 50)
        self.assertEqual(db_line["received_qty"], 0)

    def test_supplier_selection_ignores_too_slow_cheaper_supplier(self) -> None:
        result = reorder_below_reorder_point(self.conn)

        line = result["purchase_orders"][0]["lines"][0]
        self.assertEqual(line["sku"], "TOTE")
        self.assertEqual(result["purchase_orders"][0]["supplier_name"], "Northwind Supply")
        self.assertEqual(line["unit_cost"], Decimal("7.00"))
        self.assertEqual(line["lead_time_days"], 7)

    def test_canvas_tote_chooses_northwind_when_cheaper_supplier_is_too_slow(self) -> None:
        result = reorder_below_reorder_point(self.conn)

        po = result["purchase_orders"][0]
        self.assertEqual(po["supplier_id"], "SUP-NW")
        self.assertNotEqual(po["supplier_id"], "SUP-PG")

    def test_receive_40_of_50_canvas_totes_from_northwind_marks_partial(self) -> None:
        before = self.inventory_qty("TOTE")
        result = receive_purchase_order(
            self.conn,
            supplier_name="Northwind",
            item_query="Canvas Totes",
            ordered_qty=50,
            received_qty=40,
            receipt_date="2026-06-19",
        )

        self.assertTrue(result["ok"])
        self.assertEqual(result["received_qty"], 40)
        self.assertEqual(result["po_status"], "partial")
        self.assertEqual(self.inventory_qty("TOTE"), before + 40)

        line = self.conn.execute(
            """
            SELECT ordered_qty, received_qty
            FROM purchase_order_lines
            WHERE po_id = ? AND sku = 'TOTE'
            """,
            (result["po_id"],),
        ).fetchone()
        self.assertEqual(line["ordered_qty"], 50)
        self.assertEqual(line["received_qty"], 40)

    def test_hoodie_promo_affects_pricing_and_sale_on_active_date(self) -> None:
        promo = create_promotion(
            self.conn,
            "all hoodies",
            20,
            "2026-06-20",
            "2026-06-22",
        )
        self.assertTrue(promo["ok"])
        self.assertEqual(promo["promo_id"], "PROMO-0001")
        self.assertEqual(promo["scope_type"], "product")
        self.assertEqual(promo["scope_ref"], "P-HOOD")

        priced = price_sku(self.conn, "HOOD-GRY-M", "2026-06-21")
        self.assertEqual(priced["register_unit_price"], Decimal("48.00"))

        sale = ring_up_sale(
            self.conn,
            [{"query": "hoodie", "color": "Gray", "size": "Medium", "quantity": 1}],
            walk_in=True,
            payment_method="card",
            order_date="2026-06-21",
        )
        self.assertTrue(sale["ok"])
        self.assertEqual(sale["line_items"][0]["register_unit_price"], Decimal("48.00"))
        self.assertEqual(sale["total_paid"], Decimal("48.00"))


if __name__ == "__main__":
    unittest.main()
