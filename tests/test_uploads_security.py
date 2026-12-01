# -*- coding: utf-8 -*-
"""Path traversal and private /uploads must 404; public photos stay readable."""
from __future__ import annotations

import io
import os
import struct
import zlib
from pathlib import Path

import pytest


def _png() -> bytes:
    def chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    raw = b"\x00\xff\x00\x00"
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("INSTANCE_PATH", str(tmp_path))
    monkeypatch.setenv("SECRET_KEY", "unit-upload-security")
    monkeypatch.setenv("SESSION_COOKIE_SECURE", "0")
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'vinor.db'}")
    monkeypatch.setenv("VINOR_DISABLE_SALES_COACH_NUDGE", "1")
    monkeypatch.setenv("VINOR_DISABLE_REACH", "1")
    monkeypatch.setenv("VINOR_DISABLE_CELEBRATION_SMS", "1")
    monkeypatch.setenv("VINOR_DISABLE_SMS_SCHEDULER", "1")
    monkeypatch.setenv("VINOR_OPTIMIZATION_SCHEDULER", "0")
    from app import create_app

    application = create_app()
    upload = tmp_path / "uploads"
    upload.mkdir()
    application.config.update(
        TESTING=True,
        WTF_CSRF_ENABLED=False,
        UPLOAD_FOLDER=str(upload),
    )
    return application


@pytest.fixture
def client(app):
    return app.test_client()


@pytest.fixture
def layout(app):
    """Create public, private partner, avatar, and consultant files."""
    png = _png()
    upload = Path(app.config["UPLOAD_FOLDER"])
    public = upload / "listings" / "photo.png"
    public.parent.mkdir(parents=True, exist_ok=True)
    public.write_bytes(png)

    private = upload / "partner" / "09120001111" / "doc.png"
    private.parent.mkdir(parents=True, exist_ok=True)
    private.write_bytes(png)

    avatar = upload / "partner" / "avatars" / "09120001111" / "avatar.png"
    avatar.parent.mkdir(parents=True, exist_ok=True)
    avatar.write_bytes(png)

    data_uploads = Path(app.instance_path) / "data" / "uploads"
    data_uploads.mkdir(parents=True, exist_ok=True)
    (data_uploads / "public-data.png").write_bytes(png)

    consultant = Path(app.instance_path) / "data" / "consultant_private" / "42" / "national_id.png"
    consultant.parent.mkdir(parents=True, exist_ok=True)
    consultant.write_bytes(png)

    secret = Path(app.instance_path) / "secret.png"
    secret.write_bytes(png)

    return {
        "png": png,
        "public": public,
        "private": private,
        "avatar": avatar,
        "consultant": consultant,
        "secret": secret,
        "data_public": data_uploads / "public-data.png",
    }


def test_public_listing_photo_is_readable(client, layout):
    resp = client.get("/uploads/listings/photo.png")
    assert resp.status_code == 200
    assert resp.data[:8] == b"\x89PNG\r\n\x1a\n"


def test_public_listing_photo_resize_still_works(client, layout):
    resp = client.get("/uploads/listings/photo.png?w=16")
    assert resp.status_code == 200
    assert resp.headers.get("X-Content-Type-Options") == "nosniff" or resp.data


def test_public_avatar_is_readable(client, layout):
    resp = client.get("/uploads/partner/avatars/09120001111/avatar.png")
    assert resp.status_code == 200
    assert resp.data[:8] == b"\x89PNG\r\n\x1a\n"


def test_private_partner_file_is_not_public(client, layout):
    assert client.get("/uploads/partner/09120001111/doc.png").status_code == 404
    assert client.get("/uploads/partner/09120001111/doc.png?w=16").status_code == 404


def test_path_traversal_dotdot_is_404(client, layout):
    secret_name = layout["secret"].name
    # Escape from UPLOAD_FOLDER (= instance/uploads) toward instance/secret.png
    paths = [
        f"../{secret_name}",
        f"listings/../../{secret_name}",
        f"foo/../../../{secret_name}",
    ]
    for path in paths:
        assert client.get(f"/uploads/{path}").status_code == 404, path
        assert client.get(f"/uploads/{path}?w=16").status_code == 404, path


def test_path_traversal_to_consultant_private_is_404(client, layout):
    paths = [
        "../data/consultant_private/42/national_id.png",
        "listings/../../data/consultant_private/42/national_id.png",
    ]
    for path in paths:
        assert client.get(f"/uploads/{path}").status_code == 404, path
        assert client.get(f"/uploads/{path}?w=16").status_code == 404, path


def test_encoded_dotdot_and_slashes_are_404(client, layout):
    paths = [
        "%2e%2e/secret.png",
        "%2e%2e%2fsecret.png",
        "listings/%2e%2e/%2e%2e/secret.png",
        "..%2fsecret.png",
        "..%2f..%2fsecret.png",
        "foo%2f%2e%2e%2fsecret.png",
    ]
    for path in paths:
        assert client.get(f"/uploads/{path}").status_code == 404, path
        assert client.get(f"/uploads/{path}?w=16").status_code == 404, path


def test_absolute_and_encoded_absolute_paths_are_rejected(client, layout):
    from app.uploads_access import public_relpath

    abs_path = str(layout["secret"])
    assert public_relpath(abs_path) is None
    assert public_relpath("/etc/passwd") is None
    assert public_relpath("C:/Windows/win.ini") is None
    # HTTP: a leading-slash URL becomes // and may 308; never serve the file.
    for path in (abs_path.lstrip("/"), "C:/Windows/win.ini"):
        resp = client.get(f"/uploads/{path}")
        assert resp.status_code in (400, 404, 301, 308)
        assert resp.status_code != 200


def test_anonymous_private_route_is_404(client, layout):
    assert client.get("/private-uploads/partner/09120001111/doc.png").status_code == 404
    assert client.get("/consultant-private/42/national_id.png").status_code == 404


def test_owner_can_read_private_partner_file(client, layout):
    with client.session_transaction() as sess:
        sess["user_phone"] = "09120001111"
    resp = client.get("/private-uploads/partner/09120001111/doc.png")
    assert resp.status_code == 200
    assert resp.data[:8] == b"\x89PNG\r\n\x1a\n"
    assert "no-store" in (resp.headers.get("Cache-Control") or "")


def test_other_user_cannot_read_private_partner_file(client, layout):
    with client.session_transaction() as sess:
        sess["user_phone"] = "09120009999"
    assert client.get("/private-uploads/partner/09120001111/doc.png").status_code == 404


def test_admin_can_read_private_partner_and_consultant_files(client, layout):
    with client.session_transaction() as sess:
        sess["logged_in"] = True
        sess["username"] = "admin"
    partner = client.get("/private-uploads/partner/09120001111/doc.png")
    assert partner.status_code == 200
    consultant = client.get("/consultant-private/42/national_id.png")
    assert consultant.status_code == 200
    assert consultant.data[:8] == b"\x89PNG\r\n\x1a\n"


def test_data_dir_public_upload_still_works(client, layout):
    resp = client.get("/uploads/public-data.png")
    assert resp.status_code == 200
