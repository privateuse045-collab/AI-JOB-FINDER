import os
import sys
import unittest

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

# Ensure backend root is on sys.path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.database import Base
from app.main import get_progress
from app.models import PracticeResult, User


class TestProgressEndpoint(unittest.TestCase):

    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(bind=self.engine)
        self.TestSessionLocal = sessionmaker(
            bind=self.engine, autoflush=False, autocommit=False
        )
        with self.TestSessionLocal() as db:
            user = User(email="progress@example.com", hashed_password="x", is_active=True)
            db.add(user)
            db.commit()
            db.refresh(user)
            self.test_user = user

    def tearDown(self):
        self.engine.dispose()

    def _seed_records(self, records):
        with self.TestSessionLocal() as db:
            for target_role, topic, difficulty, score, user_answer in records:
                db.add(
                    PracticeResult(
                        user_id=self.test_user.id,
                        target_role=target_role,
                        topic=topic,
                        difficulty=difficulty,
                        score=score,
                        user_answer=user_answer,
                    )
                )
            db.commit()

    def _call_get_progress(self):
        with self.TestSessionLocal() as db:
            return get_progress(current_user=self.test_user, db=db)

    def test_get_progress_empty_table(self):
        """When practice_results is empty, total_attempts=0, avg=0.0, best=0.0, history=[], skills_summary=[]"""
        res = self._call_get_progress()

        self.assertTrue(res["success"])
        self.assertEqual(res["total_attempts"], 0)
        self.assertEqual(res["average_score"], 0.0)
        self.assertEqual(res["best_score"], 0.0)
        self.assertEqual(res["history"], [])
        self.assertEqual(res["skills_summary"], [])

    def test_get_progress_single_topic_multiple_attempts(self):
        """Single topic evaluated multiple times calculates correct attempts, average, and best score"""
        self._seed_records([
            ("Python Developer", "FastAPI", "Beginner", 7.0, "Answer 1"),
            ("Python Developer", "FastAPI", "Intermediate", 9.0, "Answer 2"),
        ])

        res = self._call_get_progress()

        self.assertTrue(res["success"])
        self.assertEqual(len(res["skills_summary"]), 1)
        skill = res["skills_summary"][0]
        self.assertEqual(skill["topic"], "FastAPI")
        self.assertEqual(skill["attempts"], 2)
        self.assertEqual(skill["average_score"], 8.0)
        self.assertEqual(skill["best_score"], 9.0)

    def test_get_progress_multiple_distinct_topics(self):
        """Multiple distinct topics are grouped separately with accurate stats"""
        self._seed_records([
            ("Python Developer", "Python", "Beginner", 10.0, "Ans 1"),
            ("Python Developer", "FastAPI", "Beginner", 8.0, "Ans 2"),
            ("Python Developer", "SQL", "Intermediate", 6.0, "Ans 3"),
            ("Python Developer", "FastAPI", "Advanced", 10.0, "Ans 4"),
        ])

        res = self._call_get_progress()

        self.assertTrue(res["success"])
        self.assertEqual(len(res["skills_summary"]), 3)

        fastapi = next(s for s in res["skills_summary"] if s["topic"] == "FastAPI")
        self.assertEqual(fastapi["attempts"], 2)
        self.assertEqual(fastapi["average_score"], 9.0)
        self.assertEqual(fastapi["best_score"], 10.0)

        python = next(s for s in res["skills_summary"] if s["topic"] == "Python")
        self.assertEqual(python["attempts"], 1)
        self.assertEqual(python["average_score"], 10.0)
        self.assertEqual(python["best_score"], 10.0)

        sql = next(s for s in res["skills_summary"] if s["topic"] == "SQL")
        self.assertEqual(sql["attempts"], 1)
        self.assertEqual(sql["average_score"], 6.0)
        self.assertEqual(sql["best_score"], 6.0)

    def test_get_progress_case_and_whitespace_normalization(self):
        """Case variations and leading/trailing whitespace are grouped into one topic, while distinct topics remain separate"""
        self._seed_records([
            ("Backend", " FastAPI ", "Beginner", 8.0, "Ans 1"),
            ("Backend", "fastapi", "Beginner", 10.0, "Ans 2"),
            ("Backend", "SQL", "Beginner", 7.0, "Ans 3"),
            ("Backend", "NoSQL", "Beginner", 9.0, "Ans 4"),
        ])

        res = self._call_get_progress()

        self.assertTrue(res["success"])
        self.assertEqual(len(res["skills_summary"]), 3)

        topics = {s["topic"].lower(): s for s in res["skills_summary"]}
        self.assertIn("fastapi", topics)
        self.assertEqual(topics["fastapi"]["attempts"], 2)
        self.assertEqual(topics["fastapi"]["average_score"], 9.0)
        self.assertEqual(topics["fastapi"]["best_score"], 10.0)
        self.assertEqual(topics["fastapi"]["topic"], "FastAPI")

        self.assertIn("sql", topics)
        self.assertIn("nosql", topics)
        self.assertEqual(topics["sql"]["attempts"], 1)
        self.assertEqual(topics["nosql"]["attempts"], 1)

    def test_get_progress_backward_compatibility(self):
        """Verifies that all legacy keys (total_attempts, average_score, best_score, history) remain intact and accurate"""
        self._seed_records([
            ("Dev", "Docker", "Beginner", 8.0, "Ans 1"),
            ("Dev", "Docker", "Intermediate", 6.0, "Ans 2"),
        ])

        res = self._call_get_progress()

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
