"""Vercel Serverless Function entrypoint for SkillLink."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from wsgi import app  # noqa: E402

__all__ = ["app"]
