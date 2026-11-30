"""Pluggable upload storage for local disk, database, and Vercel Blob."""
from __future__ import annotations

import json
from pathlib import Path
from urllib.error import URLError
from urllib.request import Request, urlopen
from uuid import uuid4

from flask import Response, current_app, g, redirect, send_from_directory
from werkzeug.utils import secure_filename

from app.extensions import db
from app.models import UploadedFile

CONTENT_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}

VERCEL_BLOB_API = "https://blob.vercel-storage.com"


def _content_type_for(filename: str) -> str:
    return CONTENT_TYPES.get(Path(filename).suffix.lower(), "application/octet-stream")


def _upload_to_vercel_blob(stored_name: str, payload: bytes, content_type: str, token: str) -> str:
    req = Request(
        f"{VERCEL_BLOB_API}/{stored_name}",
        data=payload,
        method="PUT",
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": content_type,
            "x-add-random-suffix": "0",
        },
    )
    with urlopen(req, timeout=15) as resp:
        body = json.loads(resp.read().decode("utf-8"))
    url = body.get("url")
    if not url:
        raise RuntimeError("Vercel Blob upload did not return a file URL.")
    return url


def _delete_from_vercel_blob(blob_url: str, token: str) -> None:
    req = Request(
        f"{VERCEL_BLOB_API}/delete",
        data=json.dumps({"urls": [blob_url]}).encode("utf-8"),
        method="POST",
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
    )
    try:
        with urlopen(req, timeout=10):
            pass
    except (URLError, OSError):
        current_app.logger.warning("Could not delete Vercel Blob %s", blob_url)


def store_image(upload) -> str:
    """Persist an uploaded image using the configured UPLOAD_BACKEND."""
    extension = Path(upload.filename).suffix.lower()
    stored_name = secure_filename(f"{uuid4().hex}{extension}")
    backend = current_app.config.get("UPLOAD_BACKEND", "local")

    if backend == "local":
        upload_folder = Path(current_app.config["UPLOAD_FOLDER"]).resolve()
        upload_folder.mkdir(parents=True, exist_ok=True)
        upload.save(upload_folder / stored_name)
        return stored_name

    upload.stream.seek(0)
    payload = upload.stream.read()
    content_type = _content_type_for(stored_name)

    if backend == "vercel_blob":
        token = current_app.config.get("BLOB_READ_WRITE_TOKEN", "")
        if not token:
            raise RuntimeError("UPLOAD_BACKEND=vercel_blob requires BLOB_READ_WRITE_TOKEN.")
        blob_url = _upload_to_vercel_blob(stored_name, payload, content_type, token)
        pending = getattr(g, "_pending_blob_urls", None)
        if pending is None:
            pending = {}
            g._pending_blob_urls = pending
        pending[stored_name] = blob_url
        db.session.add(
            UploadedFile(
                filename=stored_name,
                content_type=content_type,
                size_bytes=len(payload),
                external_url=blob_url,
            )
        )
        return stored_name

    if backend == "database":
        db.session.add(
            UploadedFile(
                filename=stored_name,
                content_type=content_type,
                size_bytes=len(payload),
                data=payload,
            )
        )
        return stored_name

    raise RuntimeError(f"Unknown UPLOAD_BACKEND: {backend!r}")


def remove_uploaded_file(filename: str | None, *, commit: bool = True) -> None:
    """Remove an uploaded image from disk, database, and/or Vercel Blob."""
    if not filename:
        return

    upload_folder_cfg = current_app.config.get("UPLOAD_FOLDER") or ""
    if upload_folder_cfg:
        upload_folder = Path(upload_folder_cfg).resolve()
        candidate = (upload_folder / filename).resolve()
        if candidate.parent == upload_folder and candidate.is_file():
            candidate.unlink()

    token = current_app.config.get("BLOB_READ_WRITE_TOKEN", "")
    pending = getattr(g, "_pending_blob_urls", None) or {}
    pending_url = pending.pop(filename, None)
    if pending_url and token:
        _delete_from_vercel_blob(pending_url, token)

    row = UploadedFile.query.filter_by(filename=filename).first()
    if row is not None:
        if row.external_url and row.external_url != pending_url and token:
            _delete_from_vercel_blob(row.external_url, token)
        db.session.delete(row)
        if commit:
            db.session.commit()


def serve_uploaded_file(filename: str):
    """Serve an uploaded image from database/blob storage or local disk."""
    safe_name = Path(filename).name
    if safe_name != filename or filename in ("", ".", ".."):
        return send_from_directory(current_app.config["UPLOAD_FOLDER"], filename)

    row = UploadedFile.query.filter_by(filename=filename).first()
    if row is not None:
        if row.external_url:
            return redirect(row.external_url, code=302)
        if row.data is not None:
            return Response(
                row.data,
                mimetype=row.content_type,
                headers={"Cache-Control": "public, max-age=31536000, immutable"},
            )

    return send_from_directory(current_app.config["UPLOAD_FOLDER"], filename)
