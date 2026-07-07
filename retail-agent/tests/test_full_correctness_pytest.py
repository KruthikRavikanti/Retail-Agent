from __future__ import annotations

import csv
from decimal import Decimal
from pathlib import Path
import subprocess
import sys

import pytest

from retail_agent.analytics import stockout_report, top_products_by_margin
from retail_agent.db import connect
from retail_agent.pricing import price_sku
from retail_agent.promotions import create_promotion
from retail_agent.purchasing import receive_purchase_order, reorder_below_reorder_point
from retail_agent.resolver import resolve_customer, resolve_product_or_sku
from retail_agent.returns import process_return
from retail_agent.sales import ring_up_sale
from retail_agent.seed import load_seed_data


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = PROJECT_ROOT / "data"


@pytest.fixture()
def conn(tmp_path):
    db = connect(tmp_path / "store.db")
    load_seed_data(db, DATA_DIR, reset=True)
    try:
        yield db
    finally:
        db.close()


def csv_count(name: str) -> int:
    with (DATA_DIR / name).open(newline="", encoding="utf-8") as handle:
        return sum(1 for _ in csv.DictReader(handle))


def table_count(conn, table: str) -> int:
    return conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


def test_reset_loads_all_csv_counts_and_walkin_null(tmp_path):
    db = connect(tmp_path / "store.db")
    try:
        load_seed_data(db, DATA_DIR, reset=True)
        load_seed_data(db, DATA_DIR, reset=True)

        expected_products = {
            row["product_id"]
            for row in csv.DictReader((DATA_DIR / "products.csv").open())
        }
        assert table_count(db, "products") == len(expected_products)
        assert table_count(db, "skus") == csv_count("products.csv")
        assert table_count(db, "customers") == csv_count("customers.csv")
        assert table_count(db, "suppliers") == csv_count("suppliers.csv")
        assert table_count(db, "supplier_offers") == csv_count("supplier_catalog.csv")
        assert table_count(db, "inventory") == csv_count("inventory.csv")
        assert table_count(db, "orders") == csv_count("orders.csv")
        assert table_count(db, "order_lines") == csv_count("order_lines.csv")
        assert table_count(db, "returns") == csv_count("returns.csv")
        assert table_count(db, "promotions") == csv_count("promotions.csv")

        walkin = db.execute(
            "SELECT customer_id FROM orders WHERE order_id = 'O-1002'"
        ).fetchone()
        assert walkin["customer_id"] is None
    finally:
        db.close()


def test_resolver_customer_unknown_and_ambiguity(conn):
    tote = resolve_product_or_sku(conn, "Canvas Tote")
    assert tote["ok"] and tote["sku"] == "TOTE"

    tee = resolve_product_or_sku(conn, "Classic Tee", color="Blue", size="Medium")
    assert tee["ok"] and tee["sku"] == "TEE-BLU-M"

    hoodie = resolve_product_or_sku(conn, "hoodie", size="medium")
    assert not hoodie["ok"]
    assert hoodie["error"] == "sku_ambiguous"

    sarah = resolve_customer(conn, "Sarah Chen")
    assert sarah["ok"] and sarah["customer_id"] == "C-001"

    unknown = resolve_product_or_sku(conn, "moon boots")
    assert not unknown["ok"]
    assert unknown["error"] == "product_not_found"
    assert "No product matched" in unknown["message"]


