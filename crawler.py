"""ماژول هوشمند اسکرپ و واکشی پست‌های برتر و پروکسی‌ها از کانال‌های تلگرام."""

import asyncio
from datetime import datetime
import html
import logging
import os
import random
import re
import tempfile
from typing import Any

import aiohttp

from config import TELEGRAM_PROXY
from database import (
    get_post_channels,
    get_proxy_channels,
    get_proxy_count,
    get_proxy_shortage_mode,
    get_used_proxy_urls,
    is_post_processed,
    log_activity,
    mark_post_processed,
    mark_proxies_used,
)
from utils import (
    clean_channel_ads,
    extract_post_elements,
    is_valid_proxy_url,
    parse_proxies_to_html,
    select_newest_proxies,
)

logger = logging.getLogger(__name__)

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9,fa;q=0.8",
}

_PROXY_LINK_RE = re.compile(
    r"(?:https?://(?:t|telegram)\.me/(?:proxy|socks)\?[^\s\)\"\'<>]+|tg://(?:proxy|socks)\?[^\s\)\"\'<>]+)",
    re.IGNORECASE,
)


def normalize_channel(raw: str) -> str:
    """تبدیل هر نوع ورودی (لینک، یوزرنیم با @ یا بدون @) به شناسه تمیز کانال."""
    raw = raw.strip()
    if "/" in raw:
        raw = raw.split("/")[-1]
    raw = raw.lstrip("@").strip()
    return raw


def get_http_proxy() -> str | None:
    """بررسی و اعتبارسنجی پروکسی HTTP/SOCKS برای اتصال."""
    if not TELEGRAM_PROXY:
        return None
    p = TELEGRAM_PROXY.strip()
    if p.startswith(("http://", "https://", "socks5://", "socks4://")) and "t.me/" not in p and "tg://" not in p:
        return p
    return None


MAX_HTML_BYTES = 2 * 1024 * 1024      # حداکثر 2MB برای صفحه وب کانال
MAX_MEDIA_BYTES = 20 * 1024 * 1024    # حداکثر 20MB برای دانلود مدیا

_HTTP_SESSION: aiohttp.ClientSession | None = None
_HTTP_SESSION_LOCK = asyncio.Lock()


async def _get_http_session() -> aiohttp.ClientSession:
    """دریافت نشست یکتای aiohttp برای جلوگیری از ساخت SSLContext در هر درخواست."""
    global _HTTP_SESSION
    async with _HTTP_SESSION_LOCK:
        if _HTTP_SESSION is not None and not _HTTP_SESSION.closed:
            return _HTTP_SESSION
        connector = aiohttp.TCPConnector(limit=10, limit_per_host=4, ttl_dns_cache=300)
        _HTTP_SESSION = aiohttp.ClientSession(
            headers=HEADERS,
            connector=connector,
            timeout=aiohttp.ClientTimeout(total=20),
        )
        return _HTTP_SESSION


async def close_http_session() -> None:
    """بستن تمیز نشست aiohttp هنگام خروج."""
    global _HTTP_SESSION
    async with _HTTP_SESSION_LOCK:
        if _HTTP_SESSION is not None and not _HTTP_SESSION.closed:
            await _HTTP_SESSION.close()
        _HTTP_SESSION = None


async def fetch_channel_html(channel_username: str) -> str | None:
    """دریافت صفحه وب عمومی کانال تلگرام با محدودیت حجم و نشست اشتراکی."""
    clean_username = normalize_channel(channel_username)
    if not clean_username or clean_username.startswith("+"):
        logger.warning("کانال خصوصی یا نامعتبر است: %s", channel_username)
        return None

    url = f"https://t.me/s/{clean_username}"
    proxy = get_http_proxy()

    try:
        session = await _get_http_session()
        async with session.get(url, proxy=proxy, timeout=aiohttp.ClientTimeout(total=15)) as resp:
            if resp.status != 200:
                logger.warning(
                    "خطا در دریافت کانال %s (کد وضعیت: %s)",
                    clean_username,
                    resp.status,
                )
                return None
            chunks: list[bytes] = []
            total = 0
            async for chunk in resp.content.iter_chunked(65536):
                total += len(chunk)
                if total > MAX_HTML_BYTES:
                    logger.warning("حجم صفحه کانال %s از حد مجاز گذشت و متوقف شد.", clean_username)
                    break
                chunks.append(chunk)
            return b"".join(chunks).decode("utf-8", errors="replace")
    except Exception as e:
        logger.error("خطا در ارتباط با کانال %s: %s", clean_username, e)
        return None



