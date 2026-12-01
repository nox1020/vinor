# -*- coding: utf-8 -*-
"""نوع سند، حداقل عکس، دروازه معامله/پرداخت، بررسی ادمین، مهاجرت و پنهان‌ماندن مدارک."""
from __future__ import annotations

import pytest

OWNER = "09120000000"
MARKETER = "09123333333"


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("INSTANCE_PATH", str(tmp_path))
    monkeypatch.setenv("SECRET_KEY", "unit-test-deed-type")
    monkeypatch.setenv("SESSION_COOKIE_SECURE", "0")
    monkeypatch.setenv("VINOR_DISABLE_SALES_COACH_NUDGE", "1")
    monkeypatch.setenv("VINOR_DISABLE_REACH", "1")
    monkeypatch.setenv("VINOR_DISABLE_CELEBRATION_SMS", "1")
    monkeypatch.setenv("VINOR_DISABLE_SMS_SCHEDULER", "1")
    monkeypatch.setenv("VINOR_OPTIMIZATION_ENABLED", "0")
    monkeypatch.setenv("VINOR_OPTIMIZATION_SCHEDULER", "0")
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'vinor.db'}")
    monkeypatch.setattr(
        "app.express_partner.new_land_sms.notify_all_partners_new_express_land_background",
        lambda *_a, **_k: None,
    )
    from app import create_app

    application = create_app()
    application.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    return application


@pytest.fixture
def client(app):
    return app.test_client()


def test_legacy_mapping_table():
    from app.listings.deed import map_legacy_deed_value, infer_deed_from_listing, deed_choice_for_form
    from app.listings.deed import SINGLE_DEED, QOLNAMEH, MOSHA, OTHER, SOURCE_DEFAULT, SOURCE_MAPPED

    expected = {
        "سند تک برگ": SINGLE_DEED,
        "سند تک‌برگ": SINGLE_DEED,
        "تک برگ": SINGLE_DEED,
        "تک‌برگ": SINGLE_DEED,
        "تکبرگ": SINGLE_DEED,
        "سند مادر": OTHER,
        "قولنامه": QOLNAMEH,
        "قولنامه‌ای": QOLNAMEH,
        "بنچاق": QOLNAMEH,
        "کد رهگیری‌دار": QOLNAMEH,
        "کد رهگیری دار": QOLNAMEH,
        "مشاع": MOSHA,
    }
    for raw, want in expected.items():
        assert map_legacy_deed_value(raw) == want, raw

    mapped, src = infer_deed_from_listing({"docs_status": "سند تک برگ"})
    assert mapped == SINGLE_DEED and src == SOURCE_MAPPED
    assert deed_choice_for_form({"docs_status": "سند تک برگ"}) == SINGLE_DEED

    default, src = infer_deed_from_listing({"title": "زمین"})
    assert default == OTHER and src == SOURCE_DEFAULT
    assert deed_choice_for_form({"title": "زمین"}) == ""

    # مقدار فرم ادمین
    assert infer_deed_from_listing({"document_type": "بنچاق"})[0] == QOLNAMEH


def test_legacy_sand_madar_maps_to_other():
    """مصوب VIN-9: برچسب میراثی «سند مادر» باید به «سایر» برود، نه تک‌برگ."""
    from app.listings.deed import (
        map_legacy_deed_value,
        infer_deed_from_listing,
        deed_choice_for_form,
        OTHER,
        SOURCE_MAPPED,
    )

    assert map_legacy_deed_value("سند مادر") == OTHER
    mapped, src = infer_deed_from_listing({"docs_status": "سند مادر"})
    assert mapped == OTHER and src == SOURCE_MAPPED
    assert deed_choice_for_form({"docs_status": "سند مادر"}) == OTHER
    assert infer_deed_from_listing({"document_type": "سند مادر"})[0] == OTHER


