from __future__ import annotations

from decimal import Decimal
from pathlib import Path
import tempfile
import unittest

from retail_agent.db import connect
from retail_agent.pricing import line_total, money, price_sku
from retail_agent.resolver import resolve_product_or_sku
from retail_agent.seed import load_seed_data


PROJECT_ROOT = Path(__file__).resolve().parents[1]


class ResolverPricingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.conn = connect(Path(self.tmpdir.name) / "store.db")
        load_seed_data(self.conn, PROJECT_ROOT / "data", reset=True)

    def tearDown(self) -> None:
        self.conn.close()
        self.tmpdir.cleanup()

    def test_resolving_canvas_tote_returns_one_sku(self) -> None:
        result = resolve_product_or_sku(self.conn, "Canvas Tote")
        self.assertTrue(result["ok"])
        self.assertEqual(result["sku"], "TOTE")

    def test_resolving_classic_tee_blue_medium_returns_correct_sku(self) -> None:
        result = resolve_product_or_sku(
            self.conn, "Classic Tee", color="Blue", size="Medium"
        )
        self.assertTrue(result["ok"])
        self.assertEqual(result["sku"], "TEE-BLU-M")

    def test_resolving_hoodie_medium_without_color_is_ambiguous(self) -> None:
        result = resolve_product_or_sku(self.conn, "hoodie in medium", size="medium")
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "sku_ambiguous")
        self.assertEqual({option["sku"] for option in result["options"]}, {"HOOD-GRY-M", "HOOD-NVY-M"})

    def test_no_variant_products_work_without_special_cases(self) -> None:
        result = resolve_product_or_sku(self.conn, "bag")
        self.assertTrue(result["ok"])
        self.assertEqual(result["sku"], "TOTE")
        self.assertIsNone(result["match"]["color"])
        self.assertIsNone(result["match"]["size"])

    def test_pricing_normal_item_returns_retail_price(self) -> None:
        result = price_sku(self.conn, "MUG", "2026-06-19")
        self.assertEqual(result["retail_price"], Decimal("12.00"))
        self.assertEqual(result["register_unit_price"], Decimal("12.00"))
        self.assertEqual(result["paid_unit_price"], Decimal("12.00"))
        self.assertIsNone(result["promotion"])

    def test_pricing_hoodie_under_future_product_promo_returns_48(self) -> None:
        self.conn.execute(
            """
            INSERT INTO promotions
                (promo_id, description, type, value, scope_type, scope_ref,
                 start_date, end_date)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "PR-999",
                "Hoodie sale",
                "percent_off",
                "20",
                "product",
                "P-HOOD",
                "2026-06-20",
                "2026-06-22",
            ),
        )
        self.conn.commit()

        result = price_sku(self.conn, "HOOD-GRY-M", "2026-06-21")
        self.assertEqual(result["retail_price"], Decimal("60.00"))
        self.assertEqual(result["register_unit_price"], Decimal("48.00"))
        self.assertEqual(result["paid_unit_price"], Decimal("48.00"))
        self.assertEqual(result["promotion"]["promo_id"], "PR-999")

    def test_order_level_discount_examples(self) -> None:
        hoodie = price_sku(self.conn, "HOOD-NVY-L", "2026-05-10", 10)
        tote = price_sku(self.conn, "TOTE", "2026-05-10", 10)

        self.assertEqual(hoodie["paid_unit_price"], Decimal("54.00"))
        self.assertEqual(tote["paid_unit_price"], Decimal("16.20"))

    def test_line_total_uses_paid_unit_price(self) -> None:
        result = line_total(self.conn, "TOTE", 3, "2026-06-19", 10)
        self.assertEqual(result["paid_unit_price"], money("16.20"))
        self.assertEqual(result["paid_line_total"], money("48.60"))


if __name__ == "__main__":
    unittest.main()
