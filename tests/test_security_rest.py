# -*- coding: utf-8 -*-
"""A3 leftovers: honest express contact, hidden full_sha, CSRF on browser forms, probot login limit."""
from __future__ import annotations

import json

import pytest


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("INSTANCE_PATH", str(tmp_path))
    monkeypatch.setenv("SECRET_KEY", "unit-security-rest")
    monkeypatch.setenv("SESSION_COOKIE_SECURE", "0")
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'vinor.db'}")
    monkeypatch.setenv("VINOR_DISABLE_SALES_COACH_NUDGE", "1")
    monkeypatch.setenv("VINOR_DISABLE_REACH", "1")
    monkeypatch.setenv("VINOR_DISABLE_CELEBRATION_SMS", "1")
    monkeypatch.setenv("VINOR_DISABLE_SMS_SCHEDULER", "1")
    monkeypatch.setenv("VINOR_OPTIMIZATION_SCHEDULER", "0")
    from app import create_app

    application = create_app()
    application.config.update(TESTING=True, WTF_CSRF_ENABLED=True)
    return application


@pytest.fixture
def client(app):
    return app.test_client()


def test_version_has_short_sha_only(client):
    resp = client.get("/version")
    assert resp.status_code == 200
    body = resp.get_json()
    assert "sha" in body
    assert "full_sha" not in body
    assert body["sha"] == "unknown" or (len(body["sha"]) == 7)


def test_express_contact_persists_and_rejects_missing_listing(client, app, monkeypatch):
    from app.utils.storage import load_consults

    monkeypatch.setattr(
        "app.api.express.load_express_lands_cached",
        lambda: [{"code": "EX100", "title": "زمین آزمایشی", "is_express": True}],
    )
    missing = client.post(
        "/api/express/NOPE/contact",
        json={"name": "علی", "phone": "09120001111", "message": "سلام"},
    )
    assert missing.status_code == 404
    assert missing.get_json()["success"] is False

    bad_phone = client.post(
        "/api/express/EX100/contact",
        json={"name": "علی", "phone": "123", "message": "سلام"},
    )
    assert bad_phone.status_code == 400
    assert bad_phone.get_json()["success"] is False

    ok = client.post(
        "/api/express/EX100/contact",
        json={"name": "علی", "phone": "09120001111", "message": "سلام"},
    )
    assert ok.status_code == 200
    body = ok.get_json()
    assert body["success"] is True
    saved = load_consults() or []
    assert any(c.get("phone") == "09120001111" and c.get("code") == "EX100" for c in saved)


def test_admin_login_post_requires_csrf(client):
    denied = client.post("/admin/login", data={"action": "send"})
    assert denied.status_code in (400, 302, 403)
    # token from the page
    page = client.get("/admin/login")
    html = page.get_data(as_text=True)
    import re

    token = re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)
    allowed = client.post("/admin/login", data={"action": "send", "csrf_token": token})
    # may fail SMS delivery, but must not fail CSRF
    assert allowed.status_code == 200


def test_partner_login_post_requires_csrf(client):
    denied = client.post("/express/partner/login", data={"phone": "09120001111"})
    assert denied.status_code in (400, 302, 403)