def _parse_number_with_suffix(val_str: str) -> int:
    """تبدیل مقادیری مثل 1.2K یا 🤣240 به عدد صحیح با استخراج دقیق ارقام."""
    if not val_str:
        return 0
    val_str = val_str.strip()
    m = re.search(r"([\d\.,]+)\s*([kKmM])?", val_str)
    if not m:
        return 0
    num_str = m.group(1).replace(",", "")
    suffix = (m.group(2) or "").upper()
    multiplier = 1
    if suffix == "K":
        multiplier = 1000
    elif suffix == "M":
        multiplier = 1000000
    try:
        return int(float(num_str) * multiplier)
    except ValueError:
        return 0


def parse_posts_from_html(html_content: str, channel_username: str) -> list[dict[str, Any]]:
    """پارس کردن پیام‌های کانال از کد HTML و استخراج مشخصات کامل."""
    clean_username = normalize_channel(channel_username)
    posts: list[dict[str, Any]] = []

    # شکستن به بلاک‌های پیام
    blocks = html_content.split('<div class="tgme_widget_message_wrap')
    for block in blocks[1:]:
        post_id_match = re.search(r'data-post="([^"]+)"', block)
        if not post_id_match:
            continue
        post_id = post_id_match.group(1)

        # محاسبه ری‌اکشن‌ها
        # ری‌اکشن‌ها در تلگرام وب در span.tgme_reaction یا tgme_widget_message_reaction_count هستند
        rx_matches = re.findall(
            r'<span class="tgme_reaction[^"]*"[^>]*>(.*?)</span>',
            block,
            re.DOTALL,
        )
        total_reactions = 0
        for rx in rx_matches:
            # حذف تگ‌ها برای استخراج عدد
            text_num = re.sub(r"<[^>]+>", "", rx).strip()
            total_reactions += _parse_number_with_suffix(text_num)

        # اگر فرمت دیگری از ری‌اکشن‌ها بود:
        widget_rx = re.findall(
            r'<span class="tgme_widget_message_reaction_count">([^<]+)</span>',
            block,
        )
        for wrx in widget_rx:
            total_reactions += _parse_number_with_suffix(wrx)

        # استخراج بازدید (views)
        views_match = re.search(
            r'<span class="tgme_widget_message_views">([^<]+)</span>',
            block,
        )
        views = _parse_number_with_suffix(views_match.group(1)) if views_match else 0

        # استخراج متن پیام (حذف ری‌اکشن‌ها و فوتر قبل از استخراج تا به هیچ وجه جزو متن نشوند)
        clean_block = re.sub(
            r'<div class="tgme_widget_message_reactions[^"]*"[^>]*>.*?</div>',
            "",
            block,
            flags=re.DOTALL,
        )
        clean_block = re.sub(
            r'<div class="tgme_widget_message_footer[^"]*"[^>]*>.*?</div>',
            "",
            clean_block,
            flags=re.DOTALL,
        )

        text_match = re.search(
            r'<div class="tgme_widget_message_text[^"]*"[^>]*>(.*?)</div>',
            clean_block,
            re.DOTALL,
        )
        raw_text = ""
        if text_match:
            raw_text = text_match.group(1)
            # تبدیل <br/> یا <br> به خط جدید
            raw_text = re.sub(r"<br\s*/?>", "\n", raw_text, flags=re.IGNORECASE)
            # حذف هرگونه تگ باقیمانده ری‌اکشن یا شمارنده آن
            raw_text = re.sub(r'<span class="tgme_reaction[^"]*"[^>]*>.*?</span>', '', raw_text, flags=re.DOTALL)
            raw_text = re.sub(r'<span class="tgme_widget_message_reaction[^"]*"[^>]*>.*?</span>', '', raw_text, flags=re.DOTALL)
            # حذف سایر تگ‌های HTML با حفظ متن
            raw_text = re.sub(r"<[^>]+>", "", raw_text)
            raw_text = html.unescape(raw_text).strip()

        cleaned_text, configs, inline_proxies = extract_post_elements(raw_text, [clean_username])

        # استخراج مدیا (عکس یا ویدیو)
        photo_match = re.search(
            r'background-image:url\(\'([^\']+)\'\)',
            block,
        )
        photo_url = photo_match.group(1) if photo_match else None

        video_match = re.search(r'<video[^>]+src="([^"]+)"', block)
        video_url = video_match.group(1) if video_match else None

        # بررسی ویدیوی تلگرام وب که توسط مرورگر پشتیبانی نشده ولی تامبنیل دارد
        video_thumb_match = re.search(
            r'class="tgme_widget_message_video_thumb"[^>]*style="background-image:url\(\'([^\']+)\'\)"',
            block,
        )
        video_thumb_url = video_thumb_match.group(1) if video_thumb_match else None

        media_type = None
        media_url = None
        if video_url:
            media_type = "video"
            media_url = video_url
        elif photo_url:
            media_type = "photo"
            media_url = photo_url
        elif video_thumb_url:
            media_type = "photo"
            media_url = video_thumb_url

        # فقط پست‌هایی که حداقل متن، کانفیگ یا مدیا دارند
        if not cleaned_text and not configs and not media_url:
            continue

        msg_num = 0
        try:
            msg_num = int(post_id.split("/")[-1])
        except Exception:
            pass

        posts.append(
            {
                "post_id": post_id,
                "message_num": msg_num,
                "channel": clean_username,
                "text": cleaned_text,
                "raw_text": raw_text,
                "configs": configs,
                "proxies": inline_proxies,
                "reactions": total_reactions,
                "views": views,
                "media_type": media_type,
                "media_url": media_url,
            }
        )

    return posts


