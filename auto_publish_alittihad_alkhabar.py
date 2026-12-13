import fcntl
import os
import re
import sys
import time
from typing import Optional

# ══════════════════════════════════════════════════════════════════════
#  🔒 قفل ملف يمنع تشغيلين متزامنين لهذا السكربت (مثلاً لو تشغيل سابق
#  عبر cron لسه شغّال ولم ينتهِ خلال 5 دقائق، ولحق عليه تشغيل تالٍ).
#  بدون هذا القفل، عمليتان قد تعالجان نفس عنصر الفيد بنفس اللحظة تماماً
#  (نفس source_url ونفس created_at) لكن بصياغتين مختلفتين من Gemini
#  فيُنشر الخبر مرتين — وهي الحالة التي رُصدت فعلياً بقاعدة البيانات.
#  اللو ك غير محظر (non-blocking): لو تشغيل آخر ماسك القفل، هذا التشغيل
#  يخرج فوراً بدل ما ينتظر أو يعالج بالتوازي.
# ══════════════════════════════════════════════════════════════════════
# ملاحظة: على GitHub Actions لا حاجة فعلية لهذا القفل — كل تشغيلة على
# runner منفصل تماماً أصلاً. أبقيناه فقط لبقاء نفس السلوك لو شغّلت
# السكربت يدوياً من مكان آخر بالتوازي.
_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_DATA_DIR = os.environ.get("BOT_DATA_DIR", os.path.join(_SCRIPT_DIR, "hasad_data"))
LOCK_FILE_PATH = os.path.join(_DATA_DIR, "auto_publish_alittihad_alkhabar.lock")

sys.path.insert(0, _SCRIPT_DIR)

from alalam_breaking_publisher import publish_breaking_news, update_breaking_ticker
from hasad_news_bot_fixed import (
    log,
    INTER_ARTICLE_DELAY_SECONDS,
    RSS_MASA_URL,
    RSS_MASA_CATEGORY,
    RSS_ALITTIHAD_FULL_URL,
    RSS_ALITTIHAD_FULL_CATEGORY,
    RSS_ALKHABAR_FULL_URL,
    RSS_ALKHABAR_FULL_CATEGORY,
    RSS_YPAGENCY_FULL_URL,
    RSS_YPAGENCY_FULL_CATEGORY,
    RSS_YPAGENCY_OCCUPIED_PROVINCES_URL,
    RSS_YPAGENCY_OCCUPIED_PROVINCES_CATEGORY,
    RSS_YPAGENCY_GLOBAL_URL,
    RSS_YPAGENCY_GLOBAL_CATEGORY,
    RSS_YPAGENCY_ARAB_URL,
    RSS_YPAGENCY_ARAB_CATEGORY,
    RSS_YPAGENCY_GULF_URL,
    RSS_YPAGENCY_GULF_CATEGORY,
    RSS_YPAGENCY_REPORTS_URL,
    RSS_YPAGENCY_REPORTS_CATEGORY,
    RSS_YPAGENCY_ANALYSIS_URL,
    RSS_YPAGENCY_ANALYSIS_CATEGORY,
    RSS_YPAGENCY_OCCUPIED_PALESTINE_URL,
    RSS_YPAGENCY_OCCUPIED_PALESTINE_CATEGORY,
    NO_REWRITE_CATEGORIES,
    NO_IMAGE_CATEGORIES,
    FEATURED_SLIDER_CATEGORIES,
    DEFAULT_OPINION_AUTHOR,
    check_system_logs_size,
    check_and_notify_scheduled_posts,
    get_existing_source_urls,
    get_published_post_by_source_url,
    get_published_post_by_title,
    get_recent_published_titles,
    log_published_title,
    load_blocked_links,
    save_blocked_link,
    collect_recent_items,
    remove_duplicate_news,
    remove_raw_duplicate_news,
    remove_content_duplicate_news,
    get_recent_raw_items,
    log_raw_content,
    apply_full_extraction,
    build_prompt,
    call_with_rotation,
    get_category_id,
    get_post_image_urls,
    download_image_bytes,
    image_contains_blocked_logo,
    compress_image_to_webp,
    compress_image_to_thumbnail_webp,
    upload_image_to_supabase,
    generate_image_filename,
    fetch_og_image,
    word_stats,
    format_content_paragraphs,
    make_slug,
    get_or_create_author_id,
    sb_insert,
    seed_views,
    build_canonical_url,
    SHARE_BASE_URL,
    send_to_telegram,
    log_discovery_ready,
    apply_headline_design_to_image,
    HEADLINE_DESIGN_ENABLED,
    update_published_post_cover_image,
    update_published_post_video_url,
    ProviderTransientError,
    AllGeminiKeysCoolingDown,
    RateLimited,
    DailyQuotaExceeded,
    sb_headers,
    SUPABASE_URL,
    TABLE_NAME,
    REQUEST_TIMEOUT,
    YEMEN_TZ,
)
import json
import requests
from datetime import datetime, timezone
from telegram_source import (
    TelegramFileTooLargeError,
    clear_pending_twitter_triggers,
    commit_telegram_cursor,
    download_telegram_photo,
    extract_twitter_urgent_body,
    fetch_telegram_items,
    is_twitter_site_transfer_enabled,
    is_configured as is_telegram_source_configured,
    apply_twitter_site_transfer_mode,
    merge_photo_replies_with_news_items,
    strip_links,
)

# ══════════════════════════════════════════════════════════════════════
#  🔒 نسخة تلقائية مقيّدة — تعمل فقط على فيدات:
#     - المساء برس
#     - الاتحاد برس
#     - الخبر اليمني (موقوف مؤقتاً)
#     - وكالة الصحافة اليمنية (موقوف مؤقتاً)
#     - سكاي نيوز عربية (رياضة) (موقوف مؤقتاً)
#     - سكاي نيوز عربية (تكنولوجيا)
#  وتنشر تلقائياً (فوري) في قسم "أخبار وتقارير" (أو "رياضة"/"تكنولوجيا"
#  بحسب مصدر الخبر)
#  تُشغَّل عبر cron كل 5 دقائق — بدون أي تفاعل يدوي.
# ══════════════════════════════════════════════════════════════════════

