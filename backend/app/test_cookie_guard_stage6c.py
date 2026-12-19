"""Isolated unit tests for Stage 6C: production cookie security guard."""

import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.auth import parse_cookie_secure, validate_cookie_security


class TestStage6CCookieGuard(unittest.TestCase):

    def test_development_defaults_work(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("APP_ENV", None)
            os.environ.pop("COOKIE_SECURE", None)
            validate_cookie_security()
            self.assertFalse(parse_cookie_secure(None))

    def test_production_with_cookie_secure_true_succeeds(self):
        with patch.dict(os.environ, {"APP_ENV": "production", "COOKIE_SECURE": "true"}):
            validate_cookie_security()

    def test_production_with_whitespace_and_uppercase_true_succeeds(self):
        with patch.dict(os.environ, {"APP_ENV": "PRODUCTION", "COOKIE_SECURE": "  TRUE  "}):
            validate_cookie_security()
            self.assertTrue(parse_cookie_secure("  TRUE  "))

    def test_production_with_cookie_secure_false_fails(self):
        with patch.dict(os.environ, {"APP_ENV": "production", "COOKIE_SECURE": "false"}):
            with self.assertRaises(RuntimeError):
                validate_cookie_security()

    def test_production_with_missing_cookie_secure_fails(self):
        with patch.dict(os.environ, {"APP_ENV": "production"}, clear=False):
            os.environ.pop("COOKIE_SECURE", None)
            with self.assertRaises(RuntimeError):
                validate_cookie_security()

    def test_invalid_cookie_secure_value_fails(self):
        with patch.dict(os.environ, {"APP_ENV": "development", "COOKIE_SECURE": "yes"}):
            with self.assertRaises(RuntimeError):
                validate_cookie_security()

        with self.assertRaises(RuntimeError):
            parse_cookie_secure("1")


if __name__ == "__main__":
    unittest.main()
