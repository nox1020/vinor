# -*- coding: utf-8 -*-
"""توقف انتشار باید هر کپی ملک را خصوصی کند و جزئیات را منتشر نشان ندهد."""
from __future__ import annotations

from app.express_partner.special_listings import (
    apply_owner_publish,
    apply_owner_unpublish,
    detail_sale_flag,
    publish_terms,
    resolve_listing_for_viewer,
    unpublished_owner_home_only,
)


def _published(code="4", owner="09120000000", **extra):
    row = {
        "code": code,
        "owner": owner,
        "source": "my_property_published",
        "is_express": True,
        "public": True,
        "owner_home": False,
        "images": ["a.jpg"],
        "deed_type": "other",
        "deed_type_source": "explicit",
        "express_documents": ["deed.pdf"],
        "deed_docs_review": "approved",
        "extras": {
            "published_for_sale": True,
            "listed_by_owner": True,
            "owner_home": False,
        },
    }
    row.update(extra)
    return row


def test_unpublish_clears_every_owned_copy_and_keeps_payment():
    first = _published()
    first["payment_method"] = "توافقی"
    first["extras"]["express_commission_pct"] = 0
    second = _published(is_express=True)
    other = _published(owner="09121111111")
    items = [first, second, other]
    rec, err, changed = apply_owner_unpublish(items, "989120000000", "4")
    assert err is None
    assert changed is True
    assert rec is first
    for row in (first, second):
        assert row["is_express"] is False
        assert row["public"] is False
        assert row["source"] == "my_property"
        assert row["extras"]["published_for_sale"] is False
        assert detail_sale_flag(row) is False
    assert first["payment_method"] == "توافقی"
    assert first["extras"]["express_commission_pct"] == 0
    assert other["is_express"] is True
    assert detail_sale_flag(other) is True


def test_unpublish_blank_or_foreign_code_is_not_found():
    items = [_published()]
    assert apply_owner_unpublish(items, "09120000000", "")[1] == "not_found"
    assert apply_owner_unpublish(items, "09123333333", "4")[1] == "not_found"
    assert items[0]["is_express"] is True


def test_second_unpublish_does_not_mark_a_change():
    items = [_published()]
    apply_owner_unpublish(items, "09120000000", "4")
    _rec, err, changed = apply_owner_unpublish(items, "۰۹۱۲۰۰۰۰۰۰۰", "4")
    assert err is None
    assert changed is False


def test_owner_detail_sees_private_row_not_a_live_duplicate():
    private = _published()
    apply_owner_unpublish([private], "09120000000", "4")
    live = _published()
    land, mode = resolve_listing_for_viewer([private, live], "4", "09120000000")
    assert mode == "owner"
    assert land is live
    assert detail_sale_flag(land) is True
    apply_owner_unpublish([private, live], "09120000000", "4")
    land, mode = resolve_listing_for_viewer([private, live], "4", "+98 912 000 0000")
    assert mode == "owner"
    assert detail_sale_flag(land) is False
    assert resolve_listing_for_viewer([private, live], "4", "09121111111")[0] is None
    assert unpublished_owner_home_only([private, live], "4") is True


def test_public_express_ad_stays_visible_and_flagged_on():
    ad = {
        "code": "9",
        "owner": "09124444444",
        "is_express": True,
        "public": True,
        "source": "express",
        "extras": {},
    }
    land, mode = resolve_listing_for_viewer([ad], "9", "09125555555")
    assert mode == "public"
    assert land is ad
    assert detail_sale_flag(ad) is True
    assert unpublished_owner_home_only([ad], "9") is False


def _private(code="4", owner="09120000000", **extra):
    row = {
        "code": code,
        "owner": owner,
        "source": "my_property",
        "is_express": False,
        "public": False,
        "owner_home": True,
        "price_total": 1_000_000,
        "images": ["a.jpg"],
        "deed_type": "other",
        "deed_type_source": "explicit",
        "express_documents": ["deed.pdf"],
        "deed_docs_review": "approved",
        "extras": {
            "published_for_sale": False,
            "listed_by_owner": True,
            "owner_home": True,
        },
    }
    row.update(extra)
    return row


def test_publish_terms_allow_zero_and_reject_out_of_range():
    method, pct, err = publish_terms("نقدی", "0")
    assert err is None
    assert method == "نقدی"
    assert pct == 0
    assert publish_terms("نقدی", "-1")[2] == "invalid_commission"
    assert publish_terms("نقدی", "101")[2] == "invalid_commission"
    assert publish_terms("", "2")[2] == "payment_required"


