# -*- coding: utf-8 -*-
"""هویت IP کلاینت در همهٔ سقف‌ها: از REMOTE_ADDR اصلی، نه X-Forwarded-For.

روی LiteSpeed+LSAPI همتای TCP خودِ کلاینت است و XFF را کلاینت می‌فرستد؛
ProxyFix(x_for=1) آن را به REMOTE_ADDR تبدیل می‌کرد و سقف‌ها قابل دور زدن بودند.
"""
from __future__ import annotations

import ipaddress
import json
import re

import pytest

from app.auth.otp.providers.base import OTPDeliveryResult
from app.utils import client_ip as cip

SMS_OK = OTPDeliveryResult(success=True, provider="sms")
PUBLIC = "8.8.8.8"


@pytest.fixture(autouse=True)
def _no_trusted_by_default(monkeypatch):
    monkeypatch.delenv("VINOR_TRUSTED_PROXIES", raising=False)


@pytest.fixture
def vinor_app(tmp_path, monkeypatch):
    data = tmp_path / "probot_data"
    data.mkdir()
    (data / "configs.json").write_text(json.dumps({"admin": 777}), encoding="utf-8")
    for name in ("PROBOT_BALE_TOKEN", "PROBOT_TOKEN", "BALE_BOT_TOKEN", "PROBOT_ENABLED",
                 "PROBOT_ADMIN_ID", "PROBOT_WEB_PASSWORD"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("PROBOT_DATA_DIR", str(data))
    monkeypatch.setenv("PROBOT_AUTOSTART", "0")
    monkeypatch.setenv("PROBOT_BALE_TOKEN", "111:env-token")
    monkeypatch.setenv("PROBOT_ADMIN_ID", "777")
    monkeypatch.setenv("INSTANCE_PATH", str(tmp_path / "instance"))
    monkeypatch.setenv("SECRET_KEY", "unit-client-ip")
    monkeypatch.setenv("VINOR_OTP_HMAC_SECRET", "unit-client-ip-hmac")
    monkeypatch.setenv("SESSION_COOKIE_SECURE", "0")
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'vinor.db'}")
    monkeypatch.setenv("VINOR_DISABLE_SALES_COACH_NUDGE", "1")
    monkeypatch.setenv("VINOR_DISABLE_REACH", "1")
    monkeypatch.setenv("VINOR_DISABLE_CELEBRATION_SMS", "1")
    monkeypatch.setenv("VINOR_DISABLE_SMS_SCHEDULER", "1")
    monkeypatch.setenv("VINOR_OPTIMIZATION_SCHEDULER", "0")
    monkeypatch.setenv("VINOR_OTP_SMS_ENABLED", "1")
    monkeypatch.setenv("VINOR_ADMIN_OTP_RESEND_COOLDOWN_SECONDS", "0")
    monkeypatch.setenv("TRUST_PROXY", "1")  # پیش‌فرض تولید: ProxyFix فعال
    import probot.web_app as web_app

    monkeypatch.setattr(web_app, "_INIT_DONE", False)
    monkeypatch.setattr(web_app, "_HEALTHZ_CACHE", {"ts": 0.0, "body": None})
    from app import create_app

    app = create_app()
    app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)

    @app.route("/api/__client_ip")
    def _client_ip_probe():
        from flask import request

        return {"client": cip.client_ip_from_request(request), "remote_addr": request.remote_addr}

    return app


# ---------------------------------------------------------------- helper


def test_original_peer_reads_proxyfix_orig_dict():
    env = {"REMOTE_ADDR": "198.51.100.25", "werkzeug.proxy_fix.orig": {"REMOTE_ADDR": "8.8.4.4"}}
    assert cip.original_peer(env) == "8.8.4.4"
    assert cip.original_peer({"REMOTE_ADDR": "8.8.4.4"}) == "8.8.4.4"


