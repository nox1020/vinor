# -*- coding: utf-8 -*-
"""نوع سند آگهی (تک‌برگ / قولنامه‌ای / مشاع / سایر) و بررسی مدارک معامله."""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Tuple

SINGLE_DEED = "single_deed"
QOLNAMEH = "qolnameh"
MOSHA = "mosha"
OTHER = "other"

DEED_TYPES = (SINGLE_DEED, QOLNAMEH, MOSHA, OTHER)

DEED_TYPE_LABELS = {
    SINGLE_DEED: "تک‌برگ",
    QOLNAMEH: "قولنامه‌ای",
    MOSHA: "مشاع",
    OTHER: "سایر",
}

SOURCE_EXPLICIT = "explicit"
SOURCE_MAPPED = "mapped"
SOURCE_DEFAULT = "default"

REVIEW_NONE = ""
REVIEW_PENDING = "pending"
REVIEW_APPROVED = "approved"
REVIEW_REJECTED = "rejected"

REVIEW_LABELS = {
    REVIEW_NONE: "",
    REVIEW_PENDING: "مدارک در انتظار بررسی",
    REVIEW_APPROVED: "مدارک تأیید شد",
    REVIEW_REJECTED: "مدارک رد شد",
}

# مقادیر ذخیره‌شده یا نوشته‌شده در فرم/فیکسچر/متن راهنما.
# بنچاق سند قدیمی/غیرتک‌برگ است و به قولنامه‌ای نزدیک‌تر است.
# کد رهگیری‌دار یعنی قولنامه ثبت‌شده. سند مادر به «سایر» نگاشت می‌شود، نه تک‌برگ.
DEED_TYPE_MAP = {
    "سند تک برگ": SINGLE_DEED,
    "سند تک‌برگ": SINGLE_DEED,
    "سند تکبرگ": SINGLE_DEED,
    "تک برگ": SINGLE_DEED,
    "تک‌برگ": SINGLE_DEED,
    "تکبرگ": SINGLE_DEED,
    "سند مادر": OTHER,
    "قولنامه": QOLNAMEH,
    "قولنامه‌ای": QOLNAMEH,
    "قولنامه ای": QOLNAMEH,
    "بنچاق": QOLNAMEH,
    "کد رهگیری‌دار": QOLNAMEH,
    "کد رهگیری دار": QOLNAMEH,
    "کد رهگیری": QOLNAMEH,
    "مشاع": MOSHA,
}

DEED_FIELD_KEYS = (
    "deed_type",
    "deed_type_source",
    "deed_share_pct",
    "deed_tracking_code",
    "deed_docs_review",
    "deed_docs_review_note",
    "deed_docs_reviewed_at",
    "deed_docs_reviewed_by",
)

PUBLISH_ERRORS = {
    "deed_type_required": "نوع سند را انتخاب کنید.",
    "deed_share_required": "برای سند مشاع، درصد سهم را وارد کنید.",
    "deed_share_invalid": "درصد سهم مشاع باید بیشتر از صفر و حداکثر ۱۰۰ باشد.",
    "photos_required": "برای انتشار، حداقل یک عکس از ملک لازم است.",
}

DEAL_ERRORS = {
    "deed_docs_required": "برای ثبت معامله، ابتدا مدارک ملک را در ویرایش آگهی بارگذاری کنید.",
    "deed_docs_pending": "مدارک این آگهی هنوز توسط پشتیبانی وینور بررسی نشده است.",
    "deed_docs_rejected": "مدارک این آگهی رد شده است. پس از بارگذاری مجدد، منتظر بررسی پشتیبانی بمانید.",
}

_TRANSLATE = str.maketrans({
    "ي": "ی",
    "ك": "ک",
    "‌": "",  # ZWNJ
    "\u00a0": " ",
})


def deed_type_label(code: Any) -> str:
    return DEED_TYPE_LABELS.get(normalize_deed_code(code) or "", "")


def review_status_label(status: Any) -> str:
    key = str(status or "").strip().lower()
    return REVIEW_LABELS.get(key, "")


def normalize_deed_code(value: Any) -> Optional[str]:
    raw = str(value or "").strip().lower()
    if raw in DEED_TYPES:
        return raw
    return None


def _fold_old_value(value: Any) -> str:
    text = str(value or "").strip().translate(_TRANSLATE)
    return " ".join(text.split())


def map_legacy_deed_value(value: Any) -> Optional[str]:
    folded = _fold_old_value(value)
    if not folded:
        return None
    direct = DEED_TYPE_MAP.get(folded)
    if direct:
        return direct
    lower_map = {_fold_old_value(k): v for k, v in DEED_TYPE_MAP.items()}
    return lower_map.get(folded)


