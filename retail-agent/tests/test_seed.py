from __future__ import annotations

import sqlite3
import tempfile
from pathlib import Path
import unittest

from retail_agent.cli import format_health_check
from retail_agent.db import connect
from retail_agent.seed import load_seed_data


PROJECT_ROOT = Path(__file__).resolve().parents[1]


class SeedTests(unittest.TestCase):
    def test_seed_loads_expected_counts(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "store.db"
            conn = connect(db_path)
            try:
                load_seed_data(conn, PROJECT_ROOT / "data", reset=True)
                self.assertIn("- products: 5", format_health_check(conn))
                self.assertIn("- skus: 13", format_health_check(conn))
                self.assertIn("- customers: 4", format_health_check(conn))
            finally:
                conn.close()


if __name__ == "__main__":
    unittest.main()