def test_public_peer_ignores_all_forwarding_headers():
    env = {
        "REMOTE_ADDR": "8.8.4.4",
        "HTTP_X_FORWARDED_FOR": "203.0.113.50, 198.51.100.25",
        "HTTP_X_REAL_IP": "192.0.2.9",
    }
    assert cip.client_ip_from_environ(env) == "8.8.4.4"
    # حتی اگر همتا در فهرست باشد، همتای عمومی پروکسی نیست
    assert cip.client_ip_from_environ(env, trusted=cip.trusted_proxy_networks("8.8.4.4")) == "8.8.4.4"


def test_private_peer_is_not_trusted_without_list():
    assert cip.resolve_client_ip("127.0.0.1", "8.8.8.8") == "127.0.0.1"
    assert cip.resolve_client_ip("10.0.0.5", "", "8.8.8.8") == "10.0.0.5"
    assert cip.peer_kind("127.0.0.1") == "private"
    assert cip.peer_kind("10.1.2.3") == "private"
    assert cip.peer_kind("8.8.8.8") == "public"
    assert cip.peer_kind("198.51.100.7") == "public"
    assert cip.peer_kind("::ffff:10.0.0.1") == "private"


def test_trusted_mode_walks_xff_from_the_right(monkeypatch):
    monkeypatch.setenv("VINOR_TRUSTED_PROXIES", "127.0.0.1, 10.0.0.0/8")
    assert cip.resolve_client_ip("127.0.0.1", "1.1.1.1, 8.8.8.8") == "8.8.8.8"
    # پرش سمت راستِ خودِ پروکسی رد می‌شود؛ جعل سمت چپ هرگز انتخاب نمی‌شود
    assert cip.resolve_client_ip("127.0.0.1", "1.1.1.1, 8.8.8.8, 10.0.0.9") == "8.8.8.8"
    assert cip.resolve_client_ip("127.0.0.1", "", "8.8.4.4") == "8.8.4.4"
    assert cip.resolve_client_ip("127.0.0.1", "not-an-ip") == "127.0.0.1"
    # همتای خصوصیِ خارج از فهرست مورد اعتماد نیست
    assert cip.resolve_client_ip("192.168.1.5", "8.8.8.8") == "192.168.1.5"


def test_keywords_and_garbage_in_trusted_list(monkeypatch):
    monkeypatch.setenv("VINOR_TRUSTED_PROXIES", "loopback, bogus, ;")
    assert cip.resolve_client_ip("::1", "8.8.8.8") == "8.8.8.8"
    assert cip.resolve_client_ip("10.0.0.1", "8.8.8.8") == "10.0.0.1"
    monkeypatch.setenv("VINOR_TRUSTED_PROXIES", "private")
    assert cip.resolve_client_ip("10.0.0.1", "8.8.8.8") == "8.8.8.8"


def test_ipv4_mapped_peer_and_ports_normalize():
    assert cip.resolve_client_ip("::ffff:8.8.8.8", "1.1.1.1") == "8.8.8.8"
    assert cip.normalize_ip("8.8.8.8:443") == "8.8.8.8"
    assert cip.normalize_ip("[2001:DB8::1]:443") == "2001:db8::1"


# ---------------------------------------------------------------- full app (production ProxyFix)


def test_production_proxyfix_no_longer_rewrites_remote_addr(vinor_app):
    client = vinor_app.test_client()
    resp = client.get(
        "/api/__client_ip",
        headers={"X-Forwarded-For": "203.0.113.50, 198.51.100.25"},
        environ_base={"REMOTE_ADDR": PUBLIC},
    )
    body = resp.get_json()
    assert body == {"client": PUBLIC, "remote_addr": PUBLIC}


def test_proxyfix_still_applies_proto_and_host(vinor_app):
    client = vinor_app.test_client()

    @vinor_app.route("/api/__scheme")
    def _scheme():
        from flask import request

        return {"scheme": request.scheme, "host": request.host}

    resp = client.get(
        "/api/__scheme",
        headers={"X-Forwarded-Proto": "https", "X-Forwarded-Host": "vinor.ir"},
        environ_base={"REMOTE_ADDR": PUBLIC},
    )
    assert resp.get_json() == {"scheme": "https", "host": "vinor.ir"}