def infer_deed_from_listing(land: Dict[str, Any] | None) -> Tuple[str, str]:
    """(code, source). source=default یعنی «سایر» پرشده و در ویرایش باید دوباره انتخاب شود."""
    if not isinstance(land, dict):
        return OTHER, SOURCE_DEFAULT
    existing = normalize_deed_code(land.get("deed_type"))
    source = str(land.get("deed_type_source") or "").strip().lower()
    if existing and source in {SOURCE_EXPLICIT, SOURCE_MAPPED, SOURCE_DEFAULT}:
        return existing, source
    if existing:
        # از قبل ست شده ولی منبع مشخص نیست؛ انتخاب واقعی فرض می‌شود.
        return existing, SOURCE_EXPLICIT
    for raw in (land.get("document_type"), land.get("docs_status")):
        mapped = map_legacy_deed_value(raw)
        if mapped:
            return mapped, SOURCE_MAPPED
    extras = land.get("extras") if isinstance(land.get("extras"), dict) else {}
    for raw in (extras.get("document_type"), extras.get("docs_status")):
        mapped = map_legacy_deed_value(raw)
        if mapped:
            return mapped, SOURCE_MAPPED
    return OTHER, SOURCE_DEFAULT


def ensure_deed_fields(land: Dict[str, Any] | None) -> Dict[str, Any]:
    """فیلدهای نوع سند را روی آگهی (در حافظه) کامل می‌کند؛ فایل را نمی‌نویسد."""
    if not isinstance(land, dict):
        return {}
    code, source = infer_deed_from_listing(land)
    land["deed_type"] = code
    land["deed_type_source"] = source
    return land


def deed_choice_for_form(land: Dict[str, Any] | None) -> str:
    """برای فرم ویرایش: «سایر» مهاجرت‌شده بدون انتخاب واقعی، خالی برمی‌گردد."""
    if not isinstance(land, dict):
        return ""
    code, source = infer_deed_from_listing(land)
    if source == SOURCE_DEFAULT:
        return ""
    return code


