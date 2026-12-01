# app/api/express.py
# -*- coding: utf-8 -*-
"""
Express Listings API endpoints for Vinor Express feature
"""

from flask import Blueprint, jsonify, request, current_app, make_response, session, url_for
from app.utils.storage import load_express_lands_cached, get_lands_file_stats, load_express_reposts, load_express_partners, load_settings
from app.utils.images import normalize_upload_url, gallery_display_url


def _cover_image_urls(cover) -> tuple[str, str, str]:
    url = normalize_upload_url(cover) if cover else ""
    thumb = gallery_display_url(cover) if cover else ""
    return thumb, url, url
from app.utils.public_listings import public_listing_view
from app.utils.share_tokens import encode_partner_ref
from app.utils.apk_version import android_apk_version_payload
from app.utils.short_urls import canonical_public_apk_download_url

express_api_bp = Blueprint('express_api', __name__, url_prefix='/api')

_PUBLIC_HOST = "https://vinor.ir"


def _android_apk_source_url(settings: dict) -> str:
    """Absolute /uploads/apk/... — always ungated; fallback if /d is misconfigured."""
    raw = (settings.get("android_apk_url") or "").strip()
    if not raw:
        return ""
    if raw.startswith("/uploads/"):
        return f"{_PUBLIC_HOST}{raw}"
    if raw.startswith("https://vinor.ir/uploads/") or raw.startswith("https://www.vinor.ir/uploads/"):
        return raw.replace("https://www.vinor.ir/", f"{_PUBLIC_HOST}/", 1)
    return ""


@express_api_bp.route('/app/version', methods=['GET'])
def get_app_version():
    """
    آخرین نسخه اپ اندروید (براساس تنظیمات پنل ادمین)
    """
    try:
        settings = load_settings() or {}
        ver = android_apk_version_payload(settings)
        payload = {
            "success": True,
            "android_apk_version": ver.get("android_apk_version") or "",
            "android_apk_version_name": ver.get("android_apk_version_name") or "",
            "android_apk_version_code": ver.get("android_apk_version_code") or 0,
            "android_apk_min_supported_version_code": ver.get(
                "android_apk_min_supported_version_code"
            )
            or 0,
            # Absolute https://vinor.ir/d/... for Android trust + DownloadManager
            "android_apk_url": canonical_public_apk_download_url(settings) or "",
            # Direct uploads path (public prefix) — client may fall back if /d fails
            "android_apk_source_url": _android_apk_source_url(settings),
            "android_apk_updated_at": settings.get("android_apk_updated_at") or "",
            "android_apk_size_bytes": settings.get("android_apk_size_bytes") or "",
            "android_apk_sha256": settings.get("android_apk_sha256") or "",
            "android_apk_original_name": settings.get("android_apk_original_name") or "",
        }
        resp = make_response(jsonify(payload))
        # No SW/browser cache for version — update banner must stay fresh
        resp.headers["Cache-Control"] = "no-store, max-age=0"
        resp.headers["Vary"] = "Accept-Encoding"
        return resp
    except Exception as e:
        current_app.logger.error("Error reading app version: %s", e, exc_info=True)
        return jsonify({"success": False, "error": "version_unavailable"}), 500

@express_api_bp.route('/express/app-version', methods=['GET'])
def get_app_version_alias():
    """
    Alias برای سازگاری با SW اکسپرس: /api/express/app-version
    """
    return get_app_version()