_TIME_DATETIME_RE = re.compile(r'<time[^>]+datetime="([^"]+)"')


def _parse_block_timestamp(block: str) -> float:
    """استخراج زمان انتشار پست از تگ <time datetime="..."> به صورت Unix timestamp."""
    m = _TIME_DATETIME_RE.search(block)
    if not m:
        return 0.0
    try:
        dt = datetime.fromisoformat(m.group(1).replace("Z", "+00:00"))
        return dt.timestamp()
    except Exception:
        return 0.0


async def fetch_channel_proxies_with_time(
    channel_username: str, max_posts: int = 15
) -> list[tuple[str, float]]:
    """استخراج لینک‌های پروکسی معتبر از جدیدترین پست‌های یک کانال همراه با زمان انتشار."""
    html_content = await fetch_channel_html(channel_username)
    if not html_content:
        return []

    # آخرین پست‌های کانال در انتهای صفحه وب هستند
    blocks = html_content.split('<div class="tgme_widget_message_wrap')
    found: list[tuple[str, float]] = []
    posts_with_proxies = 0

    for b in reversed(blocks[1:]):
        urls = _PROXY_LINK_RE.findall(b)
        if not urls:
            continue
        ts = _parse_block_timestamp(b)
        added_any = False
        for u in urls:
            clean_u = html.unescape(u).replace("&amp;", "&").strip()
            if clean_u and is_valid_proxy_url(clean_u):
                found.append((clean_u, ts))
                added_any = True
        if added_any:
            posts_with_proxies += 1
        if posts_with_proxies >= max_posts:
            break

    return found


async def fetch_channel_proxies(channel_username: str) -> list[str]:
    """استخراج جدیدترین لینک‌های پروکسی از آخرین پست یک کانال پروکسی."""
    items = await fetch_channel_proxies_with_time(channel_username, max_posts=1)
    seen: list[str] = []
    for u, _ in items:
        if u not in seen:
            seen.append(u)
    return seen


async def get_fresh_proxies(
    count: int | None = None,
    shortage_mode: str | None = None,
) -> list[str]:
    """دریافت جدیدترین پروکسی‌های معتبر و استفاده‌نشده از تمام کانال‌های پروکسی."""
    if count is None:
        count = await get_proxy_count()
    if shortage_mode is None:
        shortage_mode = await get_proxy_shortage_mode()

    proxy_channels = await get_proxy_channels()
    if not proxy_channels:
        await log_activity("proxy_error", "هیچ کانال پروکسی در تنظیمات تعریف نشده است.")
        return []

    max_posts = max(10, min(30, count + 5))
    sem = asyncio.Semaphore(2)  # حداکثر ۲ صفحه HTML همزمان در رم

    async def _bounded_fetch(ch: str):
        async with sem:
            return await fetch_channel_proxies_with_time(ch, max_posts=max_posts)

    results = await asyncio.gather(
        *(_bounded_fetch(ch) for ch in proxy_channels),
        return_exceptions=True,
    )

    candidates: list[tuple[str, float]] = []
    for idx, res in enumerate(results):
        ch_name = proxy_channels[idx]
        if isinstance(res, list):
            candidates.extend(res)
        elif isinstance(res, Exception):
            logger.warning("خطا در واکشی پروکسی از %s: %s", ch_name, res)
            await log_activity("proxy_error", str(res), source=ch_name)

    if not candidates:
        await log_activity("proxy_error", "هیچ پروکسی معتبری از کانال‌های پروکسی دریافت نشد.")
        return []

    used_proxies = await get_used_proxy_urls()
    selected = select_newest_proxies(
        candidates, used_proxies, count=count, shortage_mode=shortage_mode
    )
    if not selected:
        await log_activity("proxy_error", "پس از فیلتر اعتبارسنجی/کمبود، پروکسی برای درج انتخاب نشد.")
    return selected


