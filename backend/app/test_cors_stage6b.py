"""Isolated unit tests for Stage 6B: environment-driven CORS configuration."""

import os
import sys
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.main import app, get_cors_origins


class TestStage6BCORS(unittest.TestCase):

    def test_default_localhost_origin(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("CORS_ORIGINS", None)
            self.assertEqual(get_cors_origins(), ["http://localhost:5173"])

    def test_single_production_origin(self):
        with patch.dict(os.environ, {"CORS_ORIGINS": "https://aijobfinder.example.com"}):
            self.assertEqual(get_cors_origins(), ["https://aijobfinder.example.com"])

    def test_multiple_comma_separated_origins_and_whitespace(self):
        with patch.dict(
            os.environ,
            {"CORS_ORIGINS": " https://app.example.com , , http://localhost:5173 , "},
        ):
            self.assertEqual(
                get_cors_origins(),
                ["https://app.example.com", "http://localhost:5173"],
            )

    def test_empty_configuration_falls_back_to_localhost(self):
        with patch.dict(os.environ, {"CORS_ORIGINS": "   ,  "}):
            self.assertEqual(get_cors_origins(), ["http://localhost:5173"])

    def test_wildcard_rejected(self):
        with patch.dict(os.environ, {"CORS_ORIGINS": "*"}):
            with self.assertRaises(RuntimeError):
                get_cors_origins()

    def test_invalid_origin_rejected(self):
        with patch.dict(os.environ, {"CORS_ORIGINS": "ftp://invalid.example.com"}):
            with self.assertRaises(RuntimeError):
                get_cors_origins()

        with patch.dict(os.environ, {"CORS_ORIGINS": "not-a-url"}):
            with self.assertRaises(RuntimeError):
                get_cors_origins()

    def test_allowed_and_disallowed_origin_headers(self):
        with patch.dict(
            os.environ,
            {"JWT_SECRET_KEY": "stage6b-test-secret-key-at-least-32-chars"},
            clear=False,
        ):
            client = TestClient(app)

            allowed = client.get("/", headers={"Origin": "http://localhost:5173"})
            self.assertEqual(allowed.status_code, 200)
            self.assertEqual(
                allowed.headers.get("access-control-allow-origin"),
                "http://localhost:5173",
            )
            self.assertEqual(allowed.headers.get("access-control-allow-credentials"), "true")

            disallowed = client.get("/", headers={"Origin": "https://evil.example.com"})
            self.assertEqual(disallowed.status_code, 200)
            self.assertIsNone(disallowed.headers.get("access-control-allow-origin"))


if __name__ == "__main__":
    unittest.main()
