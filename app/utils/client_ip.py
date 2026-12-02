# -*- coding: utf-8 -*-
"""یک منبع واحد برای هویت IP کلاینت در همهٔ سقف‌ها و لاگ‌های سوءاستفاده.

مدل تهدید: روی cPanel با LiteSpeed+LSAPI همتای TCP (REMOTE_ADDR) خودِ کلاینت
واقعی است و X-Forwarded-For همان چیزی است که کلاینت فرستاده. پس:

* هویت همیشه از REMOTE_ADDR «اصلی» می‌آید، یعنی پیش از ProxyFix
  (environ["werkzeug.proxy_fix.orig"]["REMOTE_ADDR"] یا خود REMOTE_ADDR).
* X-Forwarded-For / X-Real-IP فقط وقتی خوانده می‌شوند که همتای اصلی
  loopback/خصوصی باشد *و* در فهرست VINOR_TRUSTED_PROXIES آمده باشد
  (آدرس‌ها یا CIDR، جداشده با ویرگول؛ کلیدواژهٔ loopback و private هم مجاز است).
  پیش‌فرض: هیچ پروکسی مورد اعتماد نیست؛ همتای عمومی هرگز هدر را تعیین نمی‌کند.
* در حالت مورد اعتماد، XFF از راست خوانده می‌شود و پرش‌هایی که خودشان پروکسی
  مورد اعتمادند رد می‌شوند؛ اولین پرش غیرپروکسی کلاینت است (پرش‌های چپ
  که کلاینت جعل می‌کند هرگز انتخاب نمی‌شوند).

ماژول فقط به کتابخانهٔ استاندارد وابسته است و flask را تنها داخل توابع request می‌خواند.
"""
from __future__ import annotations

import ipaddress
import os
from typing import Iterable, Optional

TRUSTED_PROXIES_ENV = "VINOR_TRUSTED_PROXIES"

_LOOPBACK_NETS = (ipaddress.ip_network("127.0.0.0/8"), ipaddress.ip_network("::1/128"))
_PRIVATE_NETS = (
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("fc00::/7"),
    ipaddress.ip_network("fe80::/10"),
)

_parsed_cache: dict = {}


def strip_host(value: str) -> str:
    """حذف پورت و براکت: «1.2.3.4:443»، «[::1]:443» → آدرس خالص."""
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


def _parse_ip(value: str):
    text = strip_host(value)
    if not text or text.lower() in {"unknown", "?"}:
        return None
    try:
        addr = ipaddress.ip_address(text)
    except ValueError:
        return None
    if addr.version == 6 and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    return addr


def normalize_ip(value: str) -> str:
    """نمایش یکتا: بدون پورت، IPv4-mapped→IPv4، حروف کوچک. نامعتبر → رشتهٔ کوتاه‌شده."""
    addr = _parse_ip(value)
    if addr is None:
        text = strip_host(value)
        return text[:64] if text else ""
    return str(addr).lower()


def is_private_peer(value: str) -> bool:
    """loopback/link-local/RFC1918/ULA. بازه‌های مستند TEST-NET «عمومی» حساب می‌شوند."""
    addr = _parse_ip(value)
    if addr is None:
        return False
    if addr.is_unspecified:
        return True
    return any(addr in net for net in _LOOPBACK_NETS + _PRIVATE_NETS)


def peer_kind(value: str) -> str:
    """public | private — برای هدر تشخیصی healthz (مقدار IP را برنمی‌گرداند)."""
    return "private" if is_private_peer(value) else "public"


def trusted_proxy_networks(raw: Optional[str] = None) -> tuple:
    """فهرست پروکسی‌های مورد اعتماد از VINOR_TRUSTED_PROXIES؛ پیش‌فرض خالی."""
    text = raw if raw is not None else (os.environ.get(TRUSTED_PROXIES_ENV) or "")
    cached = _parsed_cache.get(text)
    if cached is not None:
        return cached
    nets: list = []
    for token in text.replace(";", ",").split(","):
        item = token.strip().lower()
        if not item:
            continue
        if item == "loopback":
            nets.extend(_LOOPBACK_NETS)
        elif item == "private":
            nets.extend(_PRIVATE_NETS)
        else:
            try:
                nets.append(ipaddress.ip_network(item, strict=False))
            except ValueError:
                continue
    result = tuple(nets)
    if len(_parsed_cache) > 8:
        _parsed_cache.clear()
    _parsed_cache[text] = result
    return result


def _in_nets(addr, nets: Iterable) -> bool:
    return any(addr.version == net.version and addr in net for net in nets)


def is_trusted_proxy(value: str, nets: Optional[Iterable] = None) -> bool:
    """همتا باید هم loopback/خصوصی باشد هم صراحتاً در فهرست آمده باشد."""
    addr = _parse_ip(value)
    if addr is None or not is_private_peer(value):
        return False
    trusted = trusted_proxy_networks() if nets is None else tuple(nets)
    return _in_nets(addr, trusted)


def resolve_client_ip(
    peer: str,
    forwarded: str = "",
    real_ip: str = "",
    trusted: Optional[Iterable] = None,
) -> str:
    """هویت کلاینت از همتای اصلی؛ هدرها فقط از همتای مورد اعتماد پذیرفته می‌شوند."""
    nets = trusted_proxy_networks() if trusted is None else tuple(trusted)
    peer_addr = _parse_ip(peer)
    if peer_addr is None:
        return normalize_ip(peer) or "unknown"
    if not is_trusted_proxy(peer, nets):
        return str(peer_addr)
    parts = [p.strip() for p in (forwarded or "").split(",") if p.strip()]
    for candidate in reversed(parts):
        addr = _parse_ip(candidate)
        if addr is None:
            # ورودی خراب: به آن اعتماد نمی‌کنیم و از همتا می‌گذریم
            return str(peer_addr)
        if _in_nets(addr, nets):
            continue  # خودش پروکسی مورد اعتماد است؛ پرش بعدی
        return str(addr)
    real = _parse_ip(real_ip) if real_ip and "," not in real_ip else None
    if real is not None and not _in_nets(real, nets):
        return str(real)
    return str(peer_addr)


def original_peer(environ) -> str:
    """REMOTE_ADDR پیش از ProxyFix (x_for نباید روی تصمیم امنیتی اثر بگذارد)."""
    orig = environ.get("werkzeug.proxy_fix.orig")
    if isinstance(orig, dict) and orig.get("REMOTE_ADDR") is not None:
        return str(orig.get("REMOTE_ADDR") or "")
    return str(environ.get("REMOTE_ADDR") or "")


def client_ip_from_environ(environ, trusted: Optional[Iterable] = None) -> str:
    return resolve_client_ip(
        original_peer(environ),
        environ.get("HTTP_X_FORWARDED_FOR") or "",
        environ.get("HTTP_X_REAL_IP") or "",
        trusted,
    )


def client_ip_from_request(req=None) -> str:
    """برای هر درخواست Flask. بیرون از request «unknown» برمی‌گرداند."""
    if req is None:
        try:
            from flask import has_request_context, request as req  # type: ignore
        except Exception:
            return "unknown"
        if not has_request_context():
            return "unknown"
    environ = getattr(req, "environ", None) or {}
    return client_ip_from_environ(environ)


def peer_kind_from_request(req=None) -> str:
    if req is None:
        from flask import request as req  # type: ignore
    environ = getattr(req, "environ", None) or {}
    return peer_kind(original_peer(environ))
