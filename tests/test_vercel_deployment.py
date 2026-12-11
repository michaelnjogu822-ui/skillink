"""Vercel serverless deployment, PostgreSQL support, and stateless upload storage tests."""
import json
import os
import secrets
import shutil
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from sqlalchemy.dialects import mysql, postgresql
from sqlalchemy.pool import NullPool
from sqlalchemy.schema import CreateTable

import config
from config import DevelopmentConfig
from app import create_app
from app.extensions import db
from app.models import Portfolio, UploadedFile, User
from scripts import vercel_build

ROOT = Path(__file__).resolve().parents[1]


def workspace_temp_dir(prefix):
    base = ROOT / ".test-tmp"
    base.mkdir(exist_ok=True)
    path = base / f"{prefix}-{secrets.token_hex(4)}"
    path.mkdir()
    return path


class VercelConfigTests(unittest.TestCase):
    def test_vercel_json_routes_all_requests_to_api_index(self):
        data = json.loads((ROOT / "vercel.json").read_text(encoding="utf-8"))
        self.assertEqual(data["buildCommand"], "python3 scripts/vercel_build.py")
        self.assertEqual(
            data["rewrites"],
            [{"source": "/(.*)", "destination": "/api/index/$1"}],
        )

    def test_api_index_exports_wsgi_app_and_serves_health_and_favicon(self):
        import api.index as entrypoint

        client = entrypoint.app.test_client()
        self.assertEqual(client.get("/health").status_code, 200)
        favicon = client.get("/favicon.ico")
        self.assertEqual(favicon.status_code, 200)
        self.assertIn("image/svg+xml", favicon.content_type)
        favicon.close()

    def test_vercel_internal_rewrite_prefix_is_restored(self):
        with patch.dict(os.environ, {"VERCEL": "1"}, clear=False):
            app = create_app(config_object=DevelopmentConfig, config_overrides={
                "TESTING": True,
                "SQLALCHEMY_DATABASE_URI": "sqlite://",
                "SECRET_KEY": "test-secret",
                "UPLOAD_BACKEND": "database",
            })
        with app.app_context():
            db.create_all()
        response = app.test_client().get("/api/index/health")
        self.assertEqual(response.status_code, 200)

    def test_database_url_normalization_for_vercel_postgres(self):
        with patch.dict(
            os.environ,
            {
                "DATABASE_URL": "",
                "POSTGRES_URL": "postgres://user:pass@ep-cool.neon.tech:5432/neondb?sslmode=require&pgbouncer=true",
            },
            clear=False,
        ):
            resolved = config.resolve_database_url()
        self.assertEqual(
            resolved,
            "postgresql://user:pass@ep-cool.neon.tech:5432/neondb?sslmode=require",
        )

    def test_upload_backend_auto_detection(self):
        with patch.dict(os.environ, {"UPLOAD_BACKEND": "", "BLOB_READ_WRITE_TOKEN": "", "VERCEL": ""}, clear=False):
            self.assertEqual(config.resolve_upload_backend(), "local")
        with patch.dict(os.environ, {"UPLOAD_BACKEND": "", "BLOB_READ_WRITE_TOKEN": "", "VERCEL": "1"}, clear=False):
            self.assertEqual(config.resolve_upload_backend(), "database")
        with patch.dict(os.environ, {"UPLOAD_BACKEND": "", "BLOB_READ_WRITE_TOKEN": "vercel_blob_rw_123", "VERCEL": "1"}, clear=False):
            self.assertEqual(config.resolve_upload_backend(), "vercel_blob")

    def test_engine_options_use_null_pool_for_server_db_on_vercel(self):
        with patch.dict(os.environ, {"VERCEL": "1"}, clear=False):
            pg_opts = config.default_engine_options("postgresql://u:p@host:5432/db")
            sqlite_opts = config.default_engine_options("sqlite:///skilllink.db")
        self.assertIs(pg_opts.get("poolclass"), NullPool)
        self.assertNotIn("poolclass", sqlite_opts)

    def test_vercel_env_uses_temp_instance_path_and_production_config(self):
        with patch.dict(
            os.environ,
            {
                "VERCEL": "1",
                "APP_ENV": "",
                "SECRET_KEY": "v" * 40,
                "DATABASE_URL": "mysql+pymysql://u:p@127.0.0.1:3306/skilllink",
            },
            clear=False,
        ):
            app = create_app(
                config_overrides={
                    "SECRET_KEY": "v" * 40,
                    "SQLALCHEMY_DATABASE_URI": "mysql+pymysql://u:p@127.0.0.1:3306/skilllink",
                    "SESSION_COOKIE_SECURE": True,
                    "UPLOAD_BACKEND": "database",
                }
            )
        self.assertFalse(app.debug)
        self.assertIn("skilllink-instance", app.instance_path)

    def test_vercel_build_skips_when_only_sqlite_is_configured(self):
        with patch.dict(os.environ, {"DATABASE_URL": "", "POSTGRES_URL": "", "POSTGRES_URL_NON_POOLING": ""}, clear=False):
            self.assertEqual(vercel_build.server_database_url(), "")
            self.assertEqual(vercel_build.main(), 0)

    def test_all_models_compile_for_postgresql_and_mysql(self):
        app = create_app(config_overrides={
            "TESTING": True,
            "SQLALCHEMY_DATABASE_URI": "sqlite://",
            "SECRET_KEY": "test-secret",
            "UPLOAD_BACKEND": "database",
        })
        with app.app_context():
            for table in db.metadata.sorted_tables:
                pg_ddl = str(CreateTable(table).compile(dialect=postgresql.dialect()))
                my_ddl = str(CreateTable(table).compile(dialect=mysql.dialect()))
                self.assertIn(table.name, pg_ddl)
                self.assertIn(table.name, my_ddl)
            uploaded_mysql = str(CreateTable(UploadedFile.__table__).compile(dialect=mysql.dialect()))
            self.assertIn("MEDIUMBLOB", uploaded_mysql.upper())