@express_api_bp.route('/express-listings')
def get_express_listings():
    """Get all express listings (بهینه شده)"""
    try:
        express_lands = load_express_lands_cached()
        stats = get_lands_file_stats()
        etag = stats.get("etag")

        # ETag short-circuit
        inm = request.headers.get("If-None-Match")
        if inm and etag and inm == etag:
            resp = make_response(("", 304))
            resp.headers['ETag'] = etag
            resp.headers['Cache-Control'] = 'public, max-age=60, stale-while-revalidate=120'
            return resp

        # فیلتر فقط approved
        express_lands = [l for l in express_lands if l.get('express_status') == 'approved']
        public_lands = []
        for land in express_lands:
            if not isinstance(land, dict):
                continue
            images = land.get('images') or []
            cover = _cover_image_urls(images[0] if images else None)
            public_lands.append(public_listing_view(land, cover=cover))

        response = make_response(jsonify({
            'success': True,
            'lands': public_lands,
            'count': len(public_lands)
        }))
        response.headers['Cache-Control'] = 'public, max-age=60, stale-while-revalidate=120'
        if etag:
            response.headers['ETag'] = etag
        return response
    except Exception as e:
        current_app.logger.error(f"Error loading express listings: {e}")
        return jsonify({
            'success': False,
            'error': 'خطا در بارگذاری آگهی‌های اکسپرس'
        }), 500

@express_api_bp.route('/express-search')
def express_search():
    """جستجوی زنده در فایل‌های اکسپرس (بهینه شده)"""
    try:
        query = request.args.get('q', '').strip().lower()
        from app.listings.deed import (
            listing_matches_deed,
            normalize_deed_filter,
            public_deed_payload,
            redact_document_fields,
        )
        deed = normalize_deed_filter(request.args.get('deed'))
        
        # استفاده از کش بهینه شده
        express_lands = load_express_lands_cached() or []
        stats = get_lands_file_stats()
        # ETag را به پارامتر جستجو وابسته می‌کنیم
        base_etag = stats.get("etag") or 'W/"lands"'
        etag = f'{base_etag}-search-{hash((query, deed)) & 0xffff:x}'
        inm = request.headers.get("If-None-Match")
        if inm and etag and inm == etag:
            resp = make_response(("", 304))
            resp.headers['ETag'] = etag
            resp.headers['Cache-Control'] = 'public, max-age=30, stale-while-revalidate=60'
            return resp
        
        # جستجو (بهینه شده)
        if query:
            search_terms = query.split()
            def _matches(land):
                search_text = ' '.join([
                    str(land.get('title', '')),
                    str(land.get('location', '')),
                    str(land.get('category', '')),
                    str(land.get('description', ''))
                ]).lower()
                return all(term in search_text for term in search_terms)
            express_lands = [l for l in express_lands if _matches(l)]

        if deed:
            express_lands = [l for l in express_lands if listing_matches_deed(l, deed)]
        
        # کاهش حجم داده + افزودن لینک thumb/full برای کاور
        minimal_lands = []
        for land in express_lands[:50]:  # محدود کردن به 50 نتیجه اول
            images = land.get('images', []) or []
            cover = images[0] if images else None
            thumb, full, raw = _cover_image_urls(cover)
            deed_fields = public_deed_payload(land)
            minimal_lands.append(redact_document_fields({
                'code': land.get('code'),
                'title': land.get('title'),
                'location': land.get('location'),
                'images': images[:1],
                'image_thumb': thumb,
                'image_full': full,
                'image_raw': raw,
                'video': land.get('video'),
                'deed_type': deed_fields.get('deed_type') or '',
                'deed_type_label': deed_fields.get('deed_type_label') or '',
            }))
        
        response = make_response(jsonify({
            'success': True,
            'lands': minimal_lands,
            'count': len(express_lands)
        }))
        response.headers['Cache-Control'] = 'public, max-age=30, stale-while-revalidate=60'
        response.headers['Vary'] = 'Accept-Encoding'
        if etag:
            response.headers['ETag'] = etag
        return response
    except Exception as e:
        current_app.logger.error(f"Error in express search: {e}", exc_info=True)
        return jsonify({
            'success': False,
            'error': 'خطا در جستجو'
        }), 500