# ══════════════════════════════════════════════════════════════════════
#  📋 ضخ مشاهدات تليجرام (حصاد تليجرام)
#  هذا السكربت لا يتعامل مع الضخ إطلاقاً ولا يعرف رابط منشور تليجرام
#  الناتج (send_to_telegram ترجع True/False فقط، لا رابطاً). اكتشاف
#  الرابط والضخ يتم بالكامل عبر منظومة مستقلة من سكربتين:
#    - hasad_telegram_scraper.py: يزحف على الصفحة العامة لمعاينة
#      القناة (t.me/s/hasadalyoum) بعد كل نشر ليكتشف رابط كل منشور
#      جديد فعلياً، ويضيفه لقائمة انتظار الضخ.
#    - hasad_telegram_booster.py: يضخ رابطاً واحداً فقط من هذه القائمة
#      في كل تشغيل له عبر cron كل 10 دقائق.
# ══════════════════════════════════════════════════════════════════════

TARGET_CATEGORY = "أخبار وتقارير"
URGENT_CATEGORY = "الأخبار العاجلة"
INTERNATIONAL_CATEGORY = "شؤون دولية"
SPORT_CATEGORY = "رياضة"
TECH_CATEGORY = "منوعات وتكنولوجيا"
WORLD_CATEGORY = "أخبار العالم"


def _process_late_telegram_photo_replies(photo_replies: list[dict]) -> bool:
    """إرفاق صور/روابط فيديو الردود بالمقالات المنشورة دون إعادة نشرها.

    يرجع True عند فشل مؤقت يستوجب إبقاء مؤشر Telegram لإعادة المحاولة.
    """
    retry_required = False
    for reply in photo_replies:
        source_url = reply.get("link")
        try:
            published_post = get_published_post_by_source_url(source_url)
        except Exception as error:
            log.error(
                "❌ تعذّر العثور على خبر Telegram لربط مرفق الرد (%s)؛ ستعاد المحاولة.",
                type(error).__name__,
            )
            retry_required = True
            continue

        if not published_post:
            log.info(
                "ℹ️ مرفق رد Telegram للمنشور %s ينتظر نشر الخبر الأصلي؛ ستعاد المحاولة.",
                reply.get("_telegram_reply_to_message_id"),
            )
            retry_required = True
            continue

        video_url = reply.get("_telegram_video_url")
        if video_url:
            try:
                if not update_published_post_video_url(published_post["id"], video_url):
                    retry_required = True
                    continue
                log.info(
                    "✅ حُدّث رابط فيديو الخبر المنشور «%s».",
                    published_post.get("title", "")[:70],
                )
            except Exception as error:
                log.error(
                    "❌ تعذّر تحديث رابط فيديو Telegram؛ ستعاد المحاولة (%s).",
                    type(error).__name__,
                )
                retry_required = True
                continue

        if not reply.get("_telegram_photo_file_id"):
            continue

        try:
            source_image = download_telegram_photo(reply["_telegram_photo_file_id"])
        except TelegramFileTooLargeError as error:
            log.warning("⚠️ صورة رد Telegram أكبر من حد التنزيل؛ لن تُرفق: %s", error)
            continue
        except Exception as error:
            log.error(
                "❌ تعذّر تنزيل صورة رد Telegram؛ ستعاد المحاولة (%s).",
                type(error).__name__,
            )
            retry_required = True
            continue

        try:
            image_url, _ = get_post_image_urls(
                None,
                headline_text=published_post.get("title"),
                source_image_bytes=source_image,
            )
        except Exception as error:
            log.error(
                "❌ تعذّرت معالجة صورة رد Telegram؛ ستعاد المحاولة (%s).",
                type(error).__name__,
            )
            retry_required = True
            continue
        if not image_url:
            log.warning("⚠️ لم تنتج معالجة صورة رد Telegram غلافًا؛ سيبقى الخبر بلا تغيير.")
            continue

        try:
            updated = update_published_post_cover_image(published_post["id"], image_url)
        except Exception as error:
            log.error(
                "❌ تعذّر تحديث صورة الخبر المنشور من رد Telegram؛ ستعاد المحاولة (%s).",
                type(error).__name__,
            )
            retry_required = True
            continue
        if not updated:
            log.error("❌ لم يُؤكَّد تحديث غلاف خبر Telegram؛ ستعاد المحاولة.")
            retry_required = True
            continue
        log.info(
            "✅ أُلحقت صورة رد Telegram بالخبر المنشور «%s».",
            published_post.get("title", "")[:70],
        )
    return retry_required