def test_pricing_rounding_windows_and_multiple_promos(conn):
    normal = price_sku(conn, "MUG", "2026-06-19")
    assert normal["paid_unit_price"] == Decimal("12.00")

    conn.execute(
        "INSERT INTO products (product_id, product_name, category) VALUES ('P-ROUND', 'Rounder', 'goods')"
    )
    conn.execute(
        "INSERT INTO skus (sku, product_id, retail_price) VALUES ('ROUND', 'P-ROUND', '0.05')"
    )
    conn.commit()
    rounded = price_sku(conn, "ROUND", "2026-06-19", order_discount_pct=10)
    assert rounded["paid_unit_price"] == Decimal("0.05")

    hoodie = price_sku(conn, "HOOD-NVY-L", "2026-05-10", order_discount_pct=10)
    tote = price_sku(conn, "TOTE", "2026-05-10", order_discount_pct=10)
    assert hoodie["paid_unit_price"] == Decimal("54.00")
    assert tote["paid_unit_price"] == Decimal("16.20")

    create_promotion(conn, "hoodies", 20, "2026-06-20", "2026-06-22")
    assert price_sku(conn, "HOOD-GRY-M", "2026-06-20")["register_unit_price"] == Decimal("48.00")
    assert price_sku(conn, "HOOD-GRY-M", "2026-06-22")["register_unit_price"] == Decimal("48.00")
    assert price_sku(conn, "HOOD-GRY-M", "2026-06-23")["register_unit_price"] == Decimal("60.00")

    create_promotion(conn, "apparel", 10, "2026-06-21", "2026-06-21")
    assert price_sku(conn, "HOOD-GRY-M", "2026-06-21")["register_unit_price"] == Decimal("48.00")


def test_sales_success_rejects_and_clarifies(conn):
    sale = ring_up_sale(
        conn,
        [
            {"query": "Classic Tee", "color": "Blue", "size": "M", "quantity": 2},
            {"query": "Canvas Tote", "quantity": 1},
        ],
        walk_in=True,
        payment_method="cash",
    )
    assert sale["ok"]
    assert sale["total_paid"] == Decimal("68.00")
    assert conn.execute("SELECT on_hand_qty FROM inventory WHERE sku = 'TOTE'").fetchone()[0] == 3

    before = conn.execute("SELECT on_hand_qty FROM inventory WHERE sku = 'TOTE'").fetchone()[0]
    insufficient = ring_up_sale(
        conn,
        [{"query": "Canvas Tote", "quantity": 10}],
        walk_in=True,
        payment_method="cash",
    )
    assert not insufficient["ok"]
    assert insufficient["error"] == "insufficient_stock"
    assert conn.execute("SELECT on_hand_qty FROM inventory WHERE sku = 'TOTE'").fetchone()[0] == before

    missing_payment = ring_up_sale(conn, [{"query": "Mug", "quantity": 1}], walk_in=True)
    assert missing_payment["status"] == "clarification_needed"

    ambiguous = ring_up_sale(
        conn,
        [{"query": "hoodie", "size": "medium", "quantity": 1}],
        customer_name="Sarah Chen",
        payment_method="card",
    )
    assert ambiguous["status"] == "clarification_needed"
    assert ambiguous["error"] == "sku_ambiguous"


def test_returns_refund_actual_paid_and_followup_memory(conn):
    before_hoodie = conn.execute(
        "SELECT on_hand_qty FROM inventory WHERE sku = 'HOOD-NVY-L'"
    ).fetchone()[0]
    good = process_return(
        conn,
        order_id="O-1006",
        item_query="hoodie",
        color="Navy",
        size="Large",
        condition="good",
    )
    assert good["ok"]
    assert good["refund_amount"] == Decimal("54.00")
    assert conn.execute("SELECT on_hand_qty FROM inventory WHERE sku = 'HOOD-NVY-L'").fetchone()[0] == before_hoodie + 1

    conn.execute("UPDATE skus SET retail_price = '999.00' WHERE sku = 'TOTE'")
    conn.commit()
    before_tote = conn.execute("SELECT on_hand_qty FROM inventory WHERE sku = 'TOTE'").fetchone()[0]
    damaged = process_return(
        conn,
        order_id="O-1006",
        item_query="Canvas Tote",
        condition="damaged",
    )
    assert damaged["refund_amount"] == Decimal("16.20")
    assert conn.execute("SELECT on_hand_qty FROM inventory WHERE sku = 'TOTE'").fetchone()[0] == before_tote

    too_many = process_return(
        conn,
        order_id="O-1006",
        item_query="hoodie",
        color="Navy",
        size="Large",
        quantity=1,
        condition="good",
    )
    assert too_many["error"] == "return_quantity_exceeds_available"

    conn.execute("DELETE FROM returns WHERE return_id <> 'R-2001'")
    conn.execute(
        """
        INSERT INTO session_context (key, value_json)
        VALUES ('last_order_id', '"O-1006"')
        ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json
        """
    )
    conn.commit()
    followup = process_return(conn, item_query="Canvas Tote", condition="damaged")
    assert followup["ok"]
    assert followup["order_id"] == "O-1006"