@express_api_bp.route('/express-list')
def express_list():
    """API برای infinite scroll - لیست فایل‌های اکسپرس با صفحه‌بندی (بهینه شده برای سرعت)"""
    try:
        page = int(request.args.get('page', 1) or 1)
        per_page = int(request.args.get('per_page', 30) or 30)
        search_query = request.args.get('q', '').strip().lower()
        
        # استفاده از کش بهینه شده برای فایل‌های اکسپرس
        express_lands = load_express_lands_cached() or []
        stats = get_lands_file_stats()
        base_etag = stats.get("etag") or 'W/"lands"'
        etag = f'{base_etag}-list-p{page}-pp{per_page}-q{hash(search_query) & 0xffff:x}'
        inm = request.headers.get("If-None-Match")
        if inm and etag and inm == etag:
            resp = make_response(("", 304))
            resp.headers['ETag'] = etag
            resp.headers['Cache-Control'] = 'public, max-age=60, stale-while-revalidate=120'
            return resp
        
        # جستجو (فقط در صورت نیاز)
        if search_query:
            # بهینه‌سازی: استفاده از list comprehension سریع‌تر
            search_terms = search_query.split()
            def _matches(land):
                # ساخت یک رشته واحد برای جستجوی سریع‌تر
                search_text = ' '.join([
                    str(land.get('title', '')),
                    str(land.get('location', '')),
                    str(land.get('category', '')),
                    str(land.get('description', ''))
                ]).lower()
                return all(term in search_text for term in search_terms)
            express_lands = [l for l in express_lands if _matches(l)]
        
        # تزریق بازنشرها در ابتدای لیست (سبک ریتوییت)
        try:
            reposts = load_express_reposts() or []
        except Exception:
            reposts = []
        if reposts:
            # ساخت آیتم‌های boost از بازنشرها
            code_to_land = {str(l.get('code')): l for l in express_lands}
            try:
                partners = load_express_partners() or []
            except Exception:
                partners = []
            phone_to_name = {str(p.get('phone') or ''): (p.get('name') or 'همکار') for p in partners if isinstance(p, dict)}
            boost_items = []
            for r in reposts[-100:][::-1]:
                c = str(r.get('code') or '')
                phone = str(r.get('partner_phone') or '')
                land = code_to_land.get(c)
                if land and phone:
                    item = dict(land)
                    try:
                        item['_share_token'] = encode_partner_ref(phone)
                    except Exception:
                        item['_share_token'] = ''
                    item['_repost_by_name'] = phone_to_name.get(phone) or 'همکار'
                    boost_items.append(item)
            express_lands = boost_items + express_lands

        # صفحه‌بندی
        total = len(express_lands)
        pages = max(1, (total + per_page - 1) // per_page)
        page = max(1, min(page, pages))
        
        start_idx = (page - 1) * per_page
        end_idx = start_idx + per_page
        paginated_lands = express_lands[start_idx:end_idx]
        
        # کاهش حجم داده: فقط فیلدهای ضروری + thumb/full
        minimal_lands = []
        for land in paginated_lands:
            images = land.get('images', []) or []
            cover = images[0] if images else None
            thumb, full, raw = _cover_image_urls(cover)
            minimal_lands.append({
                'code': land.get('code'),
                'title': land.get('title'),
                'location': land.get('location'),
                'category': land.get('category'),
                'images': images[:1],  # فقط اولین تصویر
                'image_thumb': thumb,
                'image_full': full,
                'image_raw': raw,
                'video': land.get('video'),
                'price_total': land.get('price_total'),
                'created_at': land.get('created_at'),
                '_share_token': land.get('_share_token',''),
                '_repost_by_name': land.get('_repost_by_name',''),
            })
        
        response = make_response(jsonify({
            'success': True,
            'lands': minimal_lands,
            'pagination': {
                'page': page,
                'pages': pages,
                'total': total,
                'per_page': per_page,
                'has_next': page < pages,
                'has_prev': page > 1
            }
        }))
        
        # اضافه کردن cache headers برای سرعت بیشتر
        response.headers['Cache-Control'] = 'public, max-age=60, stale-while-revalidate=120'
        response.headers['Vary'] = 'Accept-Encoding'
        if etag:
            response.headers['ETag'] = etag
        
        return response
    except Exception as e:
        current_app.logger.error(f"Error in express list API: {e}", exc_info=True)
        return jsonify({
            'success': False,
            'error': 'خطا در بارگذاری فایل‌ها'
        }), 500

@express_api_bp.route('/express/<string:code>')
def get_express_detail(code):
    """Get express listing detail (بهینه شده)"""
    try:
        express_lands = load_express_lands_cached()
        stats = get_lands_file_stats()
        base_etag = stats.get("etag") or 'W/"lands"'
        express_land = next((land for land in express_lands if land.get('code') == code), None)
        
        if not express_land:
            return jsonify({
                'success': False,
                'error': 'آگهی اکسپرس یافت نشد'
            }), 404
        
        etag = f'{base_etag}-detail-{code}'
        inm = request.headers.get("If-None-Match")
        if inm and etag and inm == etag:
            resp = make_response(("", 304))
            resp.headers['ETag'] = etag
            resp.headers['Cache-Control'] = 'public, max-age=300, stale-while-revalidate=600'
            return resp

        images = express_land.get('images') or []
        cover = _cover_image_urls(images[0] if images else None)
        public_land = public_listing_view(express_land, cover=cover)

        response = make_response(jsonify({
            'success': True,
            'land': public_land
        }))
        response.headers['Cache-Control'] = 'public, max-age=300, stale-while-revalidate=600'
        response.headers['Vary'] = 'Accept-Encoding'
        response.headers['ETag'] = etag
        return response
    except Exception as e:
        current_app.logger.error(f"Error loading express detail: {e}")
        return jsonify({
            'success': False,
            'error': 'خطا در بارگذاری جزئیات آگهی'
        }), 500

@express_api_bp.route('/express/<string:code>/contact', methods=['POST'])
def express_contact_request(code):
    """Handle contact request for express listing"""
    try:
        data = request.get_json()
        name = data.get('name', '').strip()
        phone = data.get('phone', '').strip()
        message = data.get('message', '').strip()
        
        if not name or not phone:
            return jsonify({
                'success': False,
                'error': 'نام و شماره تماس الزامی است'
            }), 400
        
        # Get express land details (بهینه شده)
        express_lands = load_express_lands_cached()
        express_land = next((land for land in express_lands if land.get('code') == code), None)
        
        if not express_land:
            return jsonify({
                'success': False,
                'error': 'آگهی اکسپرس یافت نشد'
            }), 404
        
        from datetime import datetime

        from app.auth.otp.phone import canonical_mobile, is_canonical_mobile
        from app.utils.storage import load_consults, save_consults

        mobile = canonical_mobile(phone)
        if not is_canonical_mobile(mobile):
            return jsonify({
                'success': False,
                'error': 'شماره تماس نامعتبر است'
            }), 400

        consults = load_consults() or []
        if not isinstance(consults, list):
            consults = []
        consults.append({
            "name": name,
            "phone": mobile,
            "message": message,
            "code": code,
            "date": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "source": "express_contact",
        })
        try:
            save_consults(consults)
        except Exception:
            current_app.logger.exception("express contact request failed to persist")
            return jsonify({
                'success': False,
                'error': 'ثبت درخواست ممکن نشد. کمی بعد دوباره تلاش کنید.'
            }), 500

        return jsonify({
            'success': True,
            'message': 'درخواست شما ثبت شد. تیم پشتیبانی وینور با شما تماس خواهد گرفت.'
        })
        
    except Exception as e:
        current_app.logger.error(f"Error handling express contact request: {e}")
        return jsonify({
            'success': False,
            'error': 'خطا در ارسال درخواست'
        }), 500

@express_api_bp.route('/menu', methods=['GET'])
def get_menu():
    """API endpoint برای دریافت منوی فوتر - هماهنگ با بک‌اند"""
    try:
        # بررسی اینکه آیا کاربر لاگین است یا نه
        is_logged_in = bool(session.get('user_phone') or session.get('user_id'))
        
        # بررسی اینکه آیا کاربر همکار تأییدشده اکسپرس است یا نه
        is_express_partner = False
        if session.get('user_phone'):
            try:
                if 'VINOR_IS_EXPRESS_PARTNER' in session:
                    is_express_partner = bool(session.get('VINOR_IS_EXPRESS_PARTNER'))
                else:
                    me = str(session.get("user_phone") or "").strip()
                    _partners = load_express_partners()
                    is_express_partner = any(
                        isinstance(p, dict)
                        and str(p.get("phone") or "").strip() == me
                        and (str(p.get("status") or "").lower() == "approved" or p.get("status") is True)
                        for p in (_partners or [])
                    )
            except Exception:
                is_express_partner = False
        
        # منوی پرتال — کیف پول برای همهٔ کاربران لاگین‌شده (کاربر عادی: صفحهٔ دعوت همکاری)
        partner_menu = [
            {'key': 'home', 'endpoint': 'express_partner.home', 'icon': 'fa-home', 'label': 'داشبورد'},
            {'key': 'commissions', 'endpoint': 'express_partner.commissions', 'icon': 'fa-wallet', 'label': 'کیف پول', 'disabled': not is_logged_in},
            {'key': 'profile', 'endpoint': 'express_partner.home', 'icon': 'fa-user', 'label': 'منو'},
        ]
        
        # همیشه منوی همکار را نمایش بده (در هر دو حالت وارد شده و وارد نشده)
        # تبدیل endpoint به URL
        menu_items = []
        for item in partner_menu:
            menu_item = dict(item)
            try:
                if item.get('key') == 'profile':
                    menu_item['url'] = url_for('express_partner.home', menu=1)
                else:
                    menu_item['url'] = url_for(item['endpoint'])
            except Exception as url_error:
                # در صورت خطا، از endpoint به عنوان URL استفاده کن
                current_app.logger.debug(f"Error generating URL for {item['endpoint']}: {url_error}")
                menu_item['url'] = (
                    '/express/partner/home?menu=1'
                    if item.get('key') == 'profile'
                    else f"/express/partner/{item['key']}"
                )
            # حذف endpoint از دیکشنری نهایی (فقط url را نگه دار)
            if 'endpoint' in menu_item:
                del menu_item['endpoint']
            menu_items.append(menu_item)
        
        response = make_response(jsonify({
            'success': True,
            'menu': menu_items,
            'is_logged_in': is_logged_in,
            'is_express_partner': is_express_partner
        }))
        # غیرفعال کردن cache برای منو تا تغییرات وضعیت لاگین فوراً اعمال شود
        response.headers['Cache-Control'] = 'no-cache, no-store, must-revalidate'
        response.headers['Pragma'] = 'no-cache'
        response.headers['Expires'] = '0'
        return response
        
    except Exception as e:
        current_app.logger.error(f"Error loading menu: {e}", exc_info=True)
        # در صورت خطا، منوی پیش‌فرض همکار را برگردان
        return jsonify({
            'success': True,
            'menu': [
                {'key': 'home', 'url': '/express/partner/home', 'icon': 'fa-home', 'label': 'داشبورد'},
                {'key': 'commissions', 'url': '/express/partner/commissions', 'icon': 'fa-wallet', 'label': 'کیف پول', 'disabled': True},
                {'key': 'profile', 'url': '/express/partner/home?menu=1', 'icon': 'fa-user', 'label': 'منو'},
            ],
            'is_logged_in': False,
            'is_express_partner': False
        }), 200
