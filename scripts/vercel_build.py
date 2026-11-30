"""Vercel build helper: runs Alembic migrations and optional admin bootstrap.

Runs during Vercel's build step when a server database URL is configured.
Uses only the Python standard library until it confirms a migration is needed,
installing requirements if the build container does not already have them.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def server_database_url() -> str:
    for key in ("DATABASE_URL", "POSTGRES_URL", "POSTGRES_URL_NON_POOLING"):
        value = os.environ.get(key, "").strip()
        if value and not value.startswith("sqlite:"):
            return value
    return ""


def ensure_dependencies() -> None:
    try:
        import flask  # noqa: F401
        import flask_migrate  # noqa: F401
    except ModuleNotFoundError:
        subprocess.check_call(
            [sys.executable, "-m", "pip", "install", "--quiet", "-r", str(ROOT / "requirements.txt")]
        )


def run_migrations() -> None:
    subprocess.check_call(
        [sys.executable, "-m", "flask", "--app", "wsgi.py", "db", "upgrade"],
        cwd=str(ROOT),
    )


def ensure_initial_admin() -> None:
    email = os.environ.get("INITIAL_ADMIN_EMAIL", "").strip().lower()
    password = os.environ.get("INITIAL_ADMIN_PASSWORD", "")
    full_name = os.environ.get("INITIAL_ADMIN_NAME", "SkillLink Administrator").strip()
    if not email or not password:
        return
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from email_validator import EmailNotValidError, validate_email
    from wsgi import app
    from app.extensions import db
    from app.models import User

    try:
        email = validate_email(email, check_deliverability=False).normalized
    except EmailNotValidError as exc:
        raise SystemExit(f"Invalid INITIAL_ADMIN_EMAIL: {exc}") from exc
    if len(password) < 12 or not any(c.isalpha() for c in password) or not any(c.isdigit() for c in password):
        raise SystemExit("INITIAL_ADMIN_PASSWORD must be 12+ characters with at least one letter and one number.")

    with app.app_context():
        if User.query.filter_by(role="admin").first() is not None:
            return
        if User.query.filter_by(email=email).first() is not None:
            return
        user = User(email=email, full_name=full_name or "SkillLink Administrator", role="admin")
        user.set_password(password)
        db.session.add(user)
        db.session.commit()
        print(f"Created initial administrator account: {email}")


def main() -> int:
    if not server_database_url():
        print("Skipping database migration during build: no server DATABASE_URL/POSTGRES_URL configured.")
        return 0
    ensure_dependencies()
    run_migrations()
    ensure_initial_admin()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
