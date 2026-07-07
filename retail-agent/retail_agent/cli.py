"""Command-line entry point for the retail store agent."""

from __future__ import annotations

import argparse
from pathlib import Path
import sqlite3

from .agent import RetailAgent
from .db import TABLES, connect, create_schema
from .seed import load_seed_data


HEALTH_TABLES = (
    "products",
    "skus",
    "customers",
    "inventory",
    "orders",
    "order_lines",
    "returns",
    "promotions",
)


def main() -> None:
    args = parse_args()
    db_path = Path(args.db)
    data_path = Path(args.data)

    conn = connect(db_path)
    try:
        if args.reset:
            load_seed_data(conn, data_path, reset=True)
            print(f"Database reset and loaded from {data_path}")
        else:
            create_schema(conn)
            if _needs_seed(conn):
                load_seed_data(conn, data_path)
                print(f"Database initialized from {data_path}")

        run_repl(conn)
    finally:
        conn.close()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Retail store agent CLI")
    parser.add_argument(
        "--data",
        default="./data",
        help="Directory containing the assignment CSV files",
    )
    parser.add_argument(
        "--db",
        default="./store.db",
        help="SQLite database path",
    )
    parser.add_argument(
        "--reset",
        action="store_true",
        help="Drop and reload the database from CSV before starting",
    )
    return parser.parse_args()


def run_repl(conn: sqlite3.Connection) -> None:
    agent = RetailAgent(conn)
    print("Retail agent ready. Type 'health check', 'help', or 'exit'.")

    while True:
        try:
            user_text = input("> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break

        if not user_text:
            continue

        normalized = user_text.casefold()

        if normalized in {"exit", "quit"}:
            print("Goodbye.")
            break
        if normalized in {"help", "?"}:
            response = "Available commands: health check, exit, quit."
        elif normalized in {"health", "health check"}:
            response = format_health_check(conn)
        else:
            response = agent.handle(user_text)

        print(response)


def format_health_check(conn: sqlite3.Connection) -> str:
    lines = ["Health check:"]
    for table in HEALTH_TABLES:
        count = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        lines.append(f"- {table}: {count}")
    return "\n".join(lines)


def _needs_seed(conn: sqlite3.Connection) -> bool:
    rows = conn.execute(
        """
        SELECT name
        FROM sqlite_master
        WHERE type = 'table'
          AND name IN ({})
        """.format(",".join("?" for _ in TABLES)),
        TABLES,
    ).fetchall()
    if len(rows) < len(TABLES):
        return True
    product_count = conn.execute("SELECT COUNT(*) FROM products").fetchone()[0]
    return product_count == 0


if __name__ == "__main__":
    main()
