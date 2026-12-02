# -*- coding: utf-8 -*-
"""سقف نرخ مشترک /probot/healthz بین ورکرهای Passenger/LSAPI.

شمارنده در sqlite با journal_mode=DELETE است (نه WAL): روی cPanel/CageFS
فایل -shm حالت WAL بین ورکرهای LSAPI لزوماً مشترک نیست و هر پروسس شمارندهٔ
جدا می‌بیند. هر درخواست اتصال تازه، BEGIN IMMEDIATE، و UPSERT است؛ شمارش
در حافظهٔ پروسس کش نمی‌شود. مسیر اصلی همیشه مطلق و لنگرشده به ریشهٔ اپ است
(<app>/instance/probot/healthz_ratelimit.db)، نه cwd. اگر آن فایل قابل‌نوشتن
نباشد، مسیر پشتیبان هم مطلق و مشترک است ($HOME/.vinor/ یا <app>/instance/)،
نه tempfile.gettempdir() (در LSAPI اغلب tmp جدا برای هر ورکر است).

اگر هر دو خطا بدهند، درخواست رد نمی‌شود (fail open): هرگز ۵۰۰ نمی‌دهیم و
دیپلوی را بند نمی‌آوریم؛ یک بار در هر پروسس هشدار لاگ می‌شود (بدون مسیر،
IP یا راز). هدر X-RateLimit-Store یکی از primary / fallback / none است.

پنجره ثابت است (همان دقیقهٔ یونیکس). سقف: ۳۰ در دقیقه برای هر IP، ۲۴۰ کلی.
"""
from __future__ import annotations

import hashlib
import ipaddress
import logging
import os
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

DB_NAME = "healthz_ratelimit.db"
FALLBACK_DB_NAME = "healthz_ratelimit.db"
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
    store: str = "none"  # primary | fallback | none — never a filesystem path
    key_fp: str = ""     # 8 hex; sha256(daily_salt + key), never the raw IP
    worker_fp: str = ""  # 6 hex; sha256(salt + pid), never the raw pid


def app_root() -> Path:
    """ریشهٔ مخزن: probot/healthz_limit.py → parents[1]. مستقل از cwd."""
    return Path(__file__).resolve().parents[1]


def _absolute(path: Path, anchor: Path) -> Path:
    path = path.expanduser()
    if not path.is_absolute():
        path = anchor / path
    return path.resolve()


def store_dir() -> Path:
    """پوشهٔ شمارندهٔ اصلی: مطلق، لنگر به ریشهٔ اپ، و ساخته می‌شود."""
    root = app_root()
    raw = (os.environ.get("PROBOT_DATA_DIR") or "").strip()
    if raw:
        directory = _absolute(Path(raw), root)
    else:
        inst = (os.environ.get("INSTANCE_PATH") or "").strip()
        if inst:
            directory = _absolute(Path(inst), root) / "probot"
        else:
            directory = root / "instance" / "probot"
    try:
        directory.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    return directory


def db_path() -> str:
    return str(store_dir() / DB_NAME)


def fallback_db_path() -> str:
    """مسیر پشتیبان مشترک و مطلق؛ هرگز tempfile.gettempdir()."""
    root = app_root()
    home = (os.environ.get("HOME") or "").strip()
    if home:
        directory = _absolute(Path(home), root) / ".vinor"
        try:
            directory.mkdir(parents=True, exist_ok=True)
            return str(directory / FALLBACK_DB_NAME)
        except OSError:
            pass
    directory = root / "instance"
    try:
        directory.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    return str(directory / "healthz_ratelimit.fallback.db")


def candidate_paths() -> list[str]:
    paths: list[str] = []
    for path in (db_path(), fallback_db_path()):
        if path and path not in paths:
            paths.append(path)
    return paths


