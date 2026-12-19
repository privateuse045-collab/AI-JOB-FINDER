"""Isolated unit tests for Stage 2 authentication endpoints."""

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


class TestStage2AuthEndpoints(unittest.TestCase):

    def setUp(self):
        self.env_patcher = patch.dict(
            os.environ,
            {"JWT_SECRET_KEY": "stage2-test-secret-key-at-least-32-chars"},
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
        app.dependency_overrides.clear()
        self.engine.dispose()
        self.env_patcher.stop()

    def _get_csrf(self) -> str:
        res = self.client.get("/api/auth/csrf")
        self.assertEqual(res.status_code, 200)
        token = res.json()["csrf_token"]
        self.assertTrue(token)
        return token

    def test_register_success_and_email_normalization(self):
        csrf = self._get_csrf()
        res = self.client.post(
            "/api/auth/register",
            json={"email": "  User@Example.COM  ", "password": "StrongPassword123!"},
            headers={"X-CSRF-Token": csrf},
        )
        self.assertEqual(res.status_code, 201)
        data = res.json()
        self.assertTrue(data["success"])
        self.assertEqual(data["user"]["email"], "user@example.com")
        self.assertNotIn("hashed_password", data["user"])
        self.assertIn("access_token", self.client.cookies)

    def test_register_duplicate_email_returns_409(self):
        csrf = self._get_csrf()
        self.client.post(
            "/api/auth/register",
            json={"email": "dup@example.com", "password": "StrongPassword123!"},
            headers={"X-CSRF-Token": csrf},
        )
        csrf2 = self._get_csrf()
        res = self.client.post(
            "/api/auth/register",
            json={"email": "DUP@example.com", "password": "StrongPassword123!"},
            headers={"X-CSRF-Token": csrf2},
        )
        self.assertEqual(res.status_code, 409)

    def test_register_weak_password_rejected(self):
        csrf = self._get_csrf()
        res = self.client.post(
            "/api/auth/register",
            json={"email": "weak@example.com", "password": "short"},
            headers={"X-CSRF-Token": csrf},
        )
        self.assertEqual(res.status_code, 400)

    def test_login_success_and_invalid_credentials(self):
        csrf = self._get_csrf()
        self.client.post(
            "/api/auth/register",
            json={"email": "login@example.com", "password": "StrongPassword123!"},
            headers={"X-CSRF-Token": csrf},
        )
        self.client.cookies.clear()

        csrf_login = self._get_csrf()
        bad_res = self.client.post(
            "/api/auth/login",
            json={"email": "login@example.com", "password": "WrongPassword!"},
            headers={"X-CSRF-Token": csrf_login},
        )
        self.assertEqual(bad_res.status_code, 401)
        self.assertEqual(bad_res.json()["detail"], "Invalid email or password")

        good_res = self.client.post(
            "/api/auth/login",
            json={"email": "LOGIN@example.com", "password": "StrongPassword123!"},
            headers={"X-CSRF-Token": csrf_login},
        )
        self.assertEqual(good_res.status_code, 200)
        self.assertTrue(good_res.json()["success"])
        self.assertNotIn("hashed_password", good_res.json()["user"])
        self.assertIn("access_token", self.client.cookies)

    def test_csrf_missing_or_incorrect_rejected(self):
        res_missing = self.client.post(
            "/api/auth/login",
            json={"email": "a@b.com", "password": "StrongPassword123!"},
        )
        self.assertEqual(res_missing.status_code, 403)

        self._get_csrf()
        res_wrong = self.client.post(
            "/api/auth/login",
            json={"email": "a@b.com", "password": "StrongPassword123!"},
            headers={"X-CSRF-Token": "wrong-csrf-token"},
        )
        self.assertEqual(res_wrong.status_code, 403)

    def test_me_and_logout(self):
        unauth = self.client.get("/api/auth/me")
        self.assertEqual(unauth.status_code, 401)

        csrf = self._get_csrf()
        self.client.post(
            "/api/auth/register",
            json={"email": "me@example.com", "password": "StrongPassword123!"},
            headers={"X-CSRF-Token": csrf},
        )

        me_res = self.client.get("/api/auth/me")
        self.assertEqual(me_res.status_code, 200)
        me_data = me_res.json()
        self.assertEqual(me_data["email"], "me@example.com")
        self.assertNotIn("hashed_password", me_data)

        csrf_logout = self.client.cookies.get("csrf_token")
        logout_res = self.client.post(
            "/api/auth/logout",
            headers={"X-CSRF-Token": csrf_logout},
        )
        self.assertEqual(logout_res.status_code, 200)

        me_after = self.client.get("/api/auth/me")
        self.assertEqual(me_after.status_code, 401)


if __name__ == "__main__":
    unittest.main()