def test_healthz_spoofed_xff_cannot_reset_full_bucket(vinor_app, monkeypatch):
    from probot import healthz_limit

    monkeypatch.setattr(healthz_limit, "_force_now", 1_700_001_000.0)
    client = vinor_app.test_client()
    env = {"REMOTE_ADDR": PUBLIC}
    statuses = [client.get("/probot/healthz", environ_base=env).status_code for _ in range(30)]
    assert statuses == [200] * 30
    assert client.get("/probot/healthz", environ_base=env).status_code == 429
    spoof = client.get(
        "/probot/healthz",
        headers={"X-Forwarded-For": "203.0.113.50, 198.51.100.25", "X-Real-IP": "192.0.2.77"},
        environ_base=env,
    )
    assert spoof.status_code == 429
    assert spoof.headers["X-RateLimit-Peer"] == "public"


def test_healthz_same_peer_with_varying_xff_has_one_key(vinor_app, monkeypatch):
    from probot import healthz_limit

    monkeypatch.setattr(healthz_limit, "_force_now", 1_700_001_100.0)
    client = vinor_app.test_client()
    keys, remaining = set(), []
    for i in range(12):
        xff = ["", "203.0.113.5", "10.0.0.1, 203.0.113.9", "198.51.100.1, 198.51.100.2"][i % 4]
        headers = {"X-Forwarded-For": xff} if xff else {}
        resp = client.get("/probot/healthz", headers=headers, environ_base={"REMOTE_ADDR": PUBLIC})
        assert resp.status_code == 200
        keys.add(resp.headers["X-RateLimit-Key"])
        remaining.append(int(resp.headers["X-RateLimit-Remaining"]))
    assert len(keys) == 1
    assert remaining == list(range(29, 17, -1))


def test_healthz_peer_header_private_and_no_ip_leak(vinor_app, monkeypatch):
    from probot import healthz_limit

    monkeypatch.setattr(healthz_limit, "_force_now", 1_700_001_200.0)
    client = vinor_app.test_client()
    resp = client.get(
        "/probot/healthz",
        headers={"X-Forwarded-For": "8.8.8.8"},
        environ_base={"REMOTE_ADDR": "127.0.0.1"},
    )
    assert resp.headers["X-RateLimit-Peer"] == "private"
    raw = resp.get_data(as_text=True) + "".join(resp.headers.values())
    assert "127.0.0.1" not in raw and "8.8.8.8" not in raw


def test_healthz_trusted_proxy_mode_end_to_end(vinor_app, monkeypatch):
    from probot import healthz_limit

    monkeypatch.setenv("VINOR_TRUSTED_PROXIES", "127.0.0.1")
    monkeypatch.setattr(healthz_limit, "_force_now", 1_700_001_300.0)
    client = vinor_app.test_client()

    def hit(real, forged="203.0.113.9"):
        return client.get(
            "/probot/healthz",
            headers={"X-Forwarded-For": f"{forged}, {real}"},
            environ_base={"REMOTE_ADDR": "127.0.0.1"},
        )

    for i in range(30):
        assert hit("8.8.4.4", f"203.0.113.{i}").status_code == 200
    assert hit("8.8.4.4", "203.0.113.200").status_code == 429
    assert hit("1.1.1.1").status_code == 200


