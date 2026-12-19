"""Isolated unit tests for Stage 6A: authentication rate limiting."""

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


class TestStage6ARateLimiting(unittest.TestCase):

    def setUp(self):
        self.env_patcher = patch.dict(
            os.environ,
            {"JWT_SECRET_KEY": "stage6a-test-secret-key-at-least-32-chars"},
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

        def override_get_db():
            db = self.TestSessionLocal()
            try:
                yield db
            finally:
                db.close()

        app.dependency_overrides[get_db] = override_get_db
        self.client = TestClient(app)

    def tearDown(self):
        limiter._storage.reset()
        app.dependency_overrides.clear()
        self.engine.dispose()
        self.env_patcher.stop()

    def _get_csrf(self) -> str:
        res = self.client.get("/api/auth/csrf")
        self.assertEqual(res.status_code, 200)
        return res.json()["csrf_token"]

    def test_register_rate_limit_enforced_at_5_per_minute(self):
        csrf = self._get_csrf()
        for i in range(5):
            res = self.client.post(
                "/api/auth/register",
                json={"email": f"rl{i}@example.com", "password": "StrongPassword123!"},
                headers={"X-CSRF-Token": csrf},
            )
            self.assertEqual(res.status_code, 201)
            csrf = self.client.cookies.get("csrf_token") or csrf

        res_6 = self.client.post(
            "/api/auth/register",
            json={"email": "rl5@example.com", "password": "StrongPassword123!"},
            headers={"X-CSRF-Token": csrf},
        )
        self.assertEqual(res_6.status_code, 429)

    def test_login_rate_limit_enforced_at_5_per_minute(self):
        csrf = self._get_csrf()
        for _ in range(5):
            res = self.client.post(
                "/api/auth/login",
                json={"email": "nobody@example.com", "password": "WrongPassword123!"},
                headers={"X-CSRF-Token": csrf},
            )
            self.assertEqual(res.status_code, 401)

        res_6 = self.client.post(
            "/api/auth/login",
            json={"email": "nobody@example.com", "password": "WrongPassword123!"},
            headers={"X-CSRF-Token": csrf},
        )
        self.assertEqual(res_6.status_code, 429)


if __name__ == "__main__":
    unittest.main()
