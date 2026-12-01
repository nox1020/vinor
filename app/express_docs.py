# -*- coding: utf-8 -*-
"""Access control for uploaded listing documents under instance/data/express_docs.

Public URL: /express-docs/<filename>
Admin URL:  /admin/express-docs/<filename>

Only the listing owner (or the user who uploaded a draft) and signed-in
admins may view a file. Everyone else, and any path-traversal attempt,
gets 404 so existence is not confirmed.
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from typing import Any, Optional

from flask import abort, current_app, has_request_context, send_from_directory, session
from werkzeug.security import safe_join
from werkzeug.utils import secure_filename

_DOCS_SUBDIR = ("data", "express_docs")
_META_NAME = "express_docs_meta.json"
_INLINE_EXTS = frozenset({".pdf", ".jpg", ".jpeg", ".png", ".gif", ".webp"})


def express_docs_dir() -> str:
    path = os.path.join(current_app.instance_path, *_DOCS_SUBDIR)
    os.makedirs(path, exist_ok=True)
    return path


def safe_stored_name(filename: str) -> Optional[str]:
    """Return the basename only if it cannot escape the docs directory."""
    raw = (filename or "").strip()
    if not raw or "\x00" in raw:
        return None
    if "/" in raw or "\\" in raw:
        return None
    base = os.path.basename(raw)
    if not base or base != raw or base in (".", ".."):
        return None
    directory = express_docs_dir()
    joined = safe_join(directory, base)
    if not joined:
        return None
    try:
        real_docs = os.path.realpath(directory)
        real_file = os.path.realpath(joined)
        if os.path.commonpath([real_docs, real_file]) != real_docs:
            return None
    except (OSError, ValueError):
        return None
    return base


def save_express_document(file, land_code: str) -> Optional[str]:
    """Store an upload as ``{land_code}_{timestamp}_{filename}`` and record the uploader."""
    if not file or not getattr(file, "filename", None):
        return None
    docs_dir = express_docs_dir()
    timestamp = datetime.now().strftime("%Y%m%d%H%M%S%f")
    code = secure_filename(str(land_code or "draft")) or "draft"
    original = secure_filename(file.filename) or "document"
    filename = f"{code}_{timestamp}_{original}"
    file_path = os.path.join(docs_dir, filename)
    file.save(file_path)
    try:
        _record_uploader(filename)
    except Exception:
        pass
    return filename


def _meta_path() -> str:
    return os.path.join(express_docs_dir(), _META_NAME)


def _read_meta() -> dict[str, Any]:
    path = _meta_path()
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict):
            files = data.get("files")
            if isinstance(files, dict):
                return files
            # tolerate a flat mapping
            return data
    except (OSError, ValueError, TypeError):
        pass
    return {}


def _write_meta(files: dict[str, Any]) -> None:
    path = _meta_path()
    tmp = path + ".tmp"
    payload = {"files": files}
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False)
    os.replace(tmp, path)


def _current_uploader() -> tuple[str, bool]:
    if not has_request_context():
        return "", False
    admin = bool(session.get("logged_in"))
    phone = str(session.get("user_phone") or "").strip()
    return phone, admin


def _record_uploader(filename: str) -> None:
    phone, admin = _current_uploader()
    files = _read_meta()
    files[filename] = {
        "phone": phone,
        "role": "admin" if admin else "user",
        "saved_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    _write_meta(files)


def _is_admin_session() -> bool:
    return bool(has_request_context() and session.get("logged_in"))


def _session_phone() -> str:
    if not has_request_context():
        return ""
    return str(session.get("user_phone") or "").strip()


def _listing_owns_file(filename: str, phone: str) -> bool:
    if not phone:
        return False
    try:
        from app.listings.service import load_listings, owner_phone, same_owner
    except Exception:
        return False
    try:
        lands = load_listings()
    except Exception:
        return False
    for land in lands or []:
        if not isinstance(land, dict):
            continue
        docs = land.get("express_documents") or []
        if not isinstance(docs, list) or filename not in docs:
            continue
        if same_owner(owner_phone(land), phone):
            return True
    return False


def _uploader_owns_file(filename: str, phone: str) -> bool:
    if not phone:
        return False
    meta = _read_meta().get(filename)
    if not isinstance(meta, dict):
        return False
    recorded = str(meta.get("phone") or "").strip()
    if not recorded:
        return False
    try:
        from app.listings.service import same_owner
    except Exception:
        return recorded == phone
    return same_owner(recorded, phone)


def user_may_view_express_document(filename: str) -> bool:
    if _is_admin_session():
        return True
    phone = _session_phone()
    if not phone:
        return False
    if _listing_owns_file(filename, phone):
        return True
    if _uploader_owns_file(filename, phone):
        return True
    return False


def _display_name(stored: str) -> str:
    """Drop ``{code}_{timestamp}_`` when present so the download name is the original file."""
    parts = stored.split("_", 2)
    if len(parts) == 3 and parts[1].isdigit() and len(parts[1]) >= 14:
        return parts[2] or stored
    return stored


def serve_express_document_or_404(filename: str):
    name = safe_stored_name(filename)
    if not name or not user_may_view_express_document(name):
        abort(404)
    directory = express_docs_dir()
    path = safe_join(directory, name)
    if not path or not os.path.isfile(path):
        abort(404)
    ext = os.path.splitext(name)[1].lower()
    inline = ext in _INLINE_EXTS
    download_name = _display_name(name)
    response = send_from_directory(
        directory,
        name,
        as_attachment=not inline,
        download_name=download_name,
    )
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    if inline:
        # send_from_directory leaves disposition unset when not attaching
        try:
            # Prefer Werkzeug's Content-Disposition helper when present
            response.headers.set("Content-Disposition", "inline", filename=download_name)
        except Exception:
            response.headers["Content-Disposition"] = "inline"
    return response