def test_probot_login_limit_not_evaded_by_xff(vinor_app, monkeypatch):
    from probot import login_limit

    monkeypatch.setattr(login_limit, "LIMIT", 3)
    client = vinor_app.test_client()
    html = client.get("/probot/login", environ_base={"REMOTE_ADDR": PUBLIC}).get_data(as_text=True)
    token = re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)

    def attempt(phone, xff):
        return client.post(
            "/probot/login",
            data={"phone": phone, "password": "wrong", "csrf_token": token},
            headers={"X-Forwarded-For": xff},
            environ_base={"REMOTE_ADDR": PUBLIC},
        ).get_data(as_text=True)

    for i in range(3):  # شماره‌های متفاوت تا فقط سقف IP سنجیده شود
        body = attempt(f"0912000111{i}", f"203.0.113.{i}")
        assert "تعداد تلاش بیش از حد است" not in body
    assert "تعداد تلاش بیش از حد است" in attempt("09120001119", "203.0.113.99, 198.51.100.99")


def test_admin_otp_ip_limit_not_evaded_by_xff(vinor_app, monkeypatch):
    import time as _time

    # admin/routes می‌سازد utcnow().timestamp(): فقط در منطقهٔ UTC با time.time() هم‌خوان است
    monkeypatch.setenv("TZ", "UTC")
    _time.tzset()
    sent = []
    monkeypatch.setattr("app.auth.otp.service.otp_ip_hourly_limit", lambda: 1)
    monkeypatch.setattr("app.auth.otp.service.otp_phone_hourly_limit", lambda: 100)
    monkeypatch.setattr("app.auth.otp.service.admin_otp_resend_cooldown_seconds", lambda: 0)
    monkeypatch.setattr("admin.routes._admin_otp_cooldown_seconds", lambda: 0)
    monkeypatch.setattr("app.auth.otp.service.generate_otp", lambda n: "123456")

    def fake_dispatch(*a, **k):
        sent.append(1)
        return SMS_OK

    monkeypatch.setattr("app.auth.otp.dispatch.dispatch_otp", fake_dispatch)
    env = {"REMOTE_ADDR": PUBLIC}
    # هر درخواست کلاینت (کوکی) تازه دارد تا کولداون سشن مانع نشود؛ فقط سقف IP سنجیده شود
    first = vinor_app.test_client()
    assert first.post("/admin/login", data={"action": "send"}, environ_base=env).status_code == 200
    assert len(sent) == 1
    for xff in ("203.0.113.50, 198.51.100.25", "1.1.1.1", "9.9.9.9, 4.4.4.4"):
        vinor_app.test_client().post(
            "/admin/login", data={"action": "send"}, headers={"X-Forwarded-For": xff}, environ_base=env
        )
    assert len(sent) == 1  # سقف ساعتی IP با جعل XFF ریست نشد
    monkeypatch.undo()
    _time.tzset()


def test_otp_client_ip_uses_original_peer_in_request(vinor_app):
    from app.auth.otp.request_meta import client_ip

    with vinor_app.test_request_context(
        "/", headers={"X-Forwarded-For": "1.1.1.1, 9.9.9.9"}, environ_base={"REMOTE_ADDR": PUBLIC}
    ):
        assert client_ip() == PUBLIC
    # بیرون از request بی‌خطر است
    assert client_ip() == "unknown"


def test_no_other_site_reads_forwarding_headers_directly():
    """رگرسیون: فقط ماژول مشترک مجاز است X-Forwarded-For/remote_addr را برای تصمیم IP بخواند."""
    import pathlib

    root = pathlib.Path(__file__).resolve().parent.parent
    offenders = []
    allowed = {root / "app" / "utils" / "client_ip.py"}
    for base in (root / "app", root / "probot", root / "admin"):
        if not base.exists():
            continue
        for path in base.rglob("*.py"):
            if path in allowed:
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            for needle in ("X-Forwarded-For", "X-Real-IP", "request.remote_addr", "access_route", "HTTP_X_FORWARDED_FOR"):
                if needle in text:
                    offenders.append((str(path.relative_to(root)), needle))
    # healthz_limit/request_meta فقط در docstring/توضیح نام می‌برند؛ کد آن‌ها باید از ماژول مشترک بگذرد
    code_offenders = [o for o in offenders if o[0] not in {"probot/healthz_limit.py", "app/auth/otp/request_meta.py"}]
    assert code_offenders == [], code_offenders
