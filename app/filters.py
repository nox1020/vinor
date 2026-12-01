# app/filters.py
from datetime import datetime

def _parse_any_date(value):
    if isinstance(value, datetime):
        return value
    if isinstance(value, str):
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y/%m/%d %H:%M:%S", "%Y-%m-%d", "%Y/%m/%d"):
            try:
                return datetime.strptime(value, fmt)
            except Exception:
                pass
    return None

def date_ymd(value, default="-"):
    dt = _parse_any_date(value)
    if dt:
        return dt.strftime("%Y/%m/%d")
    if isinstance(value, str) and value:
        return value.split(" ")[0].replace("-", "/")
    return default

def basename(value):
    if value is None:
        return ""
    s = str(value).replace("\\", "/")
    return s.rsplit("/", 1)[-1]



def listing_deed_label(land):
    from app.listings.deed import ensure_deed_fields, deed_type_label
    if not isinstance(land, dict):
        return ""
    ensure_deed_fields(land)
    return deed_type_label(land.get("deed_type"))


def listing_deed_review_label(land_or_status):
    from app.listings.deed import review_status_label, listing_review_status
    if isinstance(land_or_status, dict):
        return review_status_label(listing_review_status(land_or_status))
    return review_status_label(land_or_status)


def register_filters(app):
    app.add_template_filter(date_ymd, "date_ymd")
    app.add_template_filter(basename, "basename")
    app.add_template_filter(listing_deed_label, "deed_label")
    app.add_template_global(listing_deed_label, "listing_deed_label")
    app.add_template_global(listing_deed_review_label, "listing_deed_review_label")