def parse_share_pct(raw: Any) -> Optional[float]:
    if raw is None or raw is False:
        return None
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return float(raw)
    text = str(raw).strip().replace(",", ".").replace("٪", "").replace("%", "")
    text = text.translate(str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789"))
    if not text:
        return None
    try:
        return float(text)
    except (TypeError, ValueError):
        return None


def listing_photo_count(land: Dict[str, Any] | None, images: Any = None) -> int:
    rows = images if images is not None else (land or {}).get("images")
    if not isinstance(rows, list):
        return 0
    return sum(1 for item in rows if str(item or "").strip())


def listing_documents(land: Dict[str, Any] | None) -> List[str]:
    if not isinstance(land, dict):
        return []
    out: List[str] = []
    seen = set()
    rows = land.get("express_documents")
    if isinstance(rows, list):
        for item in rows:
            name = str(item or "").strip()
            if name and name not in seen:
                seen.add(name)
                out.append(name)
    for key in ("document_1", "document_2"):
        name = str(land.get(key) or "").strip()
        if name and name not in seen:
            seen.add(name)
            out.append(name)
    return out


def has_listing_documents(land: Dict[str, Any] | None) -> bool:
    return bool(listing_documents(land))


def apply_deed_from_form(land: Dict[str, Any], form: Any, *, explicit: bool) -> None:
    """از فرم HTML/JSON روی آگهی می‌نویسد."""
    get = form.get if form is not None and hasattr(form, "get") else lambda k, d="": d
    raw_type = get("deed_type")
    code = normalize_deed_code(raw_type)
    if code:
        land["deed_type"] = code
        land["deed_type_source"] = SOURCE_EXPLICIT if explicit or str(raw_type or "").strip() else SOURCE_DEFAULT
        if explicit:
            land["deed_type_source"] = SOURCE_EXPLICIT
    share = parse_share_pct(get("deed_share_pct"))
    if code == MOSHA and share is not None:
        land["deed_share_pct"] = share
    elif code != MOSHA:
        land.pop("deed_share_pct", None)
    elif share is None:
        land.pop("deed_share_pct", None)
    tracking = str(get("deed_tracking_code") or "").strip()
    if code == QOLNAMEH:
        if tracking:
            land["deed_tracking_code"] = tracking
        else:
            land.pop("deed_tracking_code", None)
    else:
        land.pop("deed_tracking_code", None)


def validate_for_public_publish(
    land: Dict[str, Any] | None,
    *,
    images: Any = None,
    require_explicit: bool = True,
) -> Optional[str]:
    """خطای انتشار عمومی. None یعنی قبول است."""
    row = land if isinstance(land, dict) else {}
    code = normalize_deed_code(row.get("deed_type"))
    source = str(row.get("deed_type_source") or "").strip().lower()
    if not code or (require_explicit and source == SOURCE_DEFAULT):
        return "deed_type_required"
    if code == MOSHA:
        share = parse_share_pct(row.get("deed_share_pct"))
        if share is None:
            return "deed_share_required"
        if share <= 0 or share > 100:
            return "deed_share_invalid"
    if listing_photo_count(row, images) < 1:
        return "photos_required"
    return None


def public_deed_payload(land: Dict[str, Any] | None) -> Dict[str, Any]:
    """فیلدهای امن برای کارت/جزئیات/API عمومی. بدون مسیر فایل."""
    row = ensure_deed_fields(dict(land or {})) if land else {}
    code = normalize_deed_code(row.get("deed_type")) or OTHER
    payload = {
        "deed_type": code,
        "deed_type_label": deed_type_label(code),
    }
    if code == MOSHA:
        share = parse_share_pct(row.get("deed_share_pct"))
        if share is not None:
            payload["deed_share_pct"] = share
    return payload


def listing_review_status(land: Dict[str, Any] | None) -> str:
    if not isinstance(land, dict):
        return REVIEW_NONE
    return str(land.get("deed_docs_review") or "").strip().lower()


def mark_docs_pending(land: Dict[str, Any]) -> None:
    if listing_review_status(land) == REVIEW_APPROVED:
        return
    land["deed_docs_review"] = REVIEW_PENDING


def set_docs_review(
    land: Dict[str, Any],
    status: str,
    *,
    note: str = "",
    actor: str = "",
    when: str = "",
) -> None:
    st = str(status or "").strip().lower()
    if st not in {REVIEW_PENDING, REVIEW_APPROVED, REVIEW_REJECTED}:
        raise ValueError("invalid review status")
    land["deed_docs_review"] = st
    land["deed_docs_review_note"] = str(note or "").strip()
    if when:
        land["deed_docs_reviewed_at"] = when
    if actor:
        land["deed_docs_reviewed_by"] = actor


def assert_documents_for_deal(land: Dict[str, Any] | None) -> Optional[str]:
    if not has_listing_documents(land):
        return "deed_docs_required"
    return None


def assert_docs_approved_for_payout(land: Dict[str, Any] | None) -> Optional[str]:
    if not has_listing_documents(land):
        return "deed_docs_required"
    st = listing_review_status(land)
    if st == REVIEW_APPROVED:
        return None
    if st == REVIEW_REJECTED:
        return "deed_docs_rejected"
    return "deed_docs_pending"


def redact_document_fields(payload: Any) -> Any:
    """مسیر/URL مدرک را از دیکشنری یا لیست پاسخ شریک/عمومی برمی‌دارد."""
    if isinstance(payload, list):
        return [redact_document_fields(item) for item in payload]
    if not isinstance(payload, dict):
        return payload
    blocked = {
        "express_documents",
        "document_1",
        "document_2",
        "document_url",
        "document_urls",
        "deed_documents",
        "deed_document_urls",
    }
    out = {}
    for key, value in payload.items():
        low = str(key).strip().lower()
        if low in blocked or low.endswith("_document_url") or low.endswith("_document_urls"):
            continue
        if isinstance(value, (dict, list)):
            out[key] = redact_document_fields(value)
        else:
            text = str(value)
            if "/express-docs/" in text.replace("\\", "/"):
                continue
            out[key] = value
    return out


def admin_document_hrefs(filenames: Iterable[str], url_for=None) -> List[Dict[str, str]]:
    links = []
    for name in filenames:
        fn = str(name or "").strip()
        if not fn:
            continue
        href = ""
        if url_for is not None:
            try:
                href = url_for("admin.serve_express_document", filename=fn)
            except Exception:
                href = ""
        links.append({"name": fn.rsplit("/", 1)[-1], "href": href})
    return links


def deed_options() -> List[Dict[str, str]]:
    return [{"value": code, "label": DEED_TYPE_LABELS[code]} for code in DEED_TYPES]


def normalize_deed_filter(raw: Any) -> str:
    """Valid deed query value, or '' if missing/invalid (treat as no filter)."""
    return normalize_deed_code(raw) or ""


def listing_matches_deed(land: Dict[str, Any] | None, want: Any) -> bool:
    code = normalize_deed_code(want)
    if not code:
        return True
    row = dict(land or {})
    ensure_deed_fields(row)
    return normalize_deed_code(row.get("deed_type")) == code
