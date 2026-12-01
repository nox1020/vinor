# -*- coding: utf-8 -*-
"""Marketer cooperation terms must describe automatic approval."""
from pathlib import Path

TERMS = (
    Path(__file__).resolve().parents[1]
    / "app/express_partner/templates/express_partner/cooperation_terms.html"
)


def test_cooperation_terms_describe_automatic_approval():
    text = TERMS.read_text(encoding="utf-8")
    assert "خودکار تأیید" in text or "به‌صورت خودکار تأیید" in text
    assert "تیم وینور پس از بررسی" not in text
    assert "به معنی تأیید نهایی نیست" not in text