def test_promotions_inside_and_outside_window_sale(conn):
    promo = create_promotion(conn, "all hoodies", 20, "2026-06-20", "2026-06-22")
    assert promo["ok"]
    assert promo["scope_ref"] == "P-HOOD"

    sale = ring_up_sale(
        conn,
        [{"query": "hoodie", "color": "Gray", "size": "Medium", "quantity": 1}],
        walk_in=True,
        payment_method="card",
        order_date="2026-06-21",
    )
    assert sale["ok"]
    assert sale["line_items"][0]["register_unit_price"] == Decimal("48.00")

    outside = price_sku(conn, "HOOD-GRY-M", "2026-06-23")
    assert outside["register_unit_price"] == Decimal("60.00")


def test_purchasing_supplier_selection_and_receiving(conn):
    result = reorder_below_reorder_point(conn)
    assert result["ok"]
    assert result["purchase_orders"][0]["supplier_id"] == "SUP-NW"
    assert result["purchase_orders"][0]["lines"][0]["sku"] == "TOTE"

    conn.execute("DELETE FROM purchase_order_lines")
    conn.execute("DELETE FROM purchase_orders")
    conn.execute("INSERT INTO suppliers VALUES ('SUP-FAST', 'Fast Cheap Supply')")
    conn.execute("INSERT INTO supplier_offers VALUES ('SUP-FAST', 'P-TOTE', '6.75', 10)")
    conn.commit()
    cheaper_eligible = reorder_below_reorder_point(conn)
    assert cheaper_eligible["purchase_orders"][0]["supplier_id"] == "SUP-FAST"

    fresh = receive_purchase_order(
        conn,
        supplier_name="Northwind",
        item_query="Canvas Tote",
        ordered_qty=50,
        received_qty=40,
    )
    assert fresh["ok"]
    assert fresh["po_status"] == "partial"
    assert fresh["inventory_change"]["delta"] == 40


def test_analytics_margin_stockout_and_variant_aggregation(conn):
    margin = top_products_by_margin(conn, "2026-05-01", "2026-05-31", 5)
    assert len(margin) == 5
    assert [row["margin"] for row in margin] == sorted(
        [row["margin"] for row in margin], reverse=True
    )
    assert margin[0]["product_name"] == "Classic Tee"
    assert next(row for row in margin if row["product_name"] == "Classic Tee")["units_kept_sold"] == 30
    assert next(row for row in margin if row["product_name"] == "Pullover Hoodie")["units_kept_sold"] == 9

    stockout = stockout_report(conn)
    tote = next(row for row in stockout if row["product_name"] == "Canvas Tote")
    assert tote["below_reorder_point"]
    assert tote["days_of_cover"] < Decimal("14")


def test_cli_smoke_starts_and_health_check(tmp_path):
    db_path = tmp_path / "test_store.db"
    command = [
        sys.executable,
        "-m",
        "retail_agent.cli",
        "--data",
        "./data",
        "--db",
        str(db_path),
        "--reset",
    ]
    proc = subprocess.run(
        command,
        input=(
            "health check\n"
            "exit\n"
        ),
        text=True,
        capture_output=True,
        cwd=PROJECT_ROOT,
        timeout=10,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert "Health check:" in proc.stdout
    assert "Goodbye." in proc.stdout


def test_cli_rejects_offline_planner_option(tmp_path):
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "retail_agent.cli",
            "--data",
            "./data",
            "--db",
            str(tmp_path / "store.db"),
            "--reset",
            "--planner",
            "offline",
        ],
        text=True,
        capture_output=True,
        cwd=PROJECT_ROOT,
        timeout=10,
        check=False,
    )
    assert proc.returncode != 0
    assert "unrecognized arguments" in proc.stderr