def _process_duplicate_telegram_media(duplicate_items: list[dict]) -> bool:
    """Attach Telegram media from a deduplicated item to its published match."""
    retry_required = False
    for item in duplicate_items:
        match_title = item.get("_duplicate_match_title")
        if not match_title:
            continue
        try:
            published_post = get_published_post_by_title(match_title)
        except Exception as error:
            log.error(
                "❌ تعذّر العثور على الخبر المنشور المطابق لإرفاق وسائط Telegram؛ ستعاد المحاولة (%s).",
                type(error).__name__,
            )
            retry_required = True
            continue
        if not published_post:
            log.warning(
                "⚠️ لم يُعثر على سجل منشور مطابق لعنوان التكرار «%s»؛ لم يُنشر خبر مكرر.",
                match_title[:70],
            )
            continue

        video_url = item.get("_telegram_video_url")
        if video_url and published_post.get("external_video_url") != video_url:
            try:
                if not update_published_post_video_url(published_post["id"], video_url):
                    retry_required = True
                    continue
                log.info(
                    "✅ أُرفق رابط فيديو Telegram بخبر مكرر مطابق «%s».",
                    published_post.get("title", match_title)[:70],
                )
            except Exception as error:
                log.error(
                    "❌ تعذّر تحديث فيديو المقال المطابق؛ ستعاد المحاولة (%s).",
                    type(error).__name__,
                )
                retry_required = True
                continue

        photo_file_id = item.get("_telegram_photo_file_id")
        if not photo_file_id:
            continue
        try:
            source_image = download_telegram_photo(photo_file_id)
            image_url, _ = get_post_image_urls(
                None,
                headline_text=published_post.get("title") or match_title,
                source_image_bytes=source_image,
            )
        except TelegramFileTooLargeError as error:
            log.warning("⚠️ صورة Telegram للخبر المكرر أكبر من حد التنزيل؛ لن تُرفق: %s", error)
            continue
        except Exception as error:
            log.error(
                "❌ تعذّر تنزيل/معالجة صورة الخبر المكرر؛ ستعاد المحاولة (%s).",
                type(error).__name__,
            )
            retry_required = True
            continue
        if not image_url:
            log.warning("⚠️ لم تنتج معالجة صورة Telegram للخبر المكرر غلافًا.")
            continue
        try:
            if not update_published_post_cover_image(published_post["id"], image_url):
                retry_required = True
                continue
            log.info(
                "✅ أُرفقت صورة Telegram بخبر مكرر مطابق «%s».",
                published_post.get("title", match_title)[:70],
            )
        except Exception as error:
            log.error(
                "❌ تعذّر تحديث صورة المقال المطابق؛ ستعاد المحاولة (%s).",
                type(error).__name__,
            )
            retry_required = True
    return retry_required


def _split_twitter_urgent_items(items: list[dict]) -> tuple[list[dict], list[dict]]:
    """Route only Telegram posts beginning with «تويتر» to verbatim breaking news."""
    regular_items = []
    urgent_items = []
    for item in items:
        if not item.get("_telegram_source"):
            regular_items.append(item)
            continue

        original_text = item.get("_telegram_original_raw_text", item.get("raw_body", ""))
        verbatim_text = extract_twitter_urgent_body(original_text)
        if verbatim_text is None:
            regular_items.append(item)
            continue
        # الأخبار العاجلة تُنشر بلا تذييل (يُحذف أعلاه) وبلا أي روابط.
        verbatim_text = strip_links(verbatim_text)
        if not verbatim_text.strip():
            log.warning("⚠️ تم تجاهل منشور Telegram بدأ بكلمة «تويتر» لكنه لا يحتوي نص خبر بعدها.")
            continue

        urgent_item = dict(item)
        urgent_item["_urgent_verbatim_text"] = verbatim_text
        urgent_item["raw_body"] = verbatim_text
        urgent_item["title"] = next(
            (line.strip() for line in verbatim_text.splitlines() if line.strip()),
            "",
        )
        urgent_items.append(urgent_item)
    return regular_items, urgent_items


def _publish_urgent_telegram_item(
    item: dict,
    existing_urls: set[str],
    blocked_links: set[str],
) -> bool:
    """Insert a marked Telegram post into the breaking-news category without rewriting."""
    source_url = str(item.get("link") or "")
    if not source_url or source_url in existing_urls or source_url in blocked_links:
        log.info("ℹ️ تخطي منشور عاجل من Telegram لأنه منشور أو محظور مسبقًا.")
        return True

    raw_content = str(item.get("_urgent_verbatim_text") or "")
    title = str(item.get("title") or "").strip()
    if not raw_content.strip() or not title:
        log.warning("⚠️ تخطي منشور Telegram العاجل لعدم وجود نص أو عنوان.")
        return True

    category_id = get_category_id(URGENT_CATEGORY)
    if not category_id:
        log.error("❌ قسم الأخبار العاجلة غير موجود في الموقع؛ سيعاد فحص منشور Telegram لاحقًا.")
        return False

    item_date = item["pub_date"].isoformat()
    words, reading_time = word_stats(raw_content)
    image_url = thumbnail_url = None
    photo_file_id = item.get("_telegram_photo_file_id")
    if photo_file_id:
        try:
            source_image = download_telegram_photo(photo_file_id)
        except TelegramFileTooLargeError as exc:
            log.warning("⚠️ صورة الخبر العاجل أكبر من حد التنزيل؛ سينشر النص دون صورة: %s", exc)
        except Exception as exc:
            log.error("❌ تعذّر تنزيل صورة الخبر العاجل من Telegram؛ ستعاد المحاولة: %s", exc)
            return False
        else:
            try:
                image_url, thumbnail_url = get_post_image_urls(
                    None,
                    headline_text=title,
                    source_image_bytes=source_image,
                )
            except Exception as exc:
                log.error("❌ تعذّرت معالجة صورة الخبر العاجل؛ ستعاد المحاولة: %s", exc)
                return False

    record = {
        "title": title,
        "slug": make_slug(title),
        "excerpt": title,
        "content": raw_content,
        "category_id": category_id,
        "source_type": "حصاد اليوم | أخبار عاجلة",
        "source_url": source_url,
        "status": "published",
        "word_count": words,
        "reading_time": reading_time,
        "created_at": item_date,
        "updated_at": item_date,
        "published_at": item_date,
        "featured_image": image_url,
        "thumbnail_image": thumbnail_url,
        "external_video_url": item.get("_telegram_video_url"),
        "is_featured": False,
        "is_breaking": True,
    }
    post_id = sb_insert(record)
    if not post_id:
        log.error("❌ فشل إدخال الخبر العاجل إلى الموقع؛ سيعاد فحص منشور Telegram لاحقًا.")
        return False

    log_published_title(record["title"], record["created_at"])
    log_raw_content(title, raw_content, record["created_at"])
    save_blocked_link(source_url)
    existing_urls.add(source_url)
    blocked_links.add(source_url)
    seed_views(post_id)
    ticker_path = os.path.join(_SCRIPT_DIR, "breaking-news.json")
    try:
        with open(ticker_path, encoding="utf-8") as ticker_file:
            ticker_items = json.load(ticker_file).get("items", [])
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        ticker_items = []
    ticker_items = [title] + [headline for headline in ticker_items if headline != title]
    try:
        update_breaking_ticker(ticker_items[:3])
    except Exception as exc:
        log.warning("⚠️ نُشر الخبر العاجل لكن تعذّر تحديث شريط العاجل: %s", exc)
    log.info("✅ نُشر خبر Telegram العاجل حرفيًا في الموقع: %s", title[:70])
    return True


