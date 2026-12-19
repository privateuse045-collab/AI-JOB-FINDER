"""Isolated unit tests for Stage 1 authentication & security foundation."""

import os
import sys
import unittest
from unittest.mock import patch

from fastapi import HTTPException, Response
from starlette.requests import Request

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import app.auth as auth


def _make_request(cookies: dict | None = None, headers: dict | None = None) -> Request:
    raw_headers = []
    if cookies:
        cookie_str = "; ".join(f"{k}={v}" for k, v in cookies.items())
        raw_headers.append((b"cookie", cookie_str.encode("latin-1")))
    if headers:
        for k, v in headers.items():
            raw_headers.append((k.lower().encode("latin-1"), v.encode("latin-1")))
    scope = {
        "type": "http",
        "method": "POST",
        "path": "/api/test",
        "headers": raw_headers,
    }
    return Request(scope)


class TestStage1AuthSecurity(unittest.TestCase):

    def test_missing_jwt_secret_raises(self):
        with patch.dict(os.environ, {"JWT_SECRET_KEY": ""}, clear=False):
            with self.assertRaises(RuntimeError):
                auth.validate_jwt_secret()

    def test_weak_jwt_secret_raises(self):
        with patch.dict(os.environ, {"JWT_SECRET_KEY": "too-short-secret"}, clear=False):
            with self.assertRaises(RuntimeError):
                auth.validate_jwt_secret()

    def test_valid_jwt_secret_succeeds(self):
        strong_secret = "a" * 32
        with patch.dict(os.environ, {"JWT_SECRET_KEY": strong_secret}, clear=False):
            self.assertEqual(auth.validate_jwt_secret(), strong_secret)
            token = auth.create_access_token(user_id=7, email="user@example.com")
            payload = auth.decode_access_token(token)
            self.assertEqual(payload["sub"], "7")
            self.assertEqual(payload["email"], "user@example.com")

    def test_csrf_missing_raises_403(self):
        req = _make_request()
        with self.assertRaises(HTTPException) as ctx:
            auth.verify_csrf(req)
        self.assertEqual(ctx.exception.status_code, 403)

    def test_csrf_mismatch_raises_403(self):
        req = _make_request(
            cookies={auth.CSRF_COOKIE_NAME: "token-a"},
            headers={auth.CSRF_HEADER_NAME: "token-b"},
        )
        with self.assertRaises(HTTPException) as ctx:
            auth.verify_csrf(req)
        self.assertEqual(ctx.exception.status_code, 403)

    def test_csrf_valid_passes(self):
        req = _make_request(
            cookies={auth.CSRF_COOKIE_NAME: "matching-csrf-token"},
            headers={auth.CSRF_HEADER_NAME: "matching-csrf-token"},
        )
        auth.verify_csrf(req)

    def test_cookie_settings_dev_and_prod(self):
        resp_dev = Response()
        with patch.object(auth, "COOKIE_SECURE", False), patch.object(auth, "COOKIE_SAMESITE", "lax"):
            auth.set_auth_cookies(resp_dev, "jwt-val", "csrf-val")
        set_cookies_dev = resp_dev.headers.getlist("set-cookie")
        self.assertEqual(len(set_cookies_dev), 2)
        self.assertIn("HttpOnly", set_cookies_dev[0])
        self.assertIn("SameSite=lax", set_cookies_dev[0])
        self.assertNotIn("Secure", set_cookies_dev[0])

        resp_prod = Response()
        with patch.object(auth, "COOKIE_SECURE", True), patch.object(auth, "COOKIE_SAMESITE", "lax"):
            auth.set_auth_cookies(resp_prod, "jwt-val", "csrf-val")
        set_cookies_prod = resp_prod.headers.getlist("set-cookie")
        self.assertIn("HttpOnly", set_cookies_prod[0])
        self.assertIn("Secure", set_cookies_prod[0])
        self.assertIn("SameSite=lax", set_cookies_prod[0])


if __name__ == "__main__":
    unittest.main()