def _is_proxy_peer(value: str) -> bool:
    """همتای TCP که معمولاً خودِ پروکسی cPanel/Passenger/LiteSpeed است.

    فقط loopback، link-local، و RFC1918 (و معادل IPv6). بازه‌های مستند
    (TEST-NET مثل 198.51.100.0/24) پروکسی نیستند؛ در ipaddress گاهی
    is_private=True می‌گیرند و نباید به‌خاطر آن XFF را به جای همتا بگیریم.
    """
    text = _strip_host(value)
    if not text or text.lower() in {"unknown", "?"}:
        return False
    try:
        addr = ipaddress.ip_address(text)
    except ValueError:
        return False
    if addr.version == 6 and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    if addr.is_loopback or addr.is_link_local or addr.is_unspecified:
        return True
    if addr.version == 4:
        return any(addr in net for net in _RFC1918)
    return bool(addr.is_private)


def _strip_host(value: str) -> str:
    text = (value or "").strip()
    if not text:
        return ""
    if text.startswith("[") and "]" in text:
        return text[1:text.index("]")]
    if text.count(":") == 1:
        host, _, port = text.rpartition(":")
        if port.isdigit():
            return host
    return text


def normalize_ip_key(value: str) -> str:
    """یک کلید پایدار: بدون پورت، IPv4-mapped→IPv4، IPv6 روی /64، حروف کوچک."""
    text = _strip_host(value)
    if not text or text.lower() in {"unknown", "?"}:
        return "?"
    try:
        addr = ipaddress.ip_address(text)
    except ValueError:
        return text[:64]
    if addr.version == 6 and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    if addr.version == 6:
        net = ipaddress.ip_network((addr, 64), strict=False)
        return str(net).lower()[:64]
    return str(addr)[:64]


def _single_ip(value: str) -> str:
    text = _strip_host(value)
    if not text or "," in text:
        return ""
    try:
        ipaddress.ip_address(text)
    except ValueError:
        return ""
    return text


def client_ip(direct: str, forwarded: str = "", real_ip: str = "") -> str:
    """هویت سقف نرخ: هرگز پرش سمت‌چپ X-Forwarded-For (قابل جعل توسط کلاینت).

    اگر همتای TCP خودِ پروکسی نباشد، همان همتا است و هدرها نادیده گرفته
    می‌شوند. روی cPanel/Passenger همتا معمولاً 127.0.0.1 است؛ آن‌وقت
    X-Real-IP (اگر یک IP باشد، معمولاً همان که LiteSpeed نوشته) وگرنه
    آخرین پرش X-Forwarded-For (اضافه‌شده توسط پروکسی). پرش‌های چپ دور زدن
    سقف را ممکن نمی‌کنند. کلید همیشه normalize می‌شود.
    """
    peer = (direct or "").strip()
    if _strip_host(peer) and not _is_proxy_peer(peer):
        return normalize_ip_key(peer)
    real = _single_ip(real_ip)
    if real:
        return normalize_ip_key(real)
    parts = [part.strip() for part in (forwarded or "").split(",") if part.strip()]
    if parts:
        return normalize_ip_key(parts[-1])
    return normalize_ip_key(peer or "?")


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


def daily_salt(now: Optional[float] = None) -> bytes:
    """نمک روزانهٔ مشترک بین ورکرها. از SECRET_KEY یا فایل مشترک در store_dir."""
    ts = now if now is not None else time.time()
    day = time.strftime("%Y-%m-%d", time.gmtime(ts))
    secret = (os.environ.get("SECRET_KEY") or "").encode("utf-8")
    if secret:
        return hashlib.sha256(b"vinor-healthz-rl:" + secret + b":" + day.encode("ascii")).digest()
    try:
        path = store_dir() / f".rl_salt_{day}"
        if path.is_file():
            data = path.read_bytes()
            if data:
                return hashlib.sha256(data).digest()
        raw = os.urandom(32)
        fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        try:
            os.write(fd, raw)
        finally:
            os.close(fd)
        return hashlib.sha256(raw).digest()
    except FileExistsError:
        try:
            data = (store_dir() / f".rl_salt_{day}").read_bytes()
            if data:
                return hashlib.sha256(data).digest()
        except OSError:
            pass
    except OSError:
        pass
    return hashlib.sha256(b"vinor-healthz-rl-day:" + day.encode("ascii")).digest()