class StatelessUploadStorageTests(unittest.TestCase):
    def setUp(self):
        self.upload_dir = workspace_temp_dir("storage")

    def tearDown(self):
        shutil.rmtree(self.upload_dir, ignore_errors=True)

    def make_app(self, **overrides):
        settings = {
            "TESTING": True,
            "WTF_CSRF_ENABLED": False,
            "SQLALCHEMY_DATABASE_URI": "sqlite://",
            "SECRET_KEY": "test-secret-key",
            "UPLOAD_FOLDER": str(self.upload_dir),
            "UPLOAD_BACKEND": "database",
        }
        settings.update(overrides)
        app = create_app(config_overrides=settings)
        with app.app_context():
            db.create_all()
        return app

    def register_freelancer(self, client):
        resp = client.post(
            "/auth/register",
            data={
                "full_name": "Ada Student",
                "email": "ada@example.com",
                "role": "freelancer",
                "password": "secure-pass-2026",
                "confirm_password": "secure-pass-2026",
            },
            follow_redirects=True,
        )
        self.assertEqual(resp.status_code, 200)

    def test_database_backend_persists_replaces_and_deletes_images(self):
        app = self.make_app(UPLOAD_BACKEND="database")
        client = app.test_client()
        self.register_freelancer(client)

        first_png = b"\x89PNG\r\n\x1a\nfirst-image-bytes"
        resp = client.post(
            "/profile",
            data={
                "full_name": "Ada Student",
                "location": "Nairobi",
                "headline": "Python developer",
                "profile_image": (BytesIO(first_png), "avatar.png"),
            },
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        self.assertEqual(resp.status_code, 200)

        with app.app_context():
            user = User.query.filter_by(email="ada@example.com").one()
            first_name = user.freelancer_profile.profile_image
            self.assertIsNotNone(first_name)
            self.assertEqual(UploadedFile.query.filter_by(filename=first_name).count(), 1)
            self.assertFalse((self.upload_dir / first_name).exists())

        served = client.get(f"/uploads/{first_name}")
        self.assertEqual(served.status_code, 200)
        self.assertEqual(served.mimetype, "image/png")
        self.assertEqual(served.data, first_png)

        second_png = b"\x89PNG\r\n\x1a\nreplacement-image-bytes"
        resp = client.post(
            "/profile",
            data={
                "full_name": "Ada Student",
                "location": "Nairobi",
                "headline": "Python developer",
                "profile_image": (BytesIO(second_png), "avatar2.png"),
            },
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        self.assertEqual(resp.status_code, 200)

        with app.app_context():
            user = User.query.filter_by(email="ada@example.com").one()
            second_name = user.freelancer_profile.profile_image
            self.assertNotEqual(first_name, second_name)
            self.assertIsNone(UploadedFile.query.filter_by(filename=first_name).first())
            self.assertIsNotNone(UploadedFile.query.filter_by(filename=second_name).first())

        resp = client.post(
            "/portfolio/new",
            data={
                "title": "Campus Portal",
                "description": "Built a student portal.",
                "image": (BytesIO(b"\x89PNG\r\n\x1a\nportfolio-bytes"), "work.png"),
            },
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        self.assertEqual(resp.status_code, 200)
        with app.app_context():
            item = Portfolio.query.one()
            portfolio_image = item.image_path
            self.assertIsNotNone(UploadedFile.query.filter_by(filename=portfolio_image).first())
            item_id = item.id

        resp = client.post(f"/portfolio/{item_id}/delete", data={}, follow_redirects=True)
        self.assertEqual(resp.status_code, 200)
        with app.app_context():
            self.assertIsNone(UploadedFile.query.filter_by(filename=portfolio_image).first())

    def test_vercel_blob_backend_uploads_redirects_and_deletes(self):
        app = self.make_app(
            UPLOAD_BACKEND="vercel_blob",
            BLOB_READ_WRITE_TOKEN="vercel_blob_rw_test_token",
        )
        client = app.test_client()
        self.register_freelancer(client)

        calls = []

        class FakeResponse:
            def __init__(self, body):
                self._body = body

            def read(self):
                return json.dumps(self._body).encode("utf-8")

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        def fake_urlopen(req, timeout=10):
            calls.append((req.get_method(), req.full_url, req.get_header("Authorization")))
            if req.get_method() == "PUT":
                name = req.full_url.rsplit("/", 1)[-1]
                return FakeResponse({"url": f"https://store123.public.blob.vercel-storage.com/{name}"})
            return FakeResponse({"deleted": True})

        with patch("app.services.storage.urlopen", side_effect=fake_urlopen):
            resp = client.post(
                "/portfolio/new",
                data={
                    "title": "Blob Showcase",
                    "description": "Stored in Vercel Blob.",
                    "image": (BytesIO(b"\x89PNG\r\n\x1a\nblob-image"), "blob.png"),
                },
                content_type="multipart/form-data",
                follow_redirects=True,
            )
            self.assertEqual(resp.status_code, 200)

            with app.app_context():
                item = Portfolio.query.one()
                filename = item.image_path
                item_id = item.id
                row = UploadedFile.query.filter_by(filename=filename).one()
                self.assertEqual(
                    row.external_url,
                    f"https://store123.public.blob.vercel-storage.com/{filename}",
                )

            redirect_resp = client.get(f"/uploads/{filename}", follow_redirects=False)
            self.assertEqual(redirect_resp.status_code, 302)
            self.assertEqual(
                redirect_resp.headers["Location"],
                f"https://store123.public.blob.vercel-storage.com/{filename}",
            )

            del_resp = client.post(f"/portfolio/{item_id}/delete", data={}, follow_redirects=True)
            self.assertEqual(del_resp.status_code, 200)

        self.assertEqual([method for method, _, _ in calls], ["PUT", "POST"])
        self.assertEqual(calls[0][2], "Bearer vercel_blob_rw_test_token")
        self.assertTrue(calls[1][1].endswith("/delete"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