# فيد الرياضة (سكاي نيوز عربية) — مضاف مباشرة هنا لأنه غير معرّف
# في hasad_news_bot_fixed
RSS_SKYNEWS_SPORT_URL = "https://www.skynewsarabia.com/rss/sport.xml"

# فيد التكنولوجيا (سكاي نيوز عربية) — نفس منطق فيد الرياضة تماماً
RSS_SKYNEWS_TECH_URL = "https://www.skynewsarabia.com/web/rss/technology.xml"

RSS_SKYNEWS_WORLD_URL = "http://www.skynewsarabia.com/web/rss/world.xml"

SELECTED_FEEDS = {
    RSS_MASA_URL: TARGET_CATEGORY,
    # RSS_ALITTIHAD_FULL_URL: TARGET_CATEGORY,  # موقوف مؤقتاً
    # RSS_ALKHABAR_FULL_URL: TARGET_CATEGORY,  # موقوف مؤقتاً
    # RSS_YPAGENCY_FULL_URL: RSS_YPAGENCY_FULL_CATEGORY,  # موقوف مؤقتاً
    RSS_YPAGENCY_OCCUPIED_PROVINCES_URL: RSS_YPAGENCY_OCCUPIED_PROVINCES_CATEGORY,
    # RSS_YPAGENCY_GLOBAL_URL: RSS_YPAGENCY_GLOBAL_CATEGORY,  # موقوف مؤقتاً
    # RSS_YPAGENCY_ARAB_URL: RSS_YPAGENCY_ARAB_CATEGORY,  # موقوف مؤقتاً
    # RSS_YPAGENCY_GULF_URL: RSS_YPAGENCY_GULF_CATEGORY,  # موقوف مؤقتاً
    # RSS_YPAGENCY_REPORTS_URL: RSS_YPAGENCY_REPORTS_CATEGORY,  # موقوف مؤقتاً
    # RSS_YPAGENCY_ANALYSIS_URL: RSS_YPAGENCY_ANALYSIS_CATEGORY,  # موقوف مؤقتاً
    # RSS_YPAGENCY_OCCUPIED_PALESTINE_URL: RSS_YPAGENCY_OCCUPIED_PALESTINE_CATEGORY,  # موقوف مؤقتاً
    RSS_SKYNEWS_SPORT_URL: SPORT_CATEGORY,
    RSS_SKYNEWS_TECH_URL: TECH_CATEGORY,
    RSS_SKYNEWS_WORLD_URL: WORLD_CATEGORY,
}

# ══════════════════════════════════════════════════════════════════════
#  🔢 الحد اليومي لعدد الأخبار المنشورة لكل قسم (من فيدات RSS فقط)
#  اليوم = من 00:00 إلى 23:59 بتوقيت اليمن (UTC+3).
#  أي قسم غير مذكور هنا = بلا حد. للتعديل غيّر الأرقام فقط.
# ══════════════════════════════════════════════════════════════════════
# أخطاء Gemini المؤقتة (حد معدّل، مهلة، تهدئة جميع المفاتيح). لا توقف التشغيل كله:
# يُتخطى الخبر ويبقى مؤهلاً للنشر في التشغيلة التالية.
GEMINI_OUTAGE_ERRORS = (
    ProviderTransientError,
    AllGeminiKeysCoolingDown,
    RateLimited,
    DailyQuotaExceeded,
)
# بعد هذا العدد من إخفاقات Gemini المتتالية نوقف معالجة بقية الأخبار في هذه
# التشغيلة بدل الاستمرار في إرهاق المفاتيح (كل خبر يستهلك كل المفاتيح).
MAX_CONSECUTIVE_GEMINI_FAILURES = 2

DAILY_CATEGORY_LIMITS = {
    TECH_CATEGORY: 2,    # منوعات وتكنولوجيا
    WORLD_CATEGORY: 5,   # أخبار العالم
}


def count_published_today(category_name: str) -> Optional[int]:
    """عدد أخبار البوت التي أُدخلت اليوم (بتوقيت اليمن) في القسم.
    يعتمد على جدول bot_post_inserts الذي يملؤه مشغّل في قاعدة البيانات لحظة
    إدخال كل خبر آلي، فلا تؤثر عليه تعديلات المحررين. حذف الخبر يخرجه من العدّ.
    يرجع None عند الفشل حتى لا يُتجاوز الحد بالخطأ."""
    category_id = get_category_id(category_name)
    if not category_id:
        return None
    day_start = datetime.now(YEMEN_TZ).replace(hour=0, minute=0, second=0, microsecond=0)
    try:
        r = requests.get(
            f"{SUPABASE_URL}/rest/v1/bot_post_inserts",
            headers=sb_headers(),
            params={
                "select": "post_id",
                "category_id": f"eq.{category_id}",
                "inserted_at": f"gte.{day_start.astimezone(timezone.utc).isoformat()}",
                "limit": "1000",
            },
            timeout=REQUEST_TIMEOUT,
        )
        if r.status_code != 200:
            log.warning("⚠️  تعذّر عدّ أخبار اليوم لقسم %s [%s]", category_name, r.status_code)
            return None
        return len(r.json())
    except Exception as exc:
        log.warning("⚠️  تعذّر عدّ أخبار اليوم لقسم %s: %s", category_name, exc)
        return None


