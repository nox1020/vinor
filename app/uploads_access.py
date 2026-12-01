# -*- coding: utf-8 -*-
"""Safe public / private serving of upload files.

Public ``/uploads/<path>`` must never escape an uploads root or expose
private partner / consultant documents. Those are served only from
authenticated routes after an owner-or-admin check (otherwise 404).
"""
from __future__ import annotations

import os
import re

from flask import (
    abort,
    current_app,
    request,
    send_from_directory,
    session,
)
from werkzeug.security import safe_join
from werkzeug.wrappers import Response

# partner/<phone>/... is private; partner/avatars/ is a public profile photo.
_PHONE_DIR_RE = re.compile(r"^\d{8,15}$")
_ENCODED_UNSAFE_RE = re.compile(
    r"%2e|%2f|%5c|%00",
    re.IGNORECASE,
)


def _norm_slashes(value: str) -> str:
    return (value or "").replace("\\", "/")


def reject_raw_filename(filename: str) -> bool:
    """True when the raw request path must not be resolved at all."""
    raw = filename or ""
    if not raw or "\x00" in raw:
        return True
    if _ENCODED_UNSAFE_RE.search(raw):
        return True
    collapsed = _norm_slashes(raw)
    if collapsed.startswith("/") or collapsed.startswith("//"):
        return True
    # Windows absolute / UNC
    if len(collapsed) >= 2 and collapsed[1] == ":":
        return True
    if collapsed.startswith("//") or collapsed.startswith("\\\\"):
        return True
    return False


def public_relpath(filename: str) -> str | None:
    """Return a normalized relative path inside an uploads root, or None."""
    if reject_raw_filename(filename):
        return None
    collapsed = _norm_slashes(filename).lstrip("./")
    # safe_join rejects .. and absolute segments
    dummy_root = "/vinor-upload-root"
    joined = safe_join(dummy_root, collapsed)
    if not joined:
        return None
    rel = os.path.relpath(joined, dummy_root)
    rel = _norm_slashes(rel)
    if rel.startswith("..") or os.path.isabs(rel) or rel == ".":
        return None
    return rel


def is_private_relpath(rel: str) -> bool:
    """True for paths that must not be served by the public /uploads route."""
    parts = [p for p in _norm_slashes(rel).split("/") if p and p != "."]
    if not parts:
        return False
    lowered = [p.lower() for p in parts]
    if "consultant_private" in lowered or "express_docs" in lowered:
        return True
    if parts[0] in {"docs", "licenses", "id_cards", "national_id", "private"}:
        return True
    if parts[0] == "partner" and len(parts) >= 2 and parts[1] != "avatars":
        return True
    return False


def partner_phone_from_rel(rel: str) -> str | None:
    parts = [p for p in _norm_slashes(rel).split("/") if p]
    if len(parts) >= 2 and parts[0] == "partner" and parts[1] != "avatars":
        if _PHONE_DIR_RE.match(parts[1]):
            return parts[1]
        # still treat as private even if the segment is not all digits
        return parts[1]
    return None


def upload_roots() -> list[str]:
    roots: list[str] = []
    seen: set[str] = set()

    def _add(path: str) -> None:
        if not path:
            return
        key = os.path.abspath(path)
        if key in seen:
            return
        seen.add(key)
        roots.append(key)

    cfg = (current_app.config.get("UPLOAD_FOLDER") or "").strip()
    if cfg:
        _add(cfg)
    try:
        from app.utils.storage import data_dir, legacy_dir

        _add(os.path.join(data_dir(), "uploads"))
        _add(os.path.join(legacy_dir(), "uploads"))
    except Exception:
        pass
    static_folder = current_app.static_folder or ""
    if static_folder:
        _add(os.path.join(static_folder, "uploads"))
    return roots


def consultant_private_root() -> str | None:
    try:
        from app.utils.storage import data_dir

        return os.path.abspath(os.path.join(data_dir(), "consultant_private"))
    except Exception:
        return None


def _realpath(path: str) -> str | None:
    try:
        return os.path.realpath(path)
    except OSError:
        return None


def _is_inside(path: str, root: str) -> bool:
    real_path = _realpath(path)
    real_root = _realpath(root)
    if not real_path or not real_root:
        return False
    try:
        return os.path.commonpath([real_path, real_root]) == real_root
    except ValueError:
        return False


def resolve_under_uploads(rel: str) -> tuple[str, str] | None:
    """Return (root, abs_path) for an existing file inside an uploads root."""
    if not rel:
        return None
    for root in upload_roots():
        joined = safe_join(root, rel)
        if not joined:
            continue
        if not os.path.isfile(joined):
            continue
        if not _is_inside(joined, root):
            continue
        # Belt-and-suspenders: a symlink must not walk into consultant_private
        # or anything else outside this uploads root (already checked) and
        # also not into the consultant tree if it were somehow nested.
        private_root = consultant_private_root()
        if private_root and _is_inside(joined, private_root):
            return None
        return root, joined
    return None


