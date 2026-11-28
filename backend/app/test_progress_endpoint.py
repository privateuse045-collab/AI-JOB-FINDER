import os
import sys
import sqlite3
import unittest
from unittest.mock import patch

# Ensure backend root is on sys.path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.main import get_progress


class TestProgressEndpoint(unittest.TestCase):

    def setUp(self):
        # Create an in-memory SQLite database mimicking practice_results schema
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.cursor = self.conn.cursor()
        self.cursor.execute("""
            CREATE TABLE practice_results (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                target_role TEXT NOT NULL,
                topic TEXT NOT NULL,
                difficulty TEXT NOT NULL,
                score REAL NOT NULL,
                user_answer TEXT NOT NULL
            )
        """)
        self.conn.commit()

    def tearDown(self):
        self.conn.close()

    def test_get_progress_empty_table(self):
        """When practice_results is empty, total_attempts=0, avg=0.0, best=0.0, history=[], skills_summary=[]"""
        with patch("app.main.get_db_connection", return_value=self.conn):
            res = get_progress()

            self.assertTrue(res["success"])
            self.assertEqual(res["total_attempts"], 0)
            self.assertEqual(res["average_score"], 0.0)
            self.assertEqual(res["best_score"], 0.0)
            self.assertEqual(res["history"], [])
            self.assertEqual(res["skills_summary"], [])

    def test_get_progress_single_topic_multiple_attempts(self):
        """Single topic evaluated multiple times calculates correct attempts, average, and best score"""
        records = [
            ("Python Developer", "FastAPI", "Beginner", 7.0, "Answer 1"),
            ("Python Developer", "FastAPI", "Intermediate", 9.0, "Answer 2"),
        ]
        self.cursor.executemany("""
            INSERT INTO practice_results (target_role, topic, difficulty, score, user_answer)
            VALUES (?, ?, ?, ?, ?)
        """, records)
        self.conn.commit()

        with patch("app.main.get_db_connection", return_value=self.conn):
            res = get_progress()

            self.assertTrue(res["success"])
            self.assertEqual(len(res["skills_summary"]), 1)
            skill = res["skills_summary"][0]
            self.assertEqual(skill["topic"], "FastAPI")
            self.assertEqual(skill["attempts"], 2)
            self.assertEqual(skill["average_score"], 8.0)
            self.assertEqual(skill["best_score"], 9.0)

    def test_get_progress_multiple_distinct_topics(self):
        """Multiple distinct topics are grouped separately with accurate stats"""
        records = [
            ("Python Developer", "Python", "Beginner", 10.0, "Ans 1"),
            ("Python Developer", "FastAPI", "Beginner", 8.0, "Ans 2"),
            ("Python Developer", "SQL", "Intermediate", 6.0, "Ans 3"),
            ("Python Developer", "FastAPI", "Advanced", 10.0, "Ans 4"),
        ]
        self.cursor.executemany("""
            INSERT INTO practice_results (target_role, topic, difficulty, score, user_answer)
            VALUES (?, ?, ?, ?, ?)
        """, records)
        self.conn.commit()

        with patch("app.main.get_db_connection", return_value=self.conn):
            res = get_progress()

            self.assertTrue(res["success"])
            self.assertEqual(len(res["skills_summary"]), 3)

            # FastAPI has 2 attempts, should be first
            fastapi = next(s for s in res["skills_summary"] if s["topic"] == "FastAPI")
            self.assertEqual(fastapi["attempts"], 2)
            self.assertEqual(fastapi["average_score"], 9.0)
            self.assertEqual(fastapi["best_score"], 10.0)

            # Python has 1 attempt
            python = next(s for s in res["skills_summary"] if s["topic"] == "Python")
            self.assertEqual(python["attempts"], 1)
            self.assertEqual(python["average_score"], 10.0)
            self.assertEqual(python["best_score"], 10.0)

            # SQL has 1 attempt
            sql = next(s for s in res["skills_summary"] if s["topic"] == "SQL")
            self.assertEqual(sql["attempts"], 1)
            self.assertEqual(sql["average_score"], 6.0)
            self.assertEqual(sql["best_score"], 6.0)

    def test_get_progress_case_and_whitespace_normalization(self):
        """Case variations and leading/trailing whitespace are grouped into one topic, while distinct topics remain separate"""
        records = [
            ("Backend", " FastAPI ", "Beginner", 8.0, "Ans 1"),
            ("Backend", "fastapi", "Beginner", 10.0, "Ans 2"),
            ("Backend", "SQL", "Beginner", 7.0, "Ans 3"),
            ("Backend", "NoSQL", "Beginner", 9.0, "Ans 4"),  # Distinct topic, must NOT be merged with SQL
        ]
        self.cursor.executemany("""
            INSERT INTO practice_results (target_role, topic, difficulty, score, user_answer)
            VALUES (?, ?, ?, ?, ?)
        """, records)
        self.conn.commit()

        with patch("app.main.get_db_connection", return_value=self.conn):
            res = get_progress()

            self.assertTrue(res["success"])
            # Should produce 3 topics: FastAPI, SQL, NoSQL
            self.assertEqual(len(res["skills_summary"]), 3)

            topics = {s["topic"].lower(): s for s in res["skills_summary"]}
            self.assertIn("fastapi", topics)
            self.assertEqual(topics["fastapi"]["attempts"], 2)
            self.assertEqual(topics["fastapi"]["average_score"], 9.0)
            self.assertEqual(topics["fastapi"]["best_score"], 10.0)
            # Deterministic display casing preserves earliest casing
            self.assertEqual(topics["fastapi"]["topic"], "FastAPI")

            # SQL and NoSQL must remain separate
            self.assertIn("sql", topics)
            self.assertIn("nosql", topics)
            self.assertEqual(topics["sql"]["attempts"], 1)
            self.assertEqual(topics["nosql"]["attempts"], 1)

    def test_get_progress_backward_compatibility(self):
        """Verifies that all legacy keys (total_attempts, average_score, best_score, history) remain intact and accurate"""
        records = [
            ("Dev", "Docker", "Beginner", 8.0, "Ans 1"),
            ("Dev", "Docker", "Intermediate", 6.0, "Ans 2"),
        ]
        self.cursor.executemany("""
            INSERT INTO practice_results (target_role, topic, difficulty, score, user_answer)
            VALUES (?, ?, ?, ?, ?)
        """, records)
        self.conn.commit()

        with patch("app.main.get_db_connection", return_value=self.conn):
            res = get_progress()

            self.assertIn("success", res)
            self.assertIn("total_attempts", res)
            self.assertIn("average_score", res)
            self.assertIn("best_score", res)
            self.assertIn("history", res)
            self.assertIn("skills_summary", res)

            self.assertEqual(res["total_attempts"], 2)
            self.assertEqual(res["average_score"], 7.0)
            self.assertEqual(res["best_score"], 8.0)
            self.assertEqual(len(res["history"]), 2)
            self.assertEqual(len(res["skills_summary"]), 1)


if __name__ == "__main__":
    unittest.main()
