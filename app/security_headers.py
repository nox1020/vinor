# -*- coding: utf-8 -*-
"""Baseline security headers for every Vinor response.

Content-Security-Policy is Report-Only: current pages rely on inline
scripts and the Tailwind CDN build, so an enforcing CSP would break
them. Tighten and switch to enforcing later, after report collection.
"""
from __future__ import annotations

# Report-Only: allow today's inline scripts, Tailwind CDN, fonts and
# image CDNs, while still forbidding plugins and unexpected frames.
CSP_REPORT_ONLY = (
    "default-src 'self'; "
    "script-src 'self' 'unsafe-inline' 'unsafe-eval' https://cdn.tailwindcss.com "
    "https://cdn.jsdelivr.net https://unpkg.com; "
    "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com "
    "https://cdn.jsdelivr.net https://cdn.tailwindcss.com; "
    "img-src 'self' data: blob: https:; "
    "font-src 'self' data: https://fonts.gstatic.com; "
    "connect-src 'self' https: wss:; "
    "frame-ancestors 'self'; "
    "base-uri 'self'; "
    "object-src 'none'; "
    "form-action 'self'"
)

HSTS = "max-age=31536000; includeSubDomains"


def _is_https(request) -> bool:
    if getattr(request, "is_secure", False):
        return True
    proto = (request.headers.get("X-Forwarded-Proto") or "").split(",")[0].strip().lower()
    return proto == "https"


def apply_security_headers(response, request):
    """Mutate and return *response*. Never raises to the caller."""
    headers = response.headers
    headers.setdefault("X-Content-Type-Options", "nosniff")
    headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    headers.setdefault("Content-Security-Policy-Report-Only", CSP_REPORT_ONLY)
    if _is_https(request):
        headers.setdefault("Strict-Transport-Security", HSTS)
    return response
