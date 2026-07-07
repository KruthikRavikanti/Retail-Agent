"""Load the assignment CSV files into SQLite."""

from __future__ import annotations

import csv
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
import sqlite3
from typing import Iterable

from .db import create_schema


CSV_FILES = (
    "products.csv",
    "customers.csv",
    "suppliers.csv",
    "supplier_catalog.csv",
    "inventory.csv",
    "orders.csv",
    "order_lines.csv",
    "returns.csv",
    "promotions.csv",
)

MONEY_QUANT = Decimal("0.01")


def load_seed_data(
    conn: sqlite3.Connection, data_dir: str | Path, *, reset: bool = False
) -> None:
    """Create schema and load all seed CSVs.

    When ``reset`` is true, existing project tables are dropped before loading.
    Without reset, inserts use primary keys and therefore fail on duplicates,
    making accidental double-loads visible.
    """
    data_path = Path(data_dir)
    _require_csvs(data_path)
    create_schema(conn, reset=reset)

    with conn:
        _load_products_and_skus(conn, data_path / "products.csv")
        _load_customers(conn, data_path / "customers.csv")
        _load_suppliers(conn, data_path / "suppliers.csv")
        _load_supplier_offers(conn, data_path / "supplier_catalog.csv")
        _load_inventory(conn, data_path / "inventory.csv")
        _load_orders(conn, data_path / "orders.csv")
        _load_order_lines(conn, data_path / "order_lines.csv")
        _load_returns(conn, data_path / "returns.csv")
        _load_promotions(conn, data_path / "promotions.csv")


def _require_csvs(data_path: Path) -> None:
    missing = [name for name in CSV_FILES if not (data_path / name).is_file()]
    if missing:
        joined = ", ".join(missing)
        raise FileNotFoundError(f"Missing required CSV file(s): {joined}")


def _rows(path: Path) -> Iterable[dict[str, str | None]]:
    with path.open(newline="", encoding="utf-8") as csv_file:
        reader = csv.DictReader(csv_file)
        for row in reader:
            yield {key: _blank_to_none(value) for key, value in row.items()}


def _blank_to_none(value: str | None) -> str | None:
    if value is None:
        return None
    stripped = value.strip()
    return stripped if stripped else None


def _money(value: str | None) -> str:
    if value is None:
        raise ValueError("Money field cannot be blank")
    return str(Decimal(value).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP))


def _pct(value: str | None) -> str:
    if value is None:
        raise ValueError("Percent field cannot be blank")
    return str(Decimal(value))


def _int(value: str | None) -> int:
    if value is None:
        raise ValueError("Integer field cannot be blank")
    return int(value)


def _load_products_and_skus(conn: sqlite3.Connection, path: Path) -> None:
    seen_products: set[str] = set()
    for row in _rows(path):
        product_id = _required(row, "product_id")
        if product_id not in seen_products:
            conn.execute(
                """
                INSERT INTO products (product_id, product_name, category)
                VALUES (?, ?, ?)
                """,
                (
                    product_id,
                    _required(row, "product_name"),
                    _required(row, "category"),
                ),
            )
            seen_products.add(product_id)
        conn.execute(
            """
            INSERT INTO skus (sku, product_id, color, size, retail_price)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                _required(row, "sku"),
                product_id,
                row["color"],
                row["size"],
                _money(row["retail_price"]),
            ),
        )


def _load_customers(conn: sqlite3.Connection, path: Path) -> None:
    for row in _rows(path):
        conn.execute(
            """
            INSERT INTO customers (customer_id, name, email, joined_date)
            VALUES (?, ?, ?, ?)
            """,
            (
                _required(row, "customer_id"),
                _required(row, "name"),
                _required(row, "email"),
                _required(row, "joined_date"),
            ),
        )


def _load_suppliers(conn: sqlite3.Connection, path: Path) -> None:
    for row in _rows(path):
        conn.execute(
            "INSERT INTO suppliers (supplier_id, supplier_name) VALUES (?, ?)",
            (_required(row, "supplier_id"), _required(row, "supplier_name")),
        )


def _load_supplier_offers(conn: sqlite3.Connection, path: Path) -> None:
    for row in _rows(path):
        conn.execute(
            """
            INSERT INTO supplier_offers
                (supplier_id, product_id, unit_cost, lead_time_days)
            VALUES (?, ?, ?, ?)
            """,
            (
                _required(row, "supplier_id"),
                _required(row, "product_id"),
                _money(row["unit_cost"]),
                _int(row["lead_time_days"]),
            ),
        )


def _load_inventory(conn: sqlite3.Connection, path: Path) -> None:
    for row in _rows(path):
        conn.execute(
            """
            INSERT INTO inventory
                (sku, on_hand_qty, reorder_point, reorder_qty)
            VALUES (?, ?, ?, ?)
            """,
            (
                _required(row, "sku"),
                _int(row["on_hand_qty"]),
                _int(row["reorder_point"]),
                _int(row["reorder_qty"]),
            ),
        )


def _load_orders(conn: sqlite3.Connection, path: Path) -> None:
    for row in _rows(path):
        conn.execute(
            """
            INSERT INTO orders
                (order_id, order_date, customer_id, order_discount_pct,
                 payment_method)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                _required(row, "order_id"),
                _required(row, "order_date"),
                row["customer_id"],
                _pct(row["order_discount_pct"]),
                _required(row, "payment_method"),
            ),
        )


def _load_order_lines(conn: sqlite3.Connection, path: Path) -> None:
    for row in _rows(path):
        conn.execute(
            """
            INSERT INTO order_lines
                (order_id, line_no, sku, quantity, unit_price)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                _required(row, "order_id"),
                _int(row["line_no"]),
                _required(row, "sku"),
                _int(row["quantity"]),
                _money(row["unit_price"]),
            ),
        )


def _load_returns(conn: sqlite3.Connection, path: Path) -> None:
    for row in _rows(path):
        conn.execute(
            """
            INSERT INTO returns
                (return_id, return_date, order_id, sku, quantity, condition,
                 refund_amount)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                _required(row, "return_id"),
                _required(row, "return_date"),
                _required(row, "order_id"),
                _required(row, "sku"),
                _int(row["quantity"]),
                _required(row, "condition"),
                _money(row["refund_amount"]),
            ),
        )


def _load_promotions(conn: sqlite3.Connection, path: Path) -> None:
    for row in _rows(path):
        conn.execute(
            """
            INSERT INTO promotions
                (promo_id, description, type, value, scope_type, scope_ref,
                 start_date, end_date)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                _required(row, "promo_id"),
                _required(row, "description"),
                _required(row, "type"),
                _pct(row["value"]),
                _required(row, "scope_type"),
                _required(row, "scope_ref"),
                _required(row, "start_date"),
                _required(row, "end_date"),
            ),
        )


def _required(row: dict[str, str | None], key: str) -> str:
    value = row[key]
    if value is None:
        raise ValueError(f"Required field {key!r} is blank")
    return value