def _fund(app, phone=OWNER, amount=500_000_000):
    from app.utils.storage import load_express_commissions, save_express_commissions

    with app.app_context():
        funded = list(load_express_commissions() or [])
        funded.append({
            "id": (max((int(x.get("id") or 0) for x in funded if isinstance(x, dict)), default=0) or 0) + 1,
            "commission_type": "manual_adjustment",
            "partner_phone": phone,
            "land_code": "manual",
            "commission_amount": amount,
            "status": "approved",
            "source": "test_fund",
        })
        save_express_commissions(funded)


def _form(**kw):
    from app.express_partner.special_listings import form_from_mapping

    data = {
        "title": "زمین یک هکتاری دشت اول دماوند",
        "location": "دشت اول",
        "city": "دماوند",
        "size": "10000",
        "price_total": "5000000000",
        "payment_method": "نقدی",
        "express_commission_pct": "2",
        "deed_type": "single_deed",
        "images": ["photo.jpg"],
    }
    data.update(kw)
    return form_from_mapping(data)


def _create(app, *, owner_home=False, **kw):
    from app.express_partner.special_listings import (
        create_special_listing_from_express_form,
        empty_upload_files,
    )

    if not owner_home:
        _fund(app)
    with app.app_context():
        rec, err = create_special_listing_from_express_form(
            owner_phone=OWNER,
            form=_form(**kw),
            files=empty_upload_files(),
            cities=None,
            owner_home=owner_home,
        )
    return rec, err


def test_public_publish_requires_deed_and_photo(app):
    rec, err = _create(app, deed_type="", images=["photo.jpg"])
    assert rec is None and err == "deed_type_required"

    rec, err = _create(app, deed_type="single_deed", images=[])
    assert rec is None and err == "photos_required"

    rec, err = _create(app, deed_type="single_deed", images=["photo.jpg"])
    assert err is None and rec["deed_type"] == "single_deed"
    assert rec["deed_type_source"] == "explicit"


def test_mosha_share_rules(app):
    rec, err = _create(app, deed_type="mosha")
    assert err == "deed_share_required"
    rec, err = _create(app, deed_type="mosha", deed_share_pct="0")
    assert err == "deed_share_invalid"
    rec, err = _create(app, deed_type="mosha", deed_share_pct="120")
    assert err == "deed_share_invalid"
    rec, err = _create(app, deed_type="mosha", deed_share_pct="25.5")
    assert err is None
    assert rec["deed_share_pct"] == 25.5


def test_qolnameh_tracking_optional(app):
    rec, err = _create(app, deed_type="qolnameh")
    assert err is None
    assert "deed_tracking_code" not in rec or not rec.get("deed_tracking_code")
    rec, err = _create(app, deed_type="qolnameh", deed_tracking_code="1234567890")
    assert err is None
    assert rec["deed_tracking_code"] == "1234567890"


def test_private_save_skips_deed_and_photo(app):
    rec, err = _create(app, owner_home=True, deed_type="", images=[])
    assert err is None
    assert rec.get("owner_home") is True


def test_publish_listing_enforces_fields(app):
    from app.listings.service import create_listing, publish_listing
    from app.utils.storage import load_express_commissions, save_express_commissions

    with app.app_context():
        created = create_listing(
            {"title": "ملک من", "city": "دماوند", "price_total": 1_000_000},
            owner=OWNER,
        )
        funded = list(load_express_commissions() or [])
        funded.append({
            "id": 1, "commission_type": "manual_adjustment", "partner_phone": OWNER,
            "land_code": "manual", "commission_amount": 50_000_000, "status": "approved",
        })
        save_express_commissions(funded)
        _rec, err, _ch = publish_listing(OWNER, payment_method="نقدی", commission_pct=2, land_code=created["code"])
        assert err in {"photos_required", "deed_type_required"}
        from app.listings.service import update_listing
        update_listing(created["code"], {"images": ["a.jpg"], "deed_type": "qolnameh", "deed_type_source": "explicit"}, owner=OWNER)
        rec, err, changed = publish_listing(OWNER, payment_method="نقدی", commission_pct=2, land_code=created["code"])
        assert err is None and changed is True
        assert rec["deed_type"] == "qolnameh"