def resolve_consultant_file(partner_id: str, filename: str) -> str | None:
    root = consultant_private_root()
    if not root or not str(partner_id).isdigit():
        return None
    rel = public_relpath(filename)
    if not rel or "/" in rel:
        # only a basename (national_id.jpg, license.pdf)
        if rel is None or "/" in (rel or ""):
            return None
    joined = safe_join(os.path.join(root, str(int(partner_id))), os.path.basename(rel or ""))
    if not joined or not os.path.isfile(joined):
        return None
    if not _is_inside(joined, os.path.join(root, str(int(partner_id)))):
        return None
    return joined


def _digits(value: str) -> str:
    return re.sub(r"\D+", "", value or "")


def _is_admin() -> bool:
    return bool(session.get("logged_in"))


def _session_phone() -> str:
    return _digits(
        str(session.get("user_phone") or session.get("partner_phone") or "")
    )


def can_read_partner_tree(phone: str) -> bool:
    if _is_admin():
        return True
    want = _digits(phone)
    have = _session_phone()
    return bool(want and have and want == have)


def can_read_consultant(partner_id: str) -> bool:
    if _is_admin():
        return True
    have = _session_phone()
    if not have:
        return False
    try:
        from app.express_partner.consultant_onboarding import load_partners

        partners = load_partners() or {}
        block = partners.get(str(int(partner_id))) or partners.get(str(partner_id)) or {}
        owner = _digits(str(block.get("phone") or block.get("mobile") or ""))
        return bool(owner and owner == have)
    except Exception:
        return False


def _apk_download_name(resp: Response, rel: str) -> Response:
    try:
        fn_norm = _norm_slashes(rel)
        if not (fn_norm.lower().endswith(".apk") and fn_norm.startswith("apk/")):
            return resp
        from app.utils.short_urls import apk_public_download_filename
        from app.utils.storage import load_settings

        settings = load_settings() or {}
        wanted_url = str(settings.get("android_apk_url") or "")
        download_as = apk_public_download_filename(settings)
        if not (wanted_url and download_as):
            return resp
        wanted_base = os.path.basename(wanted_url)
        if wanted_base and wanted_base == os.path.basename(fn_norm):
            from urllib.parse import quote

            disp = (
                "attachment; filename*=UTF-8''"
                + quote(download_as)
                + '; filename="'
                + download_as
                + '"'
            )
            resp.headers["Content-Disposition"] = disp
            resp.headers["Content-Type"] = "application/vnd.android.package-archive"
            resp.headers["X-Content-Type-Options"] = "nosniff"
    except Exception:
        pass
    return resp


def _send_resolved(root: str, abs_path: str, *, public: bool) -> Response:
    rel = os.path.relpath(abs_path, root)
    resp = send_from_directory(root, rel)
    resp.headers["X-Content-Type-Options"] = "nosniff"
    if public:
        cache = "public, max-age=86400, stale-while-revalidate=86400"
        if _norm_slashes(rel).startswith("partner/avatars/"):
            cache = "public, max-age=31536000, immutable"
        resp.headers.setdefault("Cache-Control", cache)
        resp = _apk_download_name(resp, _norm_slashes(rel))
    else:
        resp.headers["Cache-Control"] = "no-store"
    return resp


def _maybe_resized(abs_path: str) -> Response | None:
    try:
        from app.utils.images import make_resized_upload_response, parse_resize_request_args

        resize = parse_resize_request_args(request.args)
        if not resize or not os.path.isfile(abs_path):
            return None
        max_w, quality = resize
        return make_resized_upload_response(abs_path, max_w, quality)
    except Exception:
        return None


def serve_public_upload(filename: str):
    """Public /uploads handler used by both route modules."""
    from app.utils.images import redirect_if_legacy_variant_request

    legacy_redirect = redirect_if_legacy_variant_request()
    if legacy_redirect is not None:
        return legacy_redirect

    rel = public_relpath(filename)
    if rel is None or is_private_relpath(rel):
        abort(404, description="File not found")

    resolved = resolve_under_uploads(rel)
    if resolved is None:
        abort(404, description="File not found")
    root, abs_path = resolved
    resized = _maybe_resized(abs_path)
    if resized is not None:
        resized.headers["X-Content-Type-Options"] = "nosniff"
        return resized
    return _send_resolved(root, abs_path, public=True)


def serve_authorized_private_upload(filename: str):
    """Owner or admin only; anyone else gets 404 (no existence leak)."""
    rel = public_relpath(filename)
    if rel is None or not is_private_relpath(rel):
        abort(404, description="File not found")
    phone = partner_phone_from_rel(rel)
    if phone is None or not can_read_partner_tree(phone):
        abort(404, description="File not found")
    resolved = resolve_under_uploads(rel)
    if resolved is None:
        abort(404, description="File not found")
    root, abs_path = resolved
    resized = _maybe_resized(abs_path)
    if resized is not None:
        resized.headers["X-Content-Type-Options"] = "nosniff"
        resized.headers["Cache-Control"] = "no-store"
        return resized
    return _send_resolved(root, abs_path, public=False)


def serve_authorized_consultant_file(partner_id: str, filename: str):
    if not can_read_consultant(str(partner_id)):
        abort(404, description="File not found")
    abs_path = resolve_consultant_file(str(partner_id), filename)
    if not abs_path:
        abort(404, description="File not found")
    folder = os.path.dirname(abs_path)
    resp = send_from_directory(folder, os.path.basename(abs_path))
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Cache-Control"] = "no-store"
    return resp