def apply_daily_category_limits(items: list[dict]) -> list[dict]:
    """يقصّ الأخبار الجديدة لكل قسم بحسب ما تبقّى من حده اليومي (الأحدث أولاً).
    أخبار Telegram غير مشمولة. الأخبار المقصوصة لا تُحفظ ولا تُحظر."""
    items = sorted(items, key=lambda it: it["pub_date"], reverse=True)
    remaining: dict[str, Optional[int]] = {}
    kept = []
    for it in items:
        cat = it.get("category")
        limit = DAILY_CATEGORY_LIMITS.get(cat)
        if limit is None or it.get("_telegram_source") or it.get("_telegram_media_source"):
            kept.append(it)
            continue
        if cat not in remaining:
            done = count_published_today(cat)
            remaining[cat] = None if done is None else max(limit - done, 0)
            log.info("🔢 قسم %s: الحد اليومي %s، نُشر اليوم %s، المتبقي %s", cat, limit, done, remaining[cat])
        if not remaining[cat]:  # None (فشل العدّ) أو 0 → لا نشر
            continue
        remaining[cat] -= 1
        kept.append(it)
    return kept


EXTENDED_RESPONSE_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "title": {"type": "STRING"},
        "excerpt": {"type": "STRING"},
        "content": {"type": "STRING"},
        "news_scope": {"type": "STRING"},
    },
    "required": ["title", "excerpt", "content", "news_scope"],
}
TELEGRAM_EXTENDED_RESPONSE_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "title": {"type": "STRING"},
        "excerpt": {"type": "STRING"},
        "content": {"type": "STRING"},
        "news_scope": {"type": "STRING"},
        "houthi_iran_exclude": {"type": "BOOLEAN"},
    },
    "required": ["title", "excerpt", "content", "news_scope", "houthi_iran_exclude"],
}

# ══════════════════════════════════════════════════════════════════════
#  🌍 تمييز الأخبار الدولية عبر Gemini نفسه (وليس عبر breadcrumb الموقع،
#  لأنه تبيّن أنه غير موثوق/غير موجود أصلاً بهذه المصادر الثلاثة).
#  البرومبت الأصلي (build_prompt) يُستخدم كما هو حرفياً دون حذف أي حرف،
#  ويُضاف إليه فقط تعليمة تصنيف إضافية + حقل جديد بمخرجات JSON.
# ══════════════════════════════════════════════════════════════════════

SCOPE_INSTRUCTIONS_SUFFIX = """
تصنيف إضافي إلزامي (بالإضافة لما سبق، لا يلغي أي تعليمة سابقة):
بعد إعادة الصياغة، حدد نطاق الخبر عبر حقل إضافي باسم "news_scope"، بقيمة واحدة فقط من اثنتين:

- "دولي": إذا كان الخبر يتناول بشكل أساسي حدثاً أو شأناً خارج اليمن، باستثناء الشؤون الداخلية السعودية. ويشمل ذلك أخبار إيران، إسرائيل، أمريكا، دول الخليج، الأمم المتحدة، أو أي قضية دولية/إقليمية لا يشكل فيها الشأن اليمني المحور الرئيسي المباشر للخبر.
- "يمني": إذا كان الخبر يتناول بشكل أساسي شأناً يمنياً داخلياً (سياسياً، عسكرياً، اقتصادياً، اجتماعياً)، أو شأناً سعودياً داخلياً (سياسياً، عسكرياً، اقتصادياً، اجتماعياً). تُعامل الشؤون الداخلية السعودية على أنها "يمني" لأغراض إبقائها في قسم "أخبار وتقارير"، حتى لو تضمن الخبر إشارات لأطراف خارجية ضمن سياقه.

أعد كائن JSON النهائي بصيغة: {title, excerpt, content, news_scope}
"""


def rewrite_article_with_scope(
    title: str,
    body: str,
    category: str = "",
    video_url: Optional[str] = None,
    telegram_source: bool = False,
) -> Optional[dict]:
    """يستخدم برومبت hasad_news_bot_fixed.build_prompt كما هو دون أي تعديل
    أو حذف، ويضيف إليه فقط تعليمة تصنيف الخبر (دولي/يمني) في نهايته."""
    base_prompt = build_prompt(
        title, body, category,
        bypass_content_filters=telegram_source,
        video_url=video_url,
    )
    video_instruction = (
        f"\n\nرابط الفيديو محفوظ في حقل خارجي؛ لا تذكره أو تنسخه داخل title أو excerpt أو content: {video_url}"
        if video_url and not telegram_source else ""
    )
    prompt = base_prompt + SCOPE_INSTRUCTIONS_SUFFIX + video_instruction
    response_schema = TELEGRAM_EXTENDED_RESPONSE_SCHEMA if telegram_source else EXTENDED_RESPONSE_SCHEMA
    for attempt in range(1, 3):
        raw = call_with_rotation(prompt, schema=response_schema)
        try:
            data = json.loads(raw)
            if not all(k in data for k in ("title", "excerpt", "content", "news_scope")):
                if attempt < 2:
                    continue
                return None
            if video_url:
                video_pattern = re.escape(video_url.rstrip(".,؛،"))
                for field in ("title", "excerpt", "content"):
                    data[field] = re.sub(video_pattern, "", data[field], flags=re.IGNORECASE)
            return data
        except Exception as e:
            if attempt < 2:
                continue
            log.warning(f"  ⚠️  فشل تحليل رد Gemini: {e}")
            return None
    return None


