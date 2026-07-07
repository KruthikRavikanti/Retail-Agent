"""SQLite schema management for the retail agent."""

from __future__ import annotations

import sqlite3
from pathlib import Path


TABLES = (
    "purchase_receipts",
    "purchase_order_lines",
    "purchase_orders",
    "session_context",
    "promotions",
    "returns",
    "order_lines",
    "orders",
    "inventory",
    "supplier_offers",
    "suppliers",
    "skus",
    "products",
    "customers",
)


def connect(db_path: str | Path) -> sqlite3.Connection:
    """Open a SQLite connection with project defaults enabled."""
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def create_schema(conn: sqlite3.Connection, *, reset: bool = False) -> None:
    """Create all tables, optionally dropping existing data first."""
    if reset:
        drop_schema(conn)

    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS products (
            product_id TEXT PRIMARY KEY,
            product_name TEXT NOT NULL,
            category TEXT NOT NULL CHECK (category IN ('apparel', 'goods'))
        );

        CREATE TABLE IF NOT EXISTS skus (
            sku TEXT PRIMARY KEY,
            product_id TEXT NOT NULL REFERENCES products(product_id),
            color TEXT,
            size TEXT,
            retail_price TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS customers (
            customer_id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            email TEXT NOT NULL,
            joined_date TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS suppliers (
            supplier_id TEXT PRIMARY KEY,
            supplier_name TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS supplier_offers (
            supplier_id TEXT NOT NULL REFERENCES suppliers(supplier_id),
            product_id TEXT NOT NULL REFERENCES products(product_id),
            unit_cost TEXT NOT NULL,
            lead_time_days INTEGER NOT NULL,
            PRIMARY KEY (supplier_id, product_id)
        );

        CREATE TABLE IF NOT EXISTS inventory (
            sku TEXT PRIMARY KEY REFERENCES skus(sku),
            on_hand_qty INTEGER NOT NULL,
            reorder_point INTEGER NOT NULL,
            reorder_qty INTEGER NOT NULL
        );

        CREATE TABLE IF NOT EXISTS orders (
            order_id TEXT PRIMARY KEY,
            order_date TEXT NOT NULL,
            customer_id TEXT REFERENCES customers(customer_id),
            order_discount_pct TEXT NOT NULL,
            payment_method TEXT NOT NULL CHECK (payment_method IN ('cash', 'card'))
        );

        CREATE TABLE IF NOT EXISTS order_lines (
            order_id TEXT NOT NULL REFERENCES orders(order_id) ON DELETE CASCADE,
            line_no INTEGER NOT NULL,
            sku TEXT NOT NULL REFERENCES skus(sku),
            quantity INTEGER NOT NULL,
            unit_price TEXT NOT NULL,
            PRIMARY KEY (order_id, line_no)
        );

        CREATE TABLE IF NOT EXISTS returns (
            return_id TEXT PRIMARY KEY,
            return_date TEXT NOT NULL,
            order_id TEXT NOT NULL REFERENCES orders(order_id),
            sku TEXT NOT NULL REFERENCES skus(sku),
            quantity INTEGER NOT NULL,
            condition TEXT NOT NULL CHECK (condition IN ('good', 'damaged')),
            refund_amount TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS promotions (
            promo_id TEXT PRIMARY KEY,
            description TEXT NOT NULL,
            type TEXT NOT NULL CHECK (type IN ('percent_off')),
            value TEXT NOT NULL,
            scope_type TEXT NOT NULL CHECK (scope_type IN ('product', 'category')),
            scope_ref TEXT NOT NULL,
            start_date TEXT NOT NULL,
            end_date TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS purchase_orders (
            po_id TEXT PRIMARY KEY,
            supplier_id TEXT NOT NULL REFERENCES suppliers(supplier_id),
            order_date TEXT NOT NULL,
            status TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS purchase_order_lines (
            po_id TEXT NOT NULL REFERENCES purchase_orders(po_id) ON DELETE CASCADE,
            line_no INTEGER NOT NULL,
            sku TEXT NOT NULL REFERENCES skus(sku),
            product_id TEXT NOT NULL REFERENCES products(product_id),
            ordered_qty INTEGER NOT NULL,
            received_qty INTEGER NOT NULL DEFAULT 0,
            unit_cost TEXT NOT NULL,
            PRIMARY KEY (po_id, line_no)
        );

        CREATE TABLE IF NOT EXISTS purchase_receipts (
            receipt_id TEXT PRIMARY KEY,
            po_id TEXT NOT NULL REFERENCES purchase_orders(po_id),
            receipt_date TEXT NOT NULL,
            sku TEXT NOT NULL REFERENCES skus(sku),
            received_qty INTEGER NOT NULL
        );

        CREATE TABLE IF NOT EXISTS session_context (
            key TEXT PRIMARY KEY,
            value_json TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_skus_product_id ON skus(product_id);
        CREATE INDEX IF NOT EXISTS idx_orders_customer_id ON orders(customer_id);
        CREATE INDEX IF NOT EXISTS idx_order_lines_sku ON order_lines(sku);
        CREATE INDEX IF NOT EXISTS idx_returns_order_id ON returns(order_id);
        CREATE INDEX IF NOT EXISTS idx_purchase_order_lines_sku
            ON purchase_order_lines(sku);
        """
    )
    conn.commit()


def drop_schema(conn: sqlite3.Connection) -> None:
    """Drop project tables in dependency order."""
    with conn:
        conn.execute("PRAGMA foreign_keys = OFF")
        for table in TABLES:
            conn.execute(f"DROP TABLE IF EXISTS {table}")
        conn.execute("PRAGMA foreign_keys = ON")


def table_count(conn: sqlite3.Connection, table: str) -> int:
    if table not in TABLES:
        raise ValueError(f"Unknown table: {table}")
    return int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
