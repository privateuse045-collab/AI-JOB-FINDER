"""Isolated unit tests for Stage 3: endpoint protection & per-user data isolation."""

import os
import sys
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.database import Base, get_db
from app.main import app, limiter
from app.models import PracticeResult, UserProfile


class TestStage3OwnershipIsolation(unittest.TestCase):

    def setUp(self):
        self.env_patcher = patch.dict(
            os.environ,
            {"JWT_SECRET_KEY": "stage3-test-secret-key-at-least-32-chars"},
            clear=False,
        )
        self.env_patcher.start()
        limiter._storage.reset()

        self.engine = create_engine(
            "sqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(bind=self.engine)
        self.TestSessionLocal = sessionmaker(
            bind=self.engine, autoflush=False, autocommit=False
        )

        # Seed legacy user_id=NULL records (must never be exposed to any user)
        with self.TestSessionLocal() as db:
            db.add(
                UserProfile(
                    user_id=None,
                    name="Tahir",
                    preferred_role="BMS",
                    location="Mumbai",
                    experience="3-5 Years",
                    skills='["Access control", "SQL"]',
                    expected_salary="6LPA",
                )
            )
            db.add(
                PracticeResult(
                    user_id=None,
                    target_role="BMS",
                    topic="SQL",
                    difficulty="Beginner",
                    score=9.0,
                    user_answer="Legacy answer",
                )
            )
            db.commit()

        def override_get_db():
            db = self.TestSessionLocal()
            try:
                yield db
            finally:
                db.close()

        app.dependency_overrides[get_db] = override_get_db
        self.client = TestClient(app)

    def tearDown(self):
        app.dependency_overrides.clear()
        self.engine.dispose()
        self.env_patcher.stop()

    def _register_and_login(self, email: str, password: str = "StrongPass123!") -> str:
        csrf = self.client.get("/api/auth/csrf").json()["csrf_token"]
        res = self.client.post(
            "/api/auth/register",
            json={"email": email, "password": password},
            headers={"X-CSRF-Token": csrf},
        )
        self.assertEqual(res.status_code, 201)
        return self.client.cookies.get("csrf_token")

    def test_unauthenticated_requests_return_401(self):
        self.assertEqual(self.client.get("/api/profile").status_code, 401)
        self.assertEqual(
            self.client.post(
                "/api/profile",
                json={
                    "name": "X",
                    "skills": ["SQL"],
                    "experience": "1-2 Years",
                    "location": "Mumbai",
                    "preferred_role": "Dev",
                    "expected_salary": "6LPA",
                },
            ).status_code,
            401,
        )
        self.assertEqual(self.client.post("/api/jobs/match-profile").status_code, 401)
        self.assertEqual(
            self.client.post(
                "/api/practice/evaluate",
                json={
                    "target_role": "Dev",
                    "topic": "SQL",
                    "question": "Q?",
                    "user_answer": "A",
                    "difficulty": "Beginner",
                },
            ).status_code,
            401,
        )
        self.assertEqual(self.client.get("/api/progress").status_code, 401)
        self.assertEqual(self.client.get("/api/progress/analyze").status_code, 401)

    def test_profile_isolation_and_legacy_null_exclusion(self):
        # User A registers: should NOT see legacy Tahir profile (user_id=NULL)
        csrf_a = self._register_and_login("usera@example.com")
        res_a_empty = self.client.get("/api/profile")
        self.assertEqual(res_a_empty.status_code, 200)
        self.assertFalse(res_a_empty.json()["success"])

        # User A saves a profile
        save_a = self.client.post(
            "/api/profile",
            json={
                "name": "User A",
                "skills": ["Python"],
                "experience": "1-2 Years",
                "location": "Delhi",
                "preferred_role": "Backend",
                "expected_salary": "8LPA",
            },
            headers={"X-CSRF-Token": csrf_a},
        )
        self.assertEqual(save_a.status_code, 200)
        self.assertTrue(save_a.json()["success"])

        # Switch to User B: must NOT see User A's profile or legacy Tahir profile
        self.client.cookies.clear()
        self._register_and_login("userb@example.com")
        res_b = self.client.get("/api/profile")
        self.assertEqual(res_b.status_code, 200)
        self.assertFalse(res_b.json()["success"])

    def test_practice_and_progress_isolation(self):
        csrf_a = self._register_and_login("pa@example.com")

        # User A must not see legacy user_id=NULL practice_results
        prog_a0 = self.client.get("/api/progress").json()
        self.assertEqual(prog_a0["total_attempts"], 0)

        with patch("app.main.ask_gemini", return_value="Score: 8/10\nGood answer."):
            eval_res = self.client.post(
                "/api/practice/evaluate",
                json={
                    "target_role": "Backend",
                    "topic": "FastAPI",
                    "question": "What is FastAPI?",
                    "user_answer": "A Python web framework.",
                    "difficulty": "Beginner",
                },
                headers={"X-CSRF-Token": csrf_a},
            )
            self.assertEqual(eval_res.status_code, 200)
            self.assertTrue(eval_res.json()["success"])

        prog_a1 = self.client.get("/api/progress").json()
        self.assertEqual(prog_a1["total_attempts"], 1)

        # Switch to User B: must see 0 attempts and no progress analysis
        self.client.cookies.clear()
        self._register_and_login("pb@example.com")
        prog_b = self.client.get("/api/progress").json()
        self.assertEqual(prog_b["total_attempts"], 0)

        analyze_b = self.client.get("/api/progress/analyze").json()
        self.assertFalse(analyze_b["success"])

    def test_job_matching_isolation(self):
        csrf_a = self._register_and_login("jma@example.com")
        self.client.post(
            "/api/profile",
            json={
                "name": "User A",
                "skills": ["SQL"],
                "experience": "1-2 Years",
                "location": "Mumbai",
                "preferred_role": "BMS",
                "expected_salary": "6LPA",
            },
            headers={"X-CSRF-Token": csrf_a},
        )

        self.client.cookies.clear()
        csrf_b = self._register_and_login("jmb@example.com")
        self.client.post(
            "/api/profile",
            json={
                "name": "User B",
                "skills": ["PyTorch"],
                "experience": "3-5 Years",
                "location": "Bangalore",
                "preferred_role": "Data Scientist",
                "expected_salary": "18LPA",
            },
            headers={"X-CSRF-Token": csrf_b},
        )

        # Log back in as User A
        self.client.cookies.clear()
        csrf_login = self.client.get("/api/auth/csrf").json()["csrf_token"]
        self.client.post(
            "/api/auth/login",
            json={"email": "jma@example.com", "password": "StrongPass123!"},
            headers={"X-CSRF-Token": csrf_login},
        )
        csrf_a2 = self.client.cookies.get("csrf_token")

        with patch("app.main.search_jobs", return_value=[]) as mock_search, patch(
            "app.main.ask_gemini", return_value="AI summary"
        ):
            res = self.client.post(
                "/api/jobs/match-profile",
                headers={"X-CSRF-Token": csrf_a2},
            )
            self.assertEqual(res.status_code, 200)
            mock_search.assert_called_once_with("BMS", "Mumbai")

    def test_progress_analysis_isolation(self):
        csrf_a = self._register_and_login("paa@example.com")
        with patch("app.main.ask_gemini", return_value="Score: 8/10\nGood."):
            self.client.post(
                "/api/practice/evaluate",
                json={
                    "target_role": "Backend",
                    "topic": "FastAPI",
                    "question": "Q?",
                    "user_answer": "A",
                    "difficulty": "Beginner",
                },
                headers={"X-CSRF-Token": csrf_a},
            )

        self.client.cookies.clear()
        csrf_b = self._register_and_login("pab@example.com")
        with patch("app.main.ask_gemini", return_value="Score: 9/10\nGreat."):
            self.client.post(
                "/api/practice/evaluate",
                json={
                    "target_role": "DevOps",
                    "topic": "Kubernetes",
                    "question": "Q?",
                    "user_answer": "B",
                    "difficulty": "Intermediate",
                },
                headers={"X-CSRF-Token": csrf_b},
            )

        # Log back in as User A and check AI prompt
        self.client.cookies.clear()
        csrf_login = self.client.get("/api/auth/csrf").json()["csrf_token"]
        self.client.post(
            "/api/auth/login",
            json={"email": "paa@example.com", "password": "StrongPass123!"},
            headers={"X-CSRF-Token": csrf_login},
        )

        with patch("app.main.ask_gemini", return_value="Analysis for A") as mock_ai:
            res = self.client.get("/api/progress/analyze")
            self.assertEqual(res.status_code, 200)
            self.assertTrue(res.json()["success"])
            prompt_sent = mock_ai.call_args[0][0]
            self.assertIn("FastAPI", prompt_sent)
            self.assertNotIn("Kubernetes", prompt_sent)
            self.assertNotIn("SQL", prompt_sent)


if __name__ == "__main__":
    unittest.main()