def get_masa_image_url(source_image_url, article_url=None, headline_text=None):
    """نفس خط أنابيب get_post_image_urls القياسي بالضبط (تحميل ← فحص شعار
    محظور ← تصميم شريط العنوان أو ضغط WebP ← رفع ← توليد مصغّرة)، لكنه
    مخصّص فقط لأخبار فيد المساء برس، بحيث أي تعديل مستقبلي هنا لا يمس
    باقي الفيدات (الاتحاد/الخبر/سكاي نيوز) إطلاقاً. لو الصورة تحتوي شعار
    المساء برس أو كانت هي نفسها صورة الشعار (بعد إضافتها لمجلد
    blocked_logos)، تُستبعد ويُترك الخبر بدون صورة.
    Returns: (featured_url, thumbnail_url) — أي منهما قد يكون None عند الفشل."""
    if not source_image_url and article_url:
        source_image_url = fetch_og_image(article_url)
    if not source_image_url:
        return None, None
    raw_bytes = download_image_bytes(source_image_url)
    if not raw_bytes:
        return None, None
    if image_contains_blocked_logo(raw_bytes):
        log.info("  🚫 [المساء برس] الصورة تحتوي شعار المصدر — سيُنشر الخبر بدون صورة.")
        return None, None

    webp_bytes = None
    if headline_text and HEADLINE_DESIGN_ENABLED:
        webp_bytes = apply_headline_design_to_image(raw_bytes, headline_text)
        if webp_bytes:
            log.info("  📰  [المساء برس] صُممت صورة الخبر بشريط العنوان.")
        else:
            log.warning("  ⚠️  [المساء برس] تعذّر تصميم صورة العنوان — سيُتابع بالضغط العادي.")

    if not webp_bytes:
        webp_bytes = compress_image_to_webp(raw_bytes)
    if not webp_bytes:
        return None, None
    filename = generate_image_filename()
    public_url = upload_image_to_supabase(webp_bytes, filename)

    thumbnail_url = None
    try:
        thumb_bytes = compress_image_to_thumbnail_webp(raw_bytes)
        if thumb_bytes:
            thumb_filename = f"thumb-{filename}"
            thumbnail_url = upload_image_to_supabase(thumb_bytes, thumb_filename)
    except Exception as e:
        log.warning(f"  ⚠️  [المساء برس] تعذّر توليد الصورة المصغّرة: {e}")

    return public_url, thumbnail_url


