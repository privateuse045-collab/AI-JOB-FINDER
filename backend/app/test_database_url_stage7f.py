"""Isolated unit tests for Stage 7F: DATABASE_URL normalization."""

import os
import sys
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.database import normalize_database_url


class TestStage7FDatabaseUrlNormalization(unittest.TestCase):

    def test_postgres_scheme_normalized(self):
        self.assertEqual(
            normalize_database_url("postgres://user:pass@host:5432/db"),
            "postgresql+psycopg://user:pass@host:5432/db",
        )

    def test_postgresql_scheme_normalized(self):
        self.assertEqual(
            normalize_database_url("postgresql://user:pass@host:5432/db"),
            "postgresql+psycopg://user:pass@host:5432/db",
        )

    def test_postgresql_psycopg_unchanged(self):
        url = "postgresql+psycopg://user:pass@host:5432/db"
        self.assertEqual(normalize_database_url(url), url)

    def test_sqlite_unchanged(self):
        url = "sqlite:///./ai_job_finder_sqlalchemy.db"
        self.assertEqual(normalize_database_url(url), url)


if __name__ == "__main__":
    unittest.main()
