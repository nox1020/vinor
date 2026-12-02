# -*- coding: utf-8 -*-
"""سقف نرخ مشترک /probot/healthz بین ورکرهای Passenger/LSAPI.

شمارنده در sqlite WAL است (پیش‌فرض: instance/probot/healthz_ratelimit.db).
اگر آن مسیر قابل‌نوشتن نباشد، یک فایل مشترک در tempdir امتحان می‌شود تا
ورکرها همچنان یک شمارنده ببینند. اگر هر دو خطا بدهند، درخواست رد نمی‌شود
(fail open): هرگز ۵۰۰ نمی‌دهیم و دیپلوی را بند نمی‌آوریم؛ یک بار در هر
پروسس هشدار لاگ می‌شود (بدون مسیر، IP یا راز) و هدر X-RateLimit-Remaining
نمی‌آید تا از بیرون قابل‌مشاهده باشد.

پنجره ثابت است (همان دقیقهٔ یونیکس). سقف: ۳۰ در دقیقه برای هر IP، ۲۴۰ کلی.
"""
from __future__ import annotations

import ipaddress
import logging
import os
import sqlite3
import tempfile
import time
from dataclasses import dataclass
from typing import Optional

from .paths import data_path

DB_NAME = "healthz_ratelimit.db"
FALLBACK_DB_NAME = "vinor-healthz-ratelimit.db"
IP_LIMIT = 30
GLOBAL_LIMIT = 240
WINDOW_SEC = 60
# کوتاه بمان تا درخواست healthz کند نشود؛ در قفل طولانی fail open می‌کنیم.
BUSY_MS = 200
CONNECT_TIMEOUT_SEC = 0.5
# هوک تست: اگر مقدار داشته باشد به‌جای time.time برای پنجره استفاده می‌شود.
_force_now = None
_fail_open_logged = False
_fallback_logged = False