def fingerprints(ip_key: str, now: Optional[float] = None) -> tuple[str, str]:
    """(X-RateLimit-Key, X-RateLimit-Worker) — فقط هش؛ بدون IP و بدون pid."""
    salt = daily_salt(now)
    key_fp = hashlib.sha256(salt + b"\x00key\x00" + (ip_key or "?").encode("utf-8")).hexdigest()[:8]
    worker_fp = hashlib.sha256(salt + b"\x00pid\x00" + str(os.getpid()).encode("ascii")).hexdigest()[:6]
    return key_fp, worker_fp


def _connect(path: str) -> sqlite3.Connection:
    """اتصال تازه و خصوصی؛ بدون کش مشترک بین پروسس‌ها."""
    uri = Path(path).resolve().as_posix()
    try:
        conn = sqlite3.connect(
            f"file:{uri}?mode=rwc&cache=private",
            uri=True,
            timeout=CONNECT_TIMEOUT_SEC,
            isolation_level=None,
        )
    except sqlite3.Error:
        conn = sqlite3.connect(path, timeout=CONNECT_TIMEOUT_SEC, isolation_level=None)
    return conn


def _upsert_n(conn: sqlite3.Connection, key: str, window: int) -> int:
    """یک UPSERT اتمی؛ ترجیح با RETURNING، وگرنه SELECT در همان تراکنش."""
    try:
        row = conn.execute(
            "INSERT INTO hits(key, window, n) VALUES(?, ?, 1) "
            "ON CONFLICT(key, window) DO UPDATE SET n = n + 1 "
            "RETURNING n",
            (key, window),
        ).fetchone()
        if row:
            return int(row[0])
    except sqlite3.Error:
        pass
    conn.execute(
        "INSERT INTO hits(key, window, n) VALUES(?, ?, 1) "
        "ON CONFLICT(key, window) DO UPDATE SET n = n + 1",
        (key, window),
    )
    row = conn.execute(
        "SELECT n FROM hits WHERE key = ? AND window = ?",
        (key, window),
    ).fetchone()
    return int(row[0]) if row else 1


def _count_in(path: str, ip_key: str, window: int) -> Optional[RateResult]:
    conn = _connect(path)
    try:
        conn.execute(f"PRAGMA busy_timeout={BUSY_MS}")
        conn.execute("PRAGMA synchronous=NORMAL")
        # DELETE: قفل روی خود فایل است؛ به -shm مشترک بین ورکرها وابسته نیست.
        try:
            conn.execute("PRAGMA journal_mode=DELETE")
        except sqlite3.Error:
            pass
        conn.execute(_SCHEMA)
        conn.execute("BEGIN IMMEDIATE")
        used = _upsert_n(conn, ip_key, window)
        glob_n = _upsert_n(conn, "*", window)
        over = used > IP_LIMIT or glob_n > GLOBAL_LIMIT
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
        ip_key = normalize_ip_key(ip or "?") or "?"
        key_fp, worker_fp = fingerprints(ip_key, now)
        paths = candidate_paths()
        for index, path in enumerate(paths):
            try:
                result = _count_in(path, ip_key, window)
            except Exception:
                result = None
            if result is not None:
                store = "fallback" if index > 0 else "primary"
                if store == "fallback":
                    _log_fallback()
                return RateResult(
                    ok=result.ok,
                    counted=result.counted,
                    remaining=result.remaining,
                    limit=result.limit,
                    store=store,
                    key_fp=key_fp,
                    worker_fp=worker_fp,
                )
        _log_fail_open()
        return RateResult(
            ok=True, counted=False, remaining=None, limit=IP_LIMIT, store="none",
            key_fp=key_fp, worker_fp=worker_fp,
        )
    except Exception:
        _log_fail_open()
        try:
            ip_key = normalize_ip_key(ip or "?") or "?"
            key_fp, worker_fp = fingerprints(ip_key, now)
        except Exception:
            key_fp, worker_fp = "", ""
        return RateResult(
            ok=True, counted=False, remaining=None, limit=IP_LIMIT, store="none",
            key_fp=key_fp, worker_fp=worker_fp,
        )


def rate_ok(ip: str, now: Optional[float] = None) -> bool:
    """True یعنی درخواست مجاز است. خطاهای دیتابیس اجازه می‌دهند (fail open)."""
    return rate_check(ip, now=now).ok