def test_publish_updates_every_owned_copy_and_leaves_others():
    first = _private()
    second = _private(is_express=True)
    other = _private(owner="09121111111")
    stranger = {
        "code": "4",
        "owner": "09123333333",
        "source": "express",
        "is_express": True,
        "public": True,
        "extras": {},
    }
    rec, err, changed = apply_owner_publish(
        [first, second, other, stranger],
        "989120000000",
        "4",
        payment_method="توافقی",
        commission_pct=0,
    )
    assert err is None and changed is True
    assert rec is first
    for row in (first, second):
        assert row["extras"]["published_for_sale"] is True
        assert row["source"] == "my_property_published"
        assert row["payment_method"] == "توافقی"
        assert row["extras"]["express_commission_pct"] == 0
    assert other["extras"]["published_for_sale"] is False
    assert stranger.get("source") == "express"
    again, again_err, again_changed = apply_owner_publish(
        [first, second],
        "09120000000",
        "4",
        payment_method="نقدی",
        commission_pct=2,
    )
    assert again_err == "already_published"
    assert again_changed is False
    assert again["payment_method"] == "توافقی"


def test_listing_detail_has_publish_form_without_stop():
    from pathlib import Path

    text = Path("app/express_partner/templates/express_partner/listing_detail_native.html").read_text(encoding="utf-8")
    assert "انتشار برای فروش" in text
    assert "توقف انتشار فروش" not in text


def test_stop_regular_express_listing_and_publish_again(tmp_path, monkeypatch):
    monkeypatch.setenv("INSTANCE_PATH", str(tmp_path))
    monkeypatch.setenv("SECRET_KEY", "unit-owner-home")
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'vinor.db'}")
    # This is the shape produced by the public listing form, without owner_home.
    ad = {"code": "9", "owner": "09120000000", "is_express": True,
          "ad_type": "express", "status": "approved", "price_total": 1000000,
          "payment_method": "توافقی", "images": ["photo.jpg"],
          "deed_type": "other", "deed_type_source": "explicit",
          "extras": {"listed_by_special": True, "express_commission_pct": 2}}
    rec, err, changed = apply_owner_unpublish([ad], "09120000000", "9")
    assert err is None and changed is True
    assert rec is ad
    assert detail_sale_flag(ad) is False
    assert ad["is_express"] is False
    assert ad["payment_method"] == "توافقی"
    assert ad["images"] == ["photo.jpg"]
    assert ad["extras"]["express_commission_pct"] == 2
    assert resolve_listing_for_viewer([ad], "9", "09121111111")[0] is None
    assert apply_owner_unpublish([ad], "09120000000", "9")[2] is False
    from app import create_app
    from app.utils.storage import save_express_commissions
    application = create_app()
    with application.app_context():
        save_express_commissions([{
            "id": 1,
            "commission_type": "manual_adjustment",
            "partner_phone": "09120000000",
            "land_code": "manual",
            "commission_amount": 5_000_000,
            "status": "approved",
            "source": "test_fund",
        }])
        rec, err, changed = apply_owner_publish(
            [ad], "09120000000", "9", payment_method="توافقی", commission_pct=2)
    assert err is None and changed is True
    assert detail_sale_flag(rec) is True


def test_stop_express_duplicate_preserves_other_owners():
    home = _published()
    duplicate = {"code": "4", "owner": "09120000000", "is_express": True, "extras": {}}
    foreign = {"code": "4", "owner": "09123333333", "is_express": True, "extras": {}}
    items = [home, duplicate, foreign]
    _, err, changed = apply_owner_unpublish(items, "09120000000", "4")
    assert err is None and changed is True
    assert home["is_express"] is False
    assert duplicate["is_express"] is False
    assert foreign["is_express"] is True
    assert apply_owner_unpublish([foreign], "09120000000", "4")[1] == "not_found"


def test_management_card_marks_regular_express_listing_published(monkeypatch):
    from flask import Flask
    from app.express_partner import special_listings, apk_native
    from app.express_partner.my_property import property_cards

    ad = {"code": "9", "owner": "09120000000", "is_express": True, "extras": {}}
    monkeypatch.setattr(special_listings, "listings_owned_home", lambda phone: [])
    monkeypatch.setattr(special_listings, "listings_owned_by", lambda phone: [ad])
    monkeypatch.setattr(apk_native, "land_card", lambda land: {"code": land["code"]})
    with Flask(__name__).test_request_context():
        card = property_cards("09120000000")[0]
    assert card["published_for_sale"] is True
    assert card["badge_label"] == "منتشرشده"