async def fetch_latest_post_from_channel(channel_username: str) -> dict[str, Any] | None:
    """دریافت آخرین پست معتبر از یک کانال منبع (بر اساس بالاترین شناسه پیام)."""
    html_content = await fetch_channel_html(channel_username)
    if not html_content:
        return None
    posts = parse_posts_from_html(html_content, channel_username)
    if not posts:
        return None
    # آخرین پست دارای محتوا (ترجیحاً دارای کانفیگ، در غیر این صورت جدیدترین پست)
    config_posts = [p for p in posts if p.get("configs")]
    if config_posts:
        return max(config_posts, key=lambda p: p.get("message_num", 0))
    return max(posts, key=lambda p: p.get("message_num", 0))


async def fetch_latest_configs_from_channel(
    channel_username: str, max_posts: int = 10
) -> list[dict[str, Any]]:
    """استخراج جدیدترین کانفیگ‌ها از یک کانال منبع کانفیگ (مستقل از کانال‌های پست)."""
    html_content = await fetch_channel_html(channel_username)
    if not html_content:
        return []
    posts = parse_posts_from_html(html_content, channel_username)
    if not posts:
        return []
    results: list[dict[str, Any]] = []
    for p in sorted(posts, key=lambda x: x.get("message_num", 0), reverse=True)[:max_posts]:
        cfgs = p.get("configs") or []
        if not cfgs:
            continue
        for c in cfgs:
            results.append(
                {
                    "config": c,
                    "source_channel": channel_username,
                    "source_post_id": p.get("post_id"),
                }
            )
    return results


async def find_best_auto_post(
    limit_per_channel: int = 5,
    exclude_post_ids: set[str] | list[str] | None = None,
    require_media: bool = False,
    max_text_len: int | None = None,
) -> dict[str, Any] | None:
    """جستجو در کانال‌های پست منبع و انتخاب بهترین پست با کمترین مصرف رم."""
    post_channels = await get_post_channels()
    best_post: dict[str, Any] | None = None
    best_score: tuple[int, int] = (-1, -1)
    exclude_set = set(exclude_post_ids or [])

    for ch in post_channels:
        html_content = await fetch_channel_html(ch)
        if not html_content:
            continue

        posts = parse_posts_from_html(html_content, ch)
        del html_content
        recent_posts = posts[-limit_per_channel:]
        del posts

        for p in recent_posts:
            if p["post_id"] in exclude_set:
                continue
            if await is_post_processed(p["post_id"]):
                continue
            if require_media and (p.get("media_type") not in ("photo", "video") or not p.get("media_url")):
                continue
            if max_text_len is not None and len(p.get("text") or "") > max_text_len:
                continue
            score = (int(p.get("reactions") or 0), int(p.get("views") or 0))
            if score > best_score:
                best_score = score
                best_post = p
                best_post.pop("raw_text", None)

    if not best_post:
        logger.info("هیچ پست جدید و پردازش‌نشده‌ای یافت نشد.")
        return None
    return best_post


async def download_media_to_temp(url: str, suffix: str = ".bin") -> str | None:
    """دانلود استریم مدیا روی فایل موقت دیسک بدون نگه‌داری بایت‌ها در رم."""
    if not url:
        return None
    proxy = get_http_proxy()
    tmp_path: str | None = None
    try:
        session = await _get_http_session()
        async with session.get(url, proxy=proxy, timeout=aiohttp.ClientTimeout(total=30)) as resp:
            if resp.status != 200:
                return None
            cl = resp.headers.get("Content-Length")
            if cl and cl.isdigit() and int(cl) > MAX_MEDIA_BYTES:
                logger.warning("حجم مدیا (%s بایت) بیش از حد مجاز 20MB است: %s", cl, url)
                return None

            fd, tmp_path = tempfile.mkstemp(prefix="tg_media_", suffix=suffix)
            total = 0
            with os.fdopen(fd, "wb") as f:
                async for chunk in resp.content.iter_chunked(65536):
                    total += len(chunk)
                    if total > MAX_MEDIA_BYTES:
                        logger.warning("دانلود مدیا به دلیل عبور از 20MB متوقف شد: %s", url)
                        raise ValueError("Media too large")
                    f.write(chunk)
            if total == 0:
                os.remove(tmp_path)
                return None
            return tmp_path
    except Exception as e:
        logger.error("خطا در دانلود مدیا %s: %s", url, e)
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass
        return None


async def download_media_bytes(url: str) -> bytes | None:
    """دانلود بایت‌های مدیا با سقف 20MB (در صورت نیاز به بایت‌ها)."""
    path = await download_media_to_temp(url)
    if not path:
        return None
    try:
        with open(path, "rb") as f:
            return f.read()
    finally:
        try:
            os.remove(path)
        except OSError:
            pass
