"""Isolated unit tests for Stage 7C: same-origin FastAPI static hosting & SPA fallback."""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import app.main as main_module
from app.main import app


class TestStage7CStaticHosting(unittest.TestCase):

    def setUp(self):
        self.env_patcher = patch.dict(
            os.environ,
            {"JWT_SECRET_KEY": "stage7c-test-secret-key-at-least-32-chars"},
            clear=False,
        )
        self.env_patcher.start()
        self.client = TestClient(app)

    def tearDown(self):
        self.env_patcher.stop()

    def test_health_endpoint(self):
        res = self.client.get("/api/health")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json(), {"status": "ok"})

    def test_docs_and_openapi_accessible(self):
        self.assertEqual(self.client.get("/docs").status_code, 200)
        self.assertEqual(self.client.get("/openapi.json").status_code, 200)

    def test_unknown_api_returns_json_404(self):
        res = self.client.get("/api/nonexistent-endpoint")
        self.assertEqual(res.status_code, 404)
        self.assertEqual(res.json(), {"detail": "Not Found"})

    def test_existing_api_routes_not_intercepted(self):
        res = self.client.get("/api/auth/csrf")
        self.assertEqual(res.status_code, 200)
        self.assertIn("csrf_token", res.json())

    def test_backend_only_mode_when_dist_absent(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            missing_dist = Path(tmpdir) / "nonexistent_dist"
            with patch.object(main_module, "FRONTEND_DIST_DIR", missing_dist):
                res_root = self.client.get("/")
                self.assertEqual(res_root.status_code, 200)
                self.assertEqual(
                    res_root.json(),
                    {"success": True, "message": "AI Job Finder API is running"},
                )

                res_spa = self.client.get("/login")
                self.assertEqual(res_spa.status_code, 404)

    def test_spa_routes_and_root_serve_index_html_when_dist_exists(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            dist_dir = Path(tmpdir) / "dist"
            dist_dir.mkdir()
            (dist_dir / "index.html").write_text(
                "<!doctype html><html><body>SPA_OK</body></html>",
                encoding="utf-8",
            )

            with patch.object(main_module, "FRONTEND_DIST_DIR", dist_dir):
                for route in ["/", "/login", "/register", "/profile"]:
                    res = self.client.get(route)
                    self.assertEqual(res.status_code, 200, f"Failed on {route}")
                    self.assertIn("SPA_OK", res.text)

    def test_static_assets_and_path_traversal_protection(self):
        res_asset = self.client.get("/assets/nonexistent-file.js")
        self.assertEqual(res_asset.status_code, 404)

        # Path traversal attempt must not expose backend files
        res_traversal = self.client.get("/assets/../../backend/.env")
        self.assertNotIn("JWT_SECRET_KEY", res_traversal.text)
        self.assertNotIn("DATABASE_URL", res_traversal.text)


if __name__ == "__main__":
    unittest.main()