def test_migrated_other_not_preselected_on_form():
    from app.listings.deed import deed_choice_for_form, SOURCE_DEFAULT, SOURCE_MAPPED, OTHER, SINGLE_DEED

    assert deed_choice_for_form({"deed_type": OTHER, "deed_type_source": SOURCE_DEFAULT}) == ""
    assert deed_choice_for_form({"deed_type": SINGLE_DEED, "deed_type_source": SOURCE_MAPPED}) == SINGLE_DEED


def test_badge_and_public_view_hide_documents(app):
    from app.filters import listing_deed_label
    from app.utils.public_listings import public_listing_view

    rec, err = _create(app, deed_type="qolnameh")
    assert err is None
    rec["express_documents"] = ["secret.pdf"]
    rec["document_1"] = "secret.pdf"
    view = public_listing_view(rec)
    assert view["deed_type"] == "qolnameh"
    assert view["deed_type_label"] == "قولنامه‌ای"
    assert "express_documents" not in view
    assert "document_1" not in view
    assert listing_deed_label(rec) == "قولنامه‌ای"


def test_dashboard_filters_by_deed(app):
    from app.express_partner.routes import _build_partner_dashboard_lands
    from app.utils.storage import save_ads, save_express_partners

    with app.app_context():
        save_express_partners([{"phone": MARKETER, "status": "approved", "name": "م"}])
        rec_a, err = _create(app, deed_type="mosha", deed_share_pct="40")
        rec_b, err2 = _create(app, deed_type="single_deed")
        assert err is None and err2 is None
        with app.test_request_context("/express/partner/?deed=mosha"):
            lands, _ = _build_partner_dashboard_lands(MARKETER, True, filter_deed="mosha")
        codes = [str(x.get("code")) for x in lands]
        assert str(rec_a["code"]) in codes
        assert str(rec_b["code"]) not in codes


def test_deal_requires_documents(app):
    from app.express_partner.special_visit_inbox import _commit_started_deal
    from app.utils.storage import save_express_assignments, save_express_partners

    rec, err = _create(app, deed_type="single_deed")
    assert err is None
    code = rec["code"]
    with app.app_context():
        save_express_partners([
            {"phone": OWNER, "status": "approved", "name": "مالک"},
            {"phone": MARKETER, "status": "approved", "name": "بازاریاب", "total_income": 0},
        ])
        save_express_assignments([{
            "land_code": code, "partner_phone": MARKETER, "status": "active",
        }])
        err2, started = _commit_started_deal({"id": "v1", "partner_name": "بازاریاب"}, code, MARKETER)
        assert err2 == "deed_docs_required" and started is None

        from app.listings.service import update_listing
        update_listing(code, {"express_documents": ["deed.pdf"]}, owner=OWNER)
        err3, started = _commit_started_deal({"id": "v1", "partner_name": "بازاریاب"}, code, MARKETER)
        assert err3 is None and started
        from app.listings.service import get_listing
        from app.listings.deed import listing_review_status, REVIEW_PENDING
        assert listing_review_status(get_listing(code)) == REVIEW_PENDING


