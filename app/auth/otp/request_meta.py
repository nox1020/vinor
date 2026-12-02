# -*- coding: utf-8 -*-
"""Client metadata for OTP rate limits."""
from __future__ import annotations

import ipaddress

from flask import has_request_context, request


def ip_is_public(value: str) -> bool:
    """True for a globally routable address. Loopback and LAN are not one user."""
    text = (value or "").strip()
    if not text or text.lower() == "unknown":
        return False
    try:
        addr = ipaddress.ip_address(text)
    except ValueError:
        return False
    return not (
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_reserved
        or addr.is_multicast
        or addr.is_unspecified
    )


def public_client_ip(direct: str, forwarded: str = "", real_ip: str = "") -> str:
    """هویت کلاینت از همتای TCP اصلی. هدرها فقط از پروکسی مورد اعتماد خوانده می‌شوند.

    همتای عمومی همیشه خودش است؛ X-Forwarded-For / X-Real-IP فقط وقتی همتا
    loopback/خصوصی و در VINOR_TRUSTED_PROXIES باشد. منطق در
    app.utils.client_ip است تا همهٔ سقف‌ها یک تعریف داشته باشند.
    """
    from app.utils.client_ip import resolve_client_ip

    return resolve_client_ip(direct, forwarded, real_ip)


def client_ip() -> str:
    if not has_request_context():
        return "unknown"
    from app.utils.client_ip import client_ip_from_request

    return client_ip_from_request(request)


def client_user_agent() -> str:
    if not has_request_context():
        return ""
    return (request.headers.get("User-Agent") or "")[:300]
