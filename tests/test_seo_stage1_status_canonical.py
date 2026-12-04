# -*- coding: utf-8 -*-
"""SEO stage 1: real 404/410 for missing listings and paths, /partners self-canonical,
sitemap without noindex pages."""
from __future__ import annotations

import pytest
from flask import Flask


@pytest.fixture
def client(tmp_path, monkeypatch):
    for k, v in {
        "INSTANCE_PATH": str(tmp_path), "SECRET_KEY": "unit-seo-stage1", "SESSION_COOKIE_SECURE": "0",
        "VINOR_DISABLE_SMS_SCHEDULER": "1", "VINOR_DISABLE_REACH": "1", "VINOR_OPTIMIZATION_SCHEDULER": "0",
        "DATABASE_URL": f"sqlite:///{tmp_path / 'v.db'}",
    }.items():
        monkeypatch.setenv(k, v)
    from app import create_app

    a = create_app()
    a.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    return a.test_client()


def _title(resp):
    import re

    m = re.search(r"<title>(.*?)</title>", resp.get_data(as_text=True), re.S)
    return (m.group(1).strip() if m else None)


def test_unknown_listing_is_404_not_redirect(client):
    r = client.get("/express/partner/lands/NO-SUCH-CODE-999999")
    assert r.status_code == 404
    assert "Location" not in r.headers
    assert "noindex" in r.headers.get("X-Robots-Tag", "")
    # same dashboard body as the old redirect target (no new copy)
    assert _title(r) == _title(client.get("/express/partner/home"))


def test_unavailable_listing_is_410(client, monkeypatch):
    import app.express_partner.land_chat_detail as lcd

    monkeypatch.setattr(lcd, "native_listing_detail_payload", lambda code, source_hint="": {"ok": False})
    monkeypatch.setattr(lcd, "land_unavailable_message", lambda code: lcd.LAND_UNAVAILABLE_MESSAGE)
    r = client.get("/express/partner/lands/GONE1")
    assert r.status_code == 410
    assert "Location" not in r.headers


def test_unknown_guest_path_is_404_not_redirect(client):
    r = client.get("/no-such-page-xyz")
    assert r.status_code == 404
    assert "Location" not in r.headers
    assert "noindex" in r.headers.get("X-Robots-Tag", "")


def test_known_private_path_still_redirects_guest(client):
    r = client.get("/my-lands")
    assert r.status_code in (301, 302)


def test_partners_canonical_is_self(client):
    html = client.get("/partners").get_data(as_text=True)
    assert '<link rel="canonical" href="https://vinor.ir/partners">' in html


def test_sitemap_has_no_noindex_pages(monkeypatch):
    from app.utils.seo import build_sitemap_entries, should_noindex_path
    from urllib.parse import urlparse

    monkeypatch.setattr("app.utils.seo._homepage_lastmod", lambda: "2026-01-01")
    monkeypatch.setattr("app.utils.storage.load_express_lands_cached", lambda app=None: [])
    from app import create_app  # noqa: F401  (blueprints for url_for)

    locs = [e["loc"] for e in build_sitemap_entries(Flask(__name__))]
    assert not any(l.endswith("/express/partner/levels") for l in locs)
    for loc in locs:
        assert not should_noindex_path(urlparse(loc).path or "/"), loc


def test_live_style_sitemap_from_app(client):
    body = client.get("/sitemap.xml").get_data(as_text=True)
    assert "/express/partner/levels" not in body
    assert "<loc>https://vinor.ir/partners</loc>" in body