def run():
    log.info("═" * 60)
    log.info("  📰  حصاد اليوم — تشغيل تلقائي (المساء برس + الاتحاد برس + سكاي نيوز تكنولوجيا) [الخبر اليمني ووكالة الصحافة اليمنية وسكاي نيوز رياضة موقوفة مؤقتاً]")
    log.info("═" * 60)

    check_system_logs_size()
    check_and_notify_scheduled_posts()

    try:
        breaking_count = publish_breaking_news()
        log.info(f"🚨 ناشر الأخبار العاجلة: تم نشر {breaking_count} خبرًا جديدًا")
    except Exception as exc:
        # فشل مصدر الأخبار العاجلة لا يعطل النشر المعتاد لبقية الفيدات.
        log.error(f"🚨 تعذّر تشغيل ناشر الأخبار العاجلة: {exc}")

    existing_urls = get_existing_source_urls()
    blocked_links = load_blocked_links()
    recent_published = get_recent_published_titles(hours=24)
    recent_raw = get_recent_raw_items()

    telegram_cursor = None
    telegram_source_error = None
    telegram_retry_required = False
    telegram_pending_user_ids: set[str] = set()
    try:
        if is_telegram_source_configured():
            telegram_items, telegram_cursor = fetch_telegram_items()
            transfer_to_twitter_enabled = is_twitter_site_transfer_enabled()
            telegram_items = apply_twitter_site_transfer_mode(
                telegram_items,
                transfer_to_twitter_enabled,
            )
            telegram_pending_user_ids = {
                str(item["_pending_twitter_user_id"])
                for item in telegram_items
                if item.get("_pending_twitter_user_id")
            }
            telegram_items, photo_replies = merge_photo_replies_with_news_items(
                telegram_items,
                existing_source_urls=existing_urls | blocked_links,
            )
            if photo_replies:
                telegram_retry_required = _process_late_telegram_photo_replies(photo_replies)
        else:
            telegram_items = []
        log.info(f"📨 عناصر Telegram الجديدة من القناة والخاص: {len(telegram_items)}")
    except Exception as exc:
        telegram_items = []
        telegram_source_error = exc
        log.error(f"❌ تعذّر جلب منشورات قناة Telegram المصدر: {exc}")

    def finalize_telegram_poll(retry_required: bool = False) -> None:
        if telegram_cursor is not None and not (retry_required or telegram_retry_required):
            commit_telegram_cursor(telegram_cursor)
            if telegram_pending_user_ids:
                clear_pending_twitter_triggers(telegram_pending_user_ids)
        if telegram_source_error:
            raise RuntimeError("Telegram source polling failed; see the logged error above.") from telegram_source_error

    items = collect_recent_items(SELECTED_FEEDS)
    items.extend(telegram_items)
    new_items = [
        it for it in items
        if it["link"] not in existing_urls and it["link"] not in blocked_links
    ]
    new_items, urgent_telegram_items = _split_twitter_urgent_items(new_items)
    duplicate_media_items: list[dict] = []
    # 🥇 الطبقة الأولى: مقارنة المتن الخام (قبل Gemini) — تمسك حالات نسخ
    # البيانات الرسمية حرفياً أو شبه حرفياً عبر عدة فيدات، وتوفر استدعاء
    # Gemini على الأخبار المكررة أصلاً.
    new_items = remove_raw_duplicate_news(
        new_items,
        history_items=recent_raw,
        duplicates_out=duplicate_media_items,
    )
    # 🥈 الطبقة الثانية: تشابه دلالي على العناوين، لالتقاط الحالات التي
    # أُعيدت صياغة عنوانها بشكل قريب من عنوان خبر آخر.
    new_items = remove_duplicate_news(
        new_items,
        history_items=recent_published,
        duplicates_out=duplicate_media_items,
    )
    # 🥉 الطبقة الثالثة: تشابه دلالي على مقدمة المحتوى + كيان مشترك إلزامي
    # (جهة/شخصية معروفة بالخبرين)، لالتقاط خبرين مكتوبين باستقلالية كاملة
    # (عنواناً ومتناً) عن نفس التصريح/الحدث — الحالة التي تفلت من الطبقتين
    # الأوليين لأن لا النص ولا العنوان متشابهان نصياً، لكن المحتوى والجهة
    # المعنية نفسها.
    new_items = remove_content_duplicate_news(
        new_items,
        history_items=recent_published,
        duplicates_out=duplicate_media_items,
    )
    if duplicate_media_items:
        telegram_retry_required = (
            _process_duplicate_telegram_media(duplicate_media_items)
            or telegram_retry_required
        )

    new_items = apply_daily_category_limits(new_items)

    # ─────────────────────────────────────────────────────────────
    # 🖼️ فيدات سكاي نيوز (الرياضة والتكنولوجيا) تزوّد رابط صورة مصغّرة
    # (thumbnail) ضمن عناصر الفيد نفسها، بجودة أقل من صورة المقال الفعلية.
    # بقية الفيدات (المساء برس مثلاً) لا توفر صورة إطلاقاً بالفيد،
    # فيعتمد السكربت تلقائياً على og:image من صفحة الخبر نفسها (أعلى
    # جودة). لتوحيد المنطق، نتجاهل هنا صورة الفيد المصغّرة لأخبار
    # سكاي نيوز فقط، لنجبر نفس آلية og:image عالية الجودة أن تُستخدم.
    # ─────────────────────────────────────────────────────────────
    for it in new_items:
        if it.get("source_feed") in (RSS_SKYNEWS_SPORT_URL, RSS_SKYNEWS_TECH_URL, RSS_SKYNEWS_WORLD_URL):
            it["image_url"] = None

    log.info("─" * 60)
    log.info(
        "✅ إجمالي الأخبار الجديدة المؤهلة للنشر: %s (منها %s عاجل حرفي من Telegram)",
        len(new_items) + len(urgent_telegram_items),
        len(urgent_telegram_items),
    )
    log.info("─" * 60)

    if not new_items and not urgent_telegram_items:
        log.info("لا يوجد أخبار جديدة حالياً.")
        finalize_telegram_poll()
        return

    if new_items:
        apply_full_extraction(new_items)
        if any(it.get("_excluded") and it.get("_telegram_media_source") for it in new_items):
            telegram_retry_required = True
        new_items = [it for it in new_items if not it.get("_excluded")]

    if not new_items and not urgent_telegram_items:
        log.info("لا يوجد أخبار جديدة حالياً بعد الاستبعاد.")
        finalize_telegram_poll()
        return

    ok = fail = skipped = 0

    for urgent_item in urgent_telegram_items:
        try:
            if _publish_urgent_telegram_item(urgent_item, existing_urls, blocked_links):
                ok += 1
            else:
                fail += 1
                telegram_retry_required = True
        except Exception as exc:
            log.error("❌ استثناء أثناء نشر خبر Telegram العاجل؛ سيعاد فحصه: %s", exc)
            fail += 1
            telegram_retry_required = True

    gemini_failures = 0
    delay_before_next = False
    for idx, it in enumerate(new_items):
        base_category = it["category"] or TARGET_CATEGORY
        is_opinion = base_category in NO_REWRITE_CATEGORIES

        if delay_before_next:
            time.sleep(INTER_ARTICLE_DELAY_SECONDS)
            delay_before_next = False
        log.info(f"✍️  إعادة صياغة: {it['title'][:60]}")
        try:
            rewritten = rewrite_article_with_scope(
                it["title"],
                it["raw_body"],
                base_category,
                video_url=it.get("_telegram_video_url"),
                telegram_source=bool(it.get("_telegram_source") or it.get("_telegram_media_source")),
            )
            gemini_failures = 0
        except GEMINI_OUTAGE_ERRORS as exc:
            gemini_failures += 1
            skipped += 1
            if it.get("_telegram_source") or it.get("_telegram_media_source"):
                telegram_retry_required = True
            log.warning(
                "⚠️  تعذّرت إعادة صياغة الخبر بسبب Gemini (%s: %s)؛ سيُعاد في التشغيلة القادمة: %s",
                type(exc).__name__, exc, it["title"][:60],
            )
            if gemini_failures >= MAX_CONSECUTIVE_GEMINI_FAILURES:
                remaining_items = new_items[idx + 1:]
                if any(r.get("_telegram_source") or r.get("_telegram_media_source") for r in remaining_items):
                    telegram_retry_required = True
                log.warning(
                    "🛑 توقف معالجة بقية الأخبار (%d متبقٍ) بعد %d إخفاقات Gemini متتالية؛ "
                    "ستُعالج في التشغيلة القادمة.",
                    len(remaining_items), gemini_failures,
                )
                break
            continue
        if not rewritten:
            if it.get("_telegram_source") or it.get("_telegram_media_source"):
                telegram_retry_required = True
            skipped += 1
            continue
        final_title = rewritten["title"].strip()
        final_excerpt = rewritten["excerpt"].strip()
        final_content = rewritten["content"]
        news_scope = (rewritten.get("news_scope") or "").strip()

        if it.get("source_feed") == RSS_YPAGENCY_FULL_URL and news_scope == "دولي":
            log.info(f"  🚫 [وكالة الصحافة اليمنية] تخطي خبر دولي: {it['title'][:60]}")
            if it.get("_telegram_media_source"):
                telegram_retry_required = True
            skipped += 1
            continue

        post_category = (
            INTERNATIONAL_CATEGORY
            if not it.get("_telegram_source") and news_scope == "دولي" and base_category not in (SPORT_CATEGORY, TECH_CATEGORY, WORLD_CATEGORY)
            else base_category
        )
        if post_category == INTERNATIONAL_CATEGORY:
            log.info(f"     ↳ 🌍 خبر دولي مصنَّف عبر Gemini — سيُنشر بقسم: {INTERNATIONAL_CATEGORY}")

        words, reading_time = word_stats(final_content)
        formatted_content = format_content_paragraphs(final_content)
        item_date = it["pub_date"].isoformat()

        telegram_image_bytes = None
        if it.get("_telegram_photo_file_id"):
            try:
                telegram_image_bytes = download_telegram_photo(it["_telegram_photo_file_id"])
            except TelegramFileTooLargeError as exc:
                log.warning(f"  ⚠️  {exc} سيُنشر الخبر النصي دون صورة.")
            except Exception as exc:
                log.error(f"  ❌ تعذّر تنزيل صورة منشور Telegram؛ سيُعاد الخبر في التشغيل التالي: {exc}")
                fail += 1
                continue

        category_id = get_category_id(post_category)
        if not category_id:
            fail += 1
            continue

        if post_category in NO_IMAGE_CATEGORIES:
            image_url, thumbnail_url = None, None
        elif it.get("_telegram_source") and telegram_image_bytes is None:
            # Telegram source links are private channel message URLs, not pages
            # from which an article image/og:image can be scraped.
            image_url, thumbnail_url = None, None
        elif it.get("source_feed") == RSS_MASA_URL:
            image_url, thumbnail_url = get_masa_image_url(
                it.get("image_url"), it.get("link"), headline_text=final_title,
            )
        else:
            image_url, thumbnail_url = get_post_image_urls(
                it.get("image_url"), it.get("link"), headline_text=final_title,
                source_image_bytes=telegram_image_bytes,
            )

        record = {
            "title": final_title,
            "slug": make_slug(final_title),
            "excerpt": final_excerpt,
            "content": formatted_content,
            "category_id": category_id,
            "source_type": "حصاد اليوم - خاص",
            "source_url": it["link"],
            "status": "published",
            "word_count": words,
            "reading_time": reading_time,
            "created_at": item_date,
            "updated_at": item_date,
            "published_at": item_date,
            "featured_image": image_url,
            "thumbnail_image": thumbnail_url,
            "external_video_url": it.get("_telegram_video_url"),
            "is_featured": post_category in FEATURED_SLIDER_CATEGORIES,
        }

        if is_opinion:
            opinion_author_name = it.get("author") or DEFAULT_OPINION_AUTHOR
            author_id = get_or_create_author_id(opinion_author_name)
            if author_id:
                record["author_id"] = author_id

        post_id = sb_insert(record)
        if post_id:
            ok += 1
            delay_before_next = True
            log_published_title(
                record["title"],
                record["created_at"],
                embedding=it.get("_title_embedding"),
                content_embedding=it.get("_content_embedding"),
                entities=it.get("_entities"),
            )
            log_raw_content(it["title"], it.get("raw_body", ""), record["created_at"])
            save_blocked_link(it["link"])  # منع إعادة النشر مستقبلاً حتى لو حُذف الخبر من الموقع
            seed_views(post_id)
            canonical_url = build_canonical_url(record["slug"], record.get("published_at") or record["created_at"])

            # إرسال الخبر إلى تليجرام. ملاحظة: send_to_telegram ترجع
            # True/False فقط (نجاح/فشل الإرسال) وليست رابط المنشور —
            # اكتشاف الرابط الفعلي يتم لاحقاً وبشكل مستقل تماماً عبر
            # سكربت hasad_telegram_scraper.py الذي يزحف على الصفحة
            # العامة لمعاينة القناة (t.me/s/hasadalyoum).
            send_to_telegram(
                record["title"],
                canonical_url,
                record.get("excerpt", ""),
                record.get("featured_image"),
                share_url=f"{SHARE_BASE_URL}/share/{post_id}",
                category=record.get("category_name") or it.get("category"),
                post_id=post_id,
            )

            log_discovery_ready([canonical_url])
        else:
            fail += 1

    log.info("═" * 60)
    log.info(f"📊 نُشر: {ok} / فشل: {fail} / تُخُطّي: {skipped}")
    log.info("═" * 60)
    finalize_telegram_poll(retry_required=fail > 0)


