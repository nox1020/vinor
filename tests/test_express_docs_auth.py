# -*- coding: utf-8 -*-
""" /express-docs/<filename> is only for the listing owner and admins. """
from __future__ import annotations

import json
from pathlib import Path

import pytest
from werkzeug.http import parse_options_header

from app.utils.public_listings import public_listing_view
from app.utils.storage import save_ads

OWNER = "09120000001"
OTHER = "09120000002"
FILENAME = "101_20261129120000000000_deed.pdf"
PDF_BYTES = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n%%EOF\n"


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("INSTANCE_PATH", str(tmp_path))
    monkeypatch.setenv("SECRET_KEY", "unit-express-docs-auth")
    monkeypatch.setenv("SESSION_COOKIE_SECURE", "0")
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'vinor.db'}")
    monkeypatch.setenv("VINOR_DISABLE_SALES_COACH_NUDGE", "1")
    monkeypatch.setenv("VINOR_DISABLE_REACH", "1")
    monkeypatch.setenv("VINOR_DISABLE_CELEBRATION_SMS", "1")
    monkeypatch.setenv("VINOR_DISABLE_SMS_SCHEDULER", "1")
    monkeypatch.setenv("VINOR_OPTIMIZATION_SCHEDULER", "0")
    from app import create_app

    application = create_app()
    application.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    return application


@pytest.fixture
def client(app):
    return app.test_client()


@pytest.fixture
def docs_dir(app):
    path = Path(app.instance_path) / "data" / "express_docs"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _write_listing_doc(app, docs_dir: Path, *, filename: str = FILENAME, owner: str = OWNER):
    (docs_dir / filename).write_bytes(PDF_BYTES)
    with app.app_context():
        save_ads([
            {
                "code": "101",
                "title": "ملک تست",
                "owner": owner,
                "is_express": True,
                "public": True,
                "express_documents": [filename],
                "price_total": "1000000000",
                "city": "تهران",
            }
        ])


def _headers(resp):
    return {k.lower(): v for k, v in resp.headers.items()}


def test_anonymous_gets_404(app, client, docs_dir):
    _write_listing_doc(app, docs_dir)
    resp = client.get(f"/express-docs/{FILENAME}")
    assert resp.status_code == 404
    assert PDF_BYTES not in (resp.data or b"")


def test_other_logged_in_user_gets_404(app, client, docs_dir):
    _write_listing_doc(app, docs_dir)
    with client.session_transaction() as sess:
        sess["user_phone"] = OTHER
    resp = client.get(f"/express-docs/{FILENAME}")
    assert resp.status_code == 404
    assert PDF_BYTES not in (resp.data or b"")


def test_owner_gets_200_with_private_headers(app, client, docs_dir):
    _write_listing_doc(app, docs_dir)
    with client.session_transaction() as sess:
        sess["user_phone"] = OWNER
    resp = client.get(f"/express-docs/{FILENAME}")
    assert resp.status_code == 200
    assert resp.data.startswith(b"%PDF")
    headers = _headers(resp)
    assert "private" in headers.get("cache-control", "")
    assert "no-store" in headers.get("cache-control", "")
    assert headers.get("x-content-type-options") == "nosniff"
    disp, params = parse_options_header(headers.get("content-disposition", ""))
    assert disp == "inline"
    assert (params.get("filename") or "").endswith(".pdf") or "filename" in headers.get("content-disposition", "")


def test_admin_gets_200(app, client, docs_dir):
    _write_listing_doc(app, docs_dir)
    with client.session_transaction() as sess:
        sess["logged_in"] = True
        sess["admin_phone"] = "09120000000"
    resp = client.get(f"/express-docs/{FILENAME}")
    assert resp.status_code == 200
    assert resp.data.startswith(b"%PDF")
    headers = _headers(resp)
    assert headers.get("x-content-type-options") == "nosniff"
    assert "no-store" in headers.get("cache-control", "")


def test_admin_route_requires_login_and_serves_admin(app, client, docs_dir):
    _write_listing_doc(app, docs_dir)
    anon = client.get(f"/admin/express-docs/{FILENAME}")
    assert anon.status_code in (302, 401, 404)
    if anon.status_code == 302:
        assert "/admin/login" in (anon.headers.get("Location") or "")
    with client.session_transaction() as sess:
        sess["logged_in"] = True
    resp = client.get(f"/admin/express-docs/{FILENAME}")
    assert resp.status_code == 200
    assert resp.data.startswith(b"%PDF")


