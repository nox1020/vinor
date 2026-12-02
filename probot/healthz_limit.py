# -*- coding: utf-8 -*-
"""سقف نرخ مشترک /probot/healthz بین ورکرهای Passenger/LSAPI.

شمارنده در یک فایل sqlite کوچک با WAL در پوشهٔ داده است
(instance/probot/healthz_ratelimit.db) تا همهٔ پروسس‌ها یک سقف ۳۰ درخواست
در دقیقه برای هر IP و ۲۴۰ درخواست در دقیقهٔ کلی را ببینند.

پنجره ثابت است (همان دقیقهٔ یونیکس). اگر دیتابیس خطا بدهد، درخواست رد نمی‌شود
(fail open): هرگز ۵۰۰ نمی‌دهیم، دیپلوی را بند نمی‌آوریم، و درخواست را معطل
نمی‌کنیم.
"""
from __future__ import annotations

import ipaddress
import sqlite3
import time
from typing import Optional

from .paths import data_path

DB_NAME = "healthz_ratelimit.db"
IP_LIMIT = 30
GLOBAL_LIMIT = 240
WINDOW_SEC = 60
# کوتاه بمان تا درخواست healthz کند نشود؛ در قفل طولانی fail open می‌کنیم.
BUSY_MS = 200
CONNECT_TIMEOUT_SEC = 0.2
# هوک تست: اگر مقدار داشته باشد به‌جای time.time برای پنجره استفاده می‌شود.
_force_now = None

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


def client_ip(direct: str, forwarded: str = "", real_ip: str = "") -> str:
    """هویت سقف نرخ: هرگز پرش سمت‌چپ X-Forwarded-For (قابل جعل توسط کلاینت).

    اگر همتای TCP خودِ پروکسی نباشد (آدرس عمومی یا TEST-NET)، همان همتا است
    و هدر XFF نادیده گرفته می‌شود. روی cPanel/Passenger همتا معمولاً
    127.0.0.1 است؛ آن‌وقت فقط آخرین پرش X-Forwarded-For (همان که پروکسی
    اضافه کرده) استفاده می‌شود. پرش‌های چپ دور زدن سقف را ممکن نمی‌کنند.
    """
    peer = (direct or "").strip()
    if peer and not _is_proxy_peer(peer):
        return peer[:64]
    parts = [part.strip() for part in (forwarded or "").split(",") if part.strip()]
    if parts:
        return parts[-1][:64]
    real = (real_ip or "").strip()
    if real:
        return real[:64]
    return (peer or "?")[:64]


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


def _window(now: Optional[float] = None) -> int:
    return int(now if now is not None else time.time()) // WINDOW_SEC


def rate_ok(ip: str, now: Optional[float] = None) -> bool:
    """True یعنی درخواست مجاز است. خطاهای دیتابیس اجازه می‌دهند (fail open)."""
    try:
        if now is None:
            now = _force_now if _force_now is not None else time.time()
        window = _window(now)
        ip_key = (ip or "?")[:64] or "?"
        path = db_path()
        conn = sqlite3.connect(path, timeout=CONNECT_TIMEOUT_SEC, isolation_level=None)
        try:
            conn.execute("PRAGMA journal_mode=WAL")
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
            over = (ip_n and ip_n[0] > IP_LIMIT) or (glob_n and glob_n[0] > GLOBAL_LIMIT)
            # خانه‌تکانی ارزان پنجره‌های قدیمی؛ اگر خطا داد نادیده می‌گیریم
            if window % 3 == 0:
                try:
                    conn.execute("DELETE FROM hits WHERE window < ?", (window - 2,))
                except sqlite3.Error:
                    pass
            conn.execute("COMMIT")
            return not over
        except Exception:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            return True
        finally:
            conn.close()
    except Exception:
        return True