def _acquire_lock_or_exit():
    """يفتح ملف القفل ويحاول مسكه بشكل غير محظر (LOCK_EX | LOCK_NB). لو
    تشغيل آخر ماسكه فعلاً، يطبع تحذيراً بنفس نظام log ويخرج فوراً
    (exit code مختلف عن نجاح/فشل عادي حتى يظهر بوضوح لو رُوجعت السجلات).
    الملف نفسه يُفتح ويُبقى مفتوحاً طوال حياة العملية عمداً (لا يُغلق
    يدوياً) — القفل يتحرر تلقائياً عند خروج العملية مهما كان السبب
    (نجاح، فشل، استثناء غير متوقع)، فما فيه خطر قفل معلّق للأبد."""
    os.makedirs(os.path.dirname(LOCK_FILE_PATH), exist_ok=True)
    lock_file = open(LOCK_FILE_PATH, "w")
    try:
        fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        log.warning(
            "  🔒 تشغيل سابق لهذا السكربت لسه شغّال (القفل ممسوك) — "
            "تخطي هذا التشغيل بالكامل لمنع معالجة نفس الأخبار مرتين."
        )
        sys.exit(0)
    return lock_file  # يُبقى بمتغيّر حتى لا يُجمَّع بواسطة GC فيُغلَق القفل قبل الأوان


if __name__ == "__main__":
    _lock_handle = _acquire_lock_or_exit()
    run()