@pytest.mark.parametrize(
    "name",
    [
        "../lands.json",
        "..%2Flands.json",
        "..\\lands.json",
        "....//lands.json",
        FILENAME + "/../lands.json",
    ],
)
def test_traversal_gets_404(app, client, docs_dir, name):
    _write_listing_doc(app, docs_dir)
    secret = Path(app.instance_path) / "data" / "lands.json"
    secret.parent.mkdir(parents=True, exist_ok=True)
    if not secret.is_file():
        secret.write_text("[]", encoding="utf-8")
    with client.session_transaction() as sess:
        sess["logged_in"] = True
    resp = client.get(f"/express-docs/{name}")
    # Traversal may 404 in the view, or be normalized away from the route.
    assert resp.status_code in (400, 404, 302)
    body = resp.data or b""
    assert body != PDF_BYTES
    assert b"express_documents" not in body


def test_draft_visible_to_uploader_not_other(app, client, docs_dir):
    draft_name = "draft_20261129120000000000_id.jpg"
    (docs_dir / draft_name).write_bytes(b"\xff\xd8\xff\xd9")
    with app.app_context():
        from app.express_docs import _write_meta

        _write_meta({draft_name: {"phone": OWNER, "role": "user"}})
    with client.session_transaction() as sess:
        sess["user_phone"] = OTHER
    assert client.get(f"/express-docs/{draft_name}").status_code == 404
    with client.session_transaction() as sess:
        sess["user_phone"] = OWNER
    resp = client.get(f"/express-docs/{draft_name}")
    assert resp.status_code == 200
    disp, _ = parse_options_header(_headers(resp).get("content-disposition", ""))
    assert disp == "inline"


def test_non_previewable_type_is_attachment(app, client, docs_dir):
    name = "101_20261129120000000000_notes.bin"
    (docs_dir / name).write_bytes(b"secret-bin")
    with app.app_context():
        save_ads([
            {
                "code": "101",
                "owner": OWNER,
                "is_express": True,
                "express_documents": [name],
            }
        ])
    with client.session_transaction() as sess:
        sess["user_phone"] = OWNER
    resp = client.get(f"/express-docs/{name}")
    assert resp.status_code == 200
    disp, _ = parse_options_header(_headers(resp).get("content-disposition", ""))
    assert disp == "attachment"


def test_missing_file_is_404_even_for_owner(app, client, docs_dir):
    with app.app_context():
        save_ads([
            {
                "code": "101",
                "owner": OWNER,
                "is_express": True,
                "express_documents": ["101_20261129120000000000_missing.pdf"],
            }
        ])
    with client.session_transaction() as sess:
        sess["user_phone"] = OWNER
    assert client.get("/express-docs/101_20261129120000000000_missing.pdf").status_code == 404


def test_public_listing_api_does_not_expose_documents(app, client, docs_dir):
    _write_listing_doc(app, docs_dir)
    with app.app_context():
        from app.listings.service import get_listing

        land = get_listing("101")
        view = public_listing_view(land)
        assert "express_documents" not in view
        dumped = json.dumps(view, ensure_ascii=False)
        assert FILENAME not in dumped
        assert "express-docs" not in dumped
    listing = client.get("/api/express/101")
    # Public API may 200 or 404 depending on visibility rules; never leak the filename.
    body = listing.get_data(as_text=True)
    assert FILENAME not in body
    assert "express-docs" not in body
    if listing.status_code == 200 and listing.is_json:
        payload = listing.get_json()
        raw = json.dumps(payload, ensure_ascii=False)
        assert "express_documents" not in raw
        assert FILENAME not in raw


def test_instance_path_is_not_a_static_route(app, client, docs_dir):
    _write_listing_doc(app, docs_dir)
    with client.session_transaction() as sess:
        sess["user_phone"] = OWNER
        sess["logged_in"] = True
    for url in (
        "/instance/data/express_docs/" + FILENAME,
        "/data/express_docs/" + FILENAME,
        "/static/../instance/data/express_docs/" + FILENAME,
        "/uploads/" + FILENAME,
    ):
        resp = client.get(url)
        assert resp.status_code != 200 or (resp.data or b"") != PDF_BYTES
        assert (resp.data or b"") != PDF_BYTES
