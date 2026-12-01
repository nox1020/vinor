# -*- coding: utf-8 -*-
"""Admin login: no SMS on GET, 6-digit codes, rate-limit and lockout."""
from __future__ import annotations

import pytest

from app.auth.otp.providers.base import OTPDeliveryResult


SMS_OK = OTPDeliveryResult(success=True, provider="sms")


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("INSTANCE_PATH", str(tmp_path))
    monkeypatch.setenv("SECRET_KEY", "unit-admin-otp")
    monkeypatch.setenv("VINOR_OTP_HMAC_SECRET", "unit-admin-otp-hmac")
    monkeypatch.setenv("SESSION_COOKIE_SECURE", "0")
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'vinor.db'}")
    monkeypatch.setenv("VINOR_DISABLE_SALES_COACH_NUDGE", "1")
    monkeypatch.setenv("VINOR_DISABLE_REACH", "1")
    monkeypatch.setenv("VINOR_DISABLE_CELEBRATION_SMS", "1")
    monkeypatch.setenv("VINOR_DISABLE_SMS_SCHEDULER", "1")
    monkeypatch.setenv("VINOR_OPTIMIZATION_SCHEDULER", "0")
    monkeypatch.setenv("VINOR_OTP_SMS_ENABLED", "1")
    monkeypatch.setenv("VINOR_ADMIN_OTP_DIGITS", "6")
    monkeypatch.setenv("VINOR_ADMIN_OTP_RESEND_COOLDOWN_SECONDS", "1")
    from app import create_app

    application = create_app()
    application.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    return application


@pytest.fixture
def client(app):
    return app.test_client()


def test_admin_otp_digits_default_is_six():
    from app.auth.otp.config import admin_otp_digits, otp_digits

    assert admin_otp_digits() == 6
    assert otp_digits() == 5


def test_get_admin_login_does_not_send_sms(client, monkeypatch):
    sent = []

    def _boom(*args, **kwargs):
        sent.append(1)
        raise AssertionError("GET must not dispatch an OTP SMS")

    monkeypatch.setattr("app.auth.otp.dispatch.dispatch_otp", _boom)
    resp = client.get("/admin/login")
    assert resp.status_code == 200
    assert sent == []
    body = resp.get_data(as_text=True)
    assert 'name="otp_code"' in body
    assert 'maxlength="6"' in body
    assert 'value="send"' in body


def test_post_send_issues_six_digit_code_and_verify_works(client, monkeypatch):
    issued = []

    def fake_generate(n):
        issued.append(n)
        return "654321"

    monkeypatch.setattr("app.auth.otp.service.generate_otp", fake_generate)
    monkeypatch.setattr("app.auth.otp.dispatch.dispatch_otp", lambda *a, **k: SMS_OK)
    # cooldown may still be 0
    send = client.post("/admin/login", data={"action": "send"}, environ_base={"REMOTE_ADDR": "203.0.113.10"})
    assert send.status_code == 200
    assert issued == [6]

    bad5 = client.post(
        "/admin/login",
        data={"otp_code": "54321"},
        environ_base={"REMOTE_ADDR": "203.0.113.10"},
    )
    assert bad5.status_code == 200
    assert "کد ورود اشتباه است" in bad5.get_data(as_text=True)

    ok = client.post(
        "/admin/login",
        data={"otp_code": "654321"},
        environ_base={"REMOTE_ADDR": "203.0.113.10"},
    )
    assert ok.status_code in (302, 303)
    assert "/admin" in (ok.headers.get("Location") or "")


def test_admin_send_is_rate_limited_per_phone(client, monkeypatch):
    monkeypatch.setenv("VINOR_OTP_PHONE_HOURLY_LIMIT", "1")
    monkeypatch.setattr("app.auth.otp.service.otp_phone_hourly_limit", lambda: 1)
    monkeypatch.setattr("app.auth.otp.service.admin_otp_resend_cooldown_seconds", lambda: 0)

    monkeypatch.setattr("app.auth.otp.service.generate_otp", lambda n: "111111")
    monkeypatch.setattr("app.auth.otp.dispatch.dispatch_otp", lambda *a, **k: SMS_OK)

    first = client.post("/admin/login", data={"action": "send"}, environ_base={"REMOTE_ADDR": "203.0.113.20"})
    assert first.status_code == 200
    assert "با اشتیاق منتظرتیم" in first.get_data(as_text=True)

    second = client.post("/admin/login", data={"action": "send"}, environ_base={"REMOTE_ADDR": "203.0.113.20"})
    assert second.status_code == 200
    body = second.get_data(as_text=True)
    # Either cooldown flash or generic send failure from rate-limit.
    assert ("ارسال کد ممکن نشد" in body) or ("امکان ارسال مجدد" in body) or ("تعداد تلاش" in body)


def test_admin_lockout_after_repeated_wrong_codes(client, monkeypatch):
    monkeypatch.setenv("VINOR_OTP_LOCKOUT_FAILURES", "3")
    monkeypatch.setenv("VINOR_OTP_LOCKOUT_SECONDS", "600")
    from app.auth.otp import config as otp_config

    monkeypatch.setattr(otp_config, "otp_lockout_failures", lambda: 3)
    monkeypatch.setattr(otp_config, "otp_lockout_seconds", lambda: 600)
    monkeypatch.setattr("app.auth.otp.service.generate_otp", lambda n: "222222")
    monkeypatch.setattr("app.auth.otp.dispatch.dispatch_otp", lambda *a, **k: SMS_OK)

    env = {"REMOTE_ADDR": "203.0.113.30"}
    assert client.post("/admin/login", data={"action": "send"}, environ_base=env).status_code == 200

    for _ in range(3):
        r = client.post("/admin/login", data={"otp_code": "000000"}, environ_base=env)
        assert r.status_code == 200

    locked = client.post("/admin/login", data={"otp_code": "222222"}, environ_base=env)
    body = locked.get_data(as_text=True)
    assert locked.status_code == 200
    assert "تعداد تلاش بیش از حد است" in body
    # Must not be logged in despite submitting the real code after lockout.
    follow = client.get("/admin/")
    loc = follow.headers.get("Location") or ""
    assert follow.status_code in (302, 303, 401, 403) or "/admin/login" in loc