_LOG = logging.getLogger("probot.healthz")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS hits (
    key TEXT NOT NULL,
    window INTEGER NOT NULL,
    n INTEGER NOT NULL,
    PRIMARY KEY (key, window)
)
"""


_RFC1918 = (
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
)


@dataclass(frozen=True)
class RateResult:
    ok: bool
    counted: bool
    remaining: Optional[int]
    limit: int = IP_LIMIT


def _is_proxy_peer(value: str) -> bool:
    """همتای TCP که معمولاً خودِ پروکسی cPanel/Passenger/LiteSpeed است.

    فقط loopback، link-local، و RFC1918 (و معادل IPv6). بازه‌های مستند
    (TEST-NET مثل 198.51.100.0/24) پروکسی نیستند؛ در ipaddress گاهی
    is_private=True می‌گیرند و نباید به‌خاطر آن XFF را به جای همتا بگیریم.
    """
    text = (value or "").strip()
    if not text or text.lower() in {"unknown", "?"}:
        return False
    try:
        addr = ipaddress.ip_address(text)
    except ValueError:
        return False
    if addr.is_loopback or addr.is_link_local or addr.is_unspecified:
        return True
    if addr.version == 4:
        return any(addr in net for net in _RFC1918)
    return bool(addr.is_private)


def _single_ip(value: str) -> str:
    text = (value or "").strip()
    if not text or "," in text:
        return ""
    try:
        ipaddress.ip_address(text)
    except ValueError:
        return ""
    return text


def _bucket_ip(value: str) -> str:
    """IPv6 را روی پیشوند /64 جمع می‌کنیم تا آدرس موقت هر درخواست سطل عوض نکند."""
    text = (value or "").strip() or "?"
    try:
        addr = ipaddress.ip_address(text)
    except ValueError:
        return text[:64]
    if addr.version == 6:
        net = ipaddress.ip_network((addr, 64), strict=False)
        return str(net)[:64]
    return text[:64]


def client_ip(direct: str, forwarded: str = "", real_ip: str = "") -> str:
    """هویت سقف نرخ: هرگز پرش سمت‌چپ X-Forwarded-For (قابل جعل توسط کلاینت).

    اگر همتای TCP خودِ پروکسی نباشد، همان همتا است و هدرها نادیده گرفته
    می‌شوند. روی cPanel/Passenger همتا معمولاً 127.0.0.1 است؛ آن‌وقت
    X-Real-IP (اگر یک IP باشد، معمولاً همان که LiteSpeed نوشته) وگرنه
    آخرین پرش X-Forwarded-For (اضافه‌شده توسط پروکسی). پرش‌های چپ دور زدن
    سقف را ممکن نمی‌کنند.
    """
    peer = (direct or "").strip()
    if peer and not _is_proxy_peer(peer):
        return _bucket_ip(peer)
    real = _single_ip(real_ip)
    if real:
        return _bucket_ip(real)
    parts = [part.strip() for part in (forwarded or "").split(",") if part.strip()]
    if parts:
        return _bucket_ip(parts[-1])
    return _bucket_ip(peer or "?")


def client_ip_from_request(request) -> str:
    """با ProxyFix(x_for=1) هم درست کار می‌کند: مقدارهای اصلی environ خوانده می‌شوند."""
    environ = getattr(request, "environ", None) or {}
    orig_addr = environ.get("werkzeug.proxy_fix.orig_remote_addr")
    orig_xff = environ.get("werkzeug.proxy_fix.orig_http_x_forwarded_for")
    direct = orig_addr if orig_addr is not None else (getattr(request, "remote_addr", None) or "")
    if orig_xff is not None:
        forwarded = orig_xff
    else:
        headers = getattr(request, "headers", None)
        forwarded = (headers.get("X-Forwarded-For") if headers else None) or ""
    headers = getattr(request, "headers", None)
    real_ip = (headers.get("X-Real-IP") if headers else None) or ""
    return client_ip(direct, forwarded, real_ip)


def db_path() -> str:
    return data_path(DB_NAME)


def fallback_db_path() -> str:
    return os.path.join(tempfile.gettempdir(), FALLBACK_DB_NAME)


def candidate_paths() -> list[str]:
    paths: list[str] = []
    for path in (db_path(), fallback_db_path()):
        if path and path not in paths:
            paths.append(path)
    return paths


def _window(now: Optional[float] = None) -> int:
    return int(now if now is not None else time.time()) // WINDOW_SEC


def _log_fail_open() -> None:
    global _fail_open_logged
    if _fail_open_logged:
        return
    _fail_open_logged = True
    _LOG.warning("healthz rate limiter failed open; requests are not being counted")


def _log_fallback() -> None:
    global _fallback_logged
    if _fallback_logged:
        return
    _fallback_logged = True
    _LOG.warning("healthz rate limiter is using a fallback store")


def _count_in(path: str, ip_key: str, window: int) -> Optional[RateResult]:
    conn = sqlite3.connect(path, timeout=CONNECT_TIMEOUT_SEC, isolation_level=None)
    try:
        try:
            conn.execute("PRAGMA journal_mode=WAL")
        except sqlite3.Error:
            pass
        conn.execute(f"PRAGMA busy_timeout={BUSY_MS}")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute(_SCHEMA)
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            "INSERT INTO hits(key, window, n) VALUES(?, ?, 1) "
            "ON CONFLICT(key, window) DO UPDATE SET n = n + 1",
            (ip_key, window),
        )
        conn.execute(
            "INSERT INTO hits(key, window, n) VALUES(?, ?, 1) "
            "ON CONFLICT(key, window) DO UPDATE SET n = n + 1",
            ("*", window),
        )
        ip_n = conn.execute(
            "SELECT n FROM hits WHERE key = ? AND window = ?",
            (ip_key, window),
        ).fetchone()
        glob_n = conn.execute(
            "SELECT n FROM hits WHERE key = ? AND window = ?",
            ("*", window),
        ).fetchone()
        used = int(ip_n[0]) if ip_n else 1
        over = used > IP_LIMIT or (glob_n is not None and int(glob_n[0]) > GLOBAL_LIMIT)
        if window % 3 == 0:
            try:
                conn.execute("DELETE FROM hits WHERE window < ?", (window - 2,))
            except sqlite3.Error:
                pass
        conn.execute("COMMIT")
        remaining = 0 if over else max(0, IP_LIMIT - used)
        return RateResult(ok=not over, counted=True, remaining=remaining, limit=IP_LIMIT)
    except Exception:
        try:
            conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        return None
    finally:
        conn.close()


def rate_check(ip: str, now: Optional[float] = None) -> RateResult:
    """نتیجهٔ شمارش. counted=False یعنی fail open (هدر Remaining نباید بیاید)."""
    try:
        if now is None:
            now = _force_now if _force_now is not None else time.time()
        window = _window(now)
        ip_key = _bucket_ip(ip or "?") or "?"
        paths = candidate_paths()
        for index, path in enumerate(paths):
            try:
                result = _count_in(path, ip_key, window)
            except Exception:
                result = None
            if result is not None:
                if index > 0:
                    _log_fallback()
                return result
        _log_fail_open()
        return RateResult(ok=True, counted=False, remaining=None, limit=IP_LIMIT)
    except Exception:
        _log_fail_open()
        return RateResult(ok=True, counted=False, remaining=None, limit=IP_LIMIT)


def rate_ok(ip: str, now: Optional[float] = None) -> bool:
    """True یعنی درخواست مجاز است. خطاهای دیتابیس اجازه می‌دهند (fail open)."""
    return rate_check(ip, now=now).ok