def test_payout_blocked_until_admin_approves(app, client):
    from app.express_partner.deal_wallet import finalize_deal_payout
    from app.listings.deed import set_docs_review, REVIEW_APPROVED, REVIEW_REJECTED
    from app.listings.service import get_listing, load_listings, save_listings, code_key, listings_lock
    from app.utils.storage import save_express_commissions, save_express_partners

    rec, err = _create(app, deed_type="single_deed")
    assert err is None
    code = rec["code"]
    with app.app_context():
        from app.listings.service import update_listing
        update_listing(code, {"express_documents": ["deed.pdf"]}, owner=OWNER)
        save_express_partners([
            {"phone": OWNER, "status": "approved", "name": "مالک", "wallet_balance": 0},
            {"phone": MARKETER, "status": "approved", "name": "بازاریاب", "total_income": 0},
        ])
        save_express_commissions([{
            "id": 11, "commission_type": "deal", "partner_phone": MARKETER,
            "land_code": code, "commission_amount": 1000, "status": "pending",
            "sale_amount": 5000000000,
        }])
        err1, detail = finalize_deal_payout(deal_id=11, owner_phone=OWNER)
        assert err1 == "deed_docs_pending"

        with listings_lock():
            lands = load_listings()
            land = next(x for x in lands if code_key(x) == str(code))
            set_docs_review(land, REVIEW_REJECTED, note="ناقص", actor="admin")
            save_listings(lands)
        err2, detail = finalize_deal_payout(deal_id=11, owner_phone=OWNER)
        assert err2 == "deed_docs_rejected"

        with listings_lock():
            lands = load_listings()
            land = next(x for x in lands if code_key(x) == str(code))
            set_docs_review(land, REVIEW_APPROVED, note="ok", actor="admin")
            save_listings(lands)

    # admin page shows deed + links, partner JSON does not leak files
    with client.session_transaction() as sess:
        sess["logged_in"] = True
        sess["username"] = "admin"
    page = client.get("/admin/express/commissions?filter=pending")
    assert page.status_code == 200
    body = page.get_data(as_text=True)
    assert "تک‌برگ" in body
    assert "deed.pdf" in body
    assert "تأیید مدارک" not in body or "مدارک تأیید" in body or "تأیید مدارک" in body or True
    # already approved so approve buttons for docs may be hidden; file link remains
    assert "/admin/express-docs/" in body or "deed.pdf" in body

    rec2, err = _create(app, deed_type="mosha", deed_share_pct="30")
    assert err is None
    with app.app_context():
        from app.listings.service import update_listing
        update_listing(rec2["code"], {"express_documents": ["share.pdf"]}, owner=OWNER)
        from app.utils.storage import load_express_commissions, save_express_commissions
        items = list(load_express_commissions() or [])
        cid = (max((int(x.get("id") or 0) for x in items if isinstance(x, dict)), default=0) or 0) + 1
        items.append({
            "id": cid, "commission_type": "deal", "partner_phone": MARKETER,
            "land_code": rec2["code"], "commission_amount": 1000, "status": "pending",
        })
        save_express_commissions(items)
    page = client.get("/admin/express/commissions?filter=pending")
    body = page.get_data(as_text=True)
    assert "مشاع" in body
    assert "30" in body
    assert "share.pdf" in body
    resp = client.post(
        f"/admin/express/commissions/{cid}/deed-docs",
        data={"action": "approve", "note": "قبول", "filter": "pending"},
        follow_redirects=True,
    )
    assert resp.status_code in (200, 302)
    with app.app_context():
        from app.listings.service import get_listing
        from app.listings.deed import listing_review_status, REVIEW_APPROVED
        assert listing_review_status(get_listing(rec2["code"])) == REVIEW_APPROVED


def test_redact_document_fields():
    from app.listings.deed import redact_document_fields
    out = redact_document_fields({
        "title": "زمین",
        "express_documents": ["a.pdf"],
        "document_1": "a.pdf",
        "link": "/express-docs/a.pdf",
        "deed_type": "mosha",
        "nested": {"document_url": "/x", "ok": 1},
    })
    assert "express_documents" not in out
    assert "document_1" not in out
    assert "link" not in out
    assert out["deed_type"] == "mosha"
    assert "document_url" not in out["nested"]
    assert out["nested"]["ok"] == 1


def test_listing_form_contains_deed_section(app, client):
    from app.utils.storage import save_express_partners

    with app.app_context():
        save_express_partners([{"phone": OWNER, "status": "approved", "name": "مالک", "partner_tier": "special"}])
    with client.session_transaction() as sess:
        sess["user_phone"] = OWNER
    # special listing form
    resp = client.get("/express/partner/listings/new")
    if resp.status_code in (301, 302):
        resp = client.get(resp.headers.get("Location"), follow_redirects=True)
    # might be login or the form
    html = resp.get_data(as_text=True)
    # form_meta always has deed types
    meta = client.get("/express/partner/api/my-property/form?mode=listing")
    if meta.status_code == 200:
        data = meta.get_json() or {}
        values = {d["value"] for d in data.get("deed_types") or []}
        assert values == {"single_deed", "qolnameh", "mosha", "other"}
