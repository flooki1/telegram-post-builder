"""ماژول یوزربات اختصاصی تلگرام با کتابخانه Telethon.

این ماژول با اکانت تلگرام شما متصل می‌شود، کانال‌های منبع را پایش می‌کند،
ری‌اکشن‌ها را به‌صورت نیتیو از تلگرام محاسبه کرده و برترین پست را همراه با
پروکسی‌های جدید از کانال‌های پروکسی تمیزکاری می‌کند و برای ربات شما ارسال می‌نماید.
"""

import asyncio
from collections import OrderedDict
import logging
import os
import random
import re
import sys
import tempfile
from typing import Any

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8")

from telethon import TelegramClient, errors, events
from telethon.tl.types import (
    DocumentAttributeVideo,
    MessageEntityTextUrl,
    MessageMediaDocument,
    MessageMediaPhoto,
)

from config import API_HASH, API_ID, BOT_USERNAME, USERBOT_SESSION
from database import (
    get_auto_interval,
    get_post_channels,
    get_proxy_channels,
    get_proxy_count,
    get_proxy_shortage_mode,
    get_setting,
    get_used_proxy_urls,
    init_db,
    is_auto_mode_enabled,
    is_post_processed,
    log_activity,
    mark_post_processed,
    mark_proxies_used,
    set_auto_mode,
)
from utils import (
    build_caption,
    clean_channel_ads,
    extract_post_elements,
    is_valid_proxy_url,
    parse_proxies_to_html,
    select_newest_proxies,
)

logger = logging.getLogger("userbot")

MAX_MEDIA_BYTES = 20 * 1024 * 1024  # حداکثر 20MB برای جلوگیری از پر شدن رم
_ENTITY_CACHE_MAX = 50

_PROXY_RE = re.compile(
    r"(?:https?://(?:t|telegram)\.me/(?:proxy|socks)\?[^\s\)\"\'<>]+|tg://(?:proxy|socks)\?[^\s\)\"\'<>]+)",
    re.IGNORECASE,
)

# نمونه یکتای یوزربات فعال در سیستم جهت اشتراک با هندلرهای ربات
_ACTIVE_CLIENT: TelegramClient | None = None

# کش محدود (LRU) برای انتیتی کانال‌ها جهت جلوگیری از رشد بی‌رویه رم
_ENTITY_CACHE: OrderedDict[str, Any] = OrderedDict()


def get_active_userbot_client() -> TelegramClient | None:
    """دریافت کلاینت فعال یوزربات در صورتی که آنلاین و متصل باشد."""
    global _ACTIVE_CLIENT
    if _ACTIVE_CLIENT and _ACTIVE_CLIENT.is_connected():
        return _ACTIVE_CLIENT
    return None


def get_telethon_client() -> TelegramClient:
    """ساخت یا دریافت نمونه اصلی Telethon Client با کش محدود و کم‌مصرف."""
    global _ACTIVE_CLIENT
    if _ACTIVE_CLIENT is not None:
        return _ACTIVE_CLIENT

    if not API_ID or not API_HASH:
        raise ValueError(
            "لطفاً مقادیر TELEGRAM_API_ID و TELEGRAM_API_HASH را در فایل .env پر کنید.\n"
            "می‌توانید آنها را از سایت my.telegram.org دریافت نمایید."
        )
    _ACTIVE_CLIENT = TelegramClient(
        USERBOT_SESSION,
        API_ID,
        API_HASH,
        entity_cache_limit=200,
        request_retries=2,
    )
    return _ACTIVE_CLIENT


async def safe_get_entity(client: TelegramClient, channel_name: str) -> Any | None:
    """واکشی ایمن انتیتی کانال با استفاده از کش محدود جهت کنترل رم."""
    clean = channel_name.strip().lstrip("@")
    if not clean:
        return None
    if clean in _ENTITY_CACHE:
        _ENTITY_CACHE.move_to_end(clean)
        return _ENTITY_CACHE[clean]

    try:
        entity = await client.get_entity(clean)
        _ENTITY_CACHE[clean] = entity
        while len(_ENTITY_CACHE) > _ENTITY_CACHE_MAX:
            _ENTITY_CACHE.popitem(last=False)
        return entity
    except errors.FloodWaitError as e:
        logger.warning("محدودیت FloodWait تلگرام برای %s ثانیه در واکشی کانال %s", e.seconds, clean)
        await asyncio.sleep(e.seconds + 2)
        return None
    except Exception as e:
        logger.warning("خطا در یافتن انتیتی کانال %s: %s", clean, e)
        return None


def calculate_reactions(msg: Any) -> int:
    """محاسبه دقیق مجموع ری‌اکشن‌های دریافتی یک پیام در Telethon."""
    total = 0
    if hasattr(msg, "reactions") and msg.reactions:
        results = getattr(msg.reactions, "results", None)
        if results:
            for r in results:
                total += getattr(r, "count", 0)
    return total


async def fetch_fresh_proxies_from_userbot(
    client: TelegramClient,
    count: int | None = None,
    shortage_mode: str | None = None,
) -> list[str]:
    """استخراج جدیدترین پروکسی‌های معتبر و غیرتکراری از تمام کانال‌های پروکسی (متن، لینک و دکمه شیشه‌ای)."""
    if count is None:
        count = await get_proxy_count()
    if shortage_mode is None:
        shortage_mode = await get_proxy_shortage_mode()

    proxy_channels = await get_proxy_channels()
    if not proxy_channels:
        return []

    used_proxies = await get_used_proxy_urls()
    candidates: list[tuple[str, float]] = []
    msg_limit = max(5, min(15, count))

    for ch in proxy_channels:
        try:
            entity = await safe_get_entity(client, ch)
            if not entity:
                continue

            await asyncio.sleep(random.uniform(0.8, 1.8))
            messages = await client.get_messages(entity, limit=msg_limit)
            if not messages:
                continue

            for msg in messages:
                ts = msg.date.timestamp() if getattr(msg, "date", None) else 0.0
                raw_urls: list[str] = []
                if msg.text:
                    raw_urls.extend(_PROXY_RE.findall(msg.text))
                for ent in getattr(msg, "entities", None) or []:
                    if isinstance(ent, MessageEntityTextUrl) and getattr(ent, "url", None):
                        raw_urls.extend(_PROXY_RE.findall(ent.url))
                # استخراج پروکسی از دکمه‌های شیشه‌ای (Inline Keyboard)
                reply_markup = getattr(msg, "reply_markup", None)
                for row in getattr(reply_markup, "rows", None) or []:
                    for btn in getattr(row, "buttons", None) or []:
                        btn_url = getattr(btn, "url", None)
                        if btn_url:
                            raw_urls.extend(_PROXY_RE.findall(btn_url))

                for u in raw_urls:
                    u_clean = u.replace("&amp;", "&").strip()
                    if u_clean and is_valid_proxy_url(u_clean):
                        candidates.append((u_clean, ts))

        except errors.FloodWaitError as e:
            logger.warning("محدودیت FloodWait تلگرام برای %s ثانیه", e.seconds)
            await log_activity("proxy_error", f"FloodWait {e.seconds}s", source=ch)
            await asyncio.sleep(e.seconds + 2)
        except Exception as e:
            logger.warning("خطا در بررسی کانال پروکسی %s: %s", ch, e)
            await log_activity("proxy_error", str(e), source=ch)

    if not candidates:
        return []

    return select_newest_proxies(
        candidates, used_proxies, count=count, shortage_mode=shortage_mode
    )


async def download_userbot_media_to_temp(
    client: TelegramClient, message_obj: Any
) -> tuple[str | None, str | None]:
    """دانلود استریم مدیا از تلگرام روی فایل موقت دیسک (بدون نگه‌داری در رم) و با سقف حجم 20MB."""
    if not message_obj or not getattr(message_obj, "media", None):
        return None, None

    media = message_obj.media
    media_type = "photo"
    suffix = ".jpg"

    if hasattr(message_obj, "video") and message_obj.video:
        media_type = "video"
        suffix = ".mp4"
    elif isinstance(media, MessageMediaDocument):
        doc = getattr(media, "document", None)
        if doc:
            doc_size = getattr(doc, "size", 0) or 0
            if doc_size > MAX_MEDIA_BYTES:
                logger.warning("مدیای یوزربات (%s بایت) بیش از سقف 20MB است و رد شد.", doc_size)
                return None, None
            mime = getattr(doc, "mime_type", "")
            if mime.startswith("video/") or any(
                isinstance(attr, DocumentAttributeVideo) for attr in getattr(doc, "attributes", [])
            ):
                media_type = "video"
                suffix = ".mp4"
            else:
                media_type = "document"
                suffix = ".bin"
    elif isinstance(media, MessageMediaPhoto):
        media_type = "photo"
        suffix = ".jpg"

    fd, tmp_path = tempfile.mkstemp(prefix="ub_media_", suffix=suffix)
    os.close(fd)
    try:
        saved_path = await client.download_media(media, file=tmp_path)
        if saved_path and os.path.exists(saved_path) and os.path.getsize(saved_path) > 0:
            if os.path.getsize(saved_path) > MAX_MEDIA_BYTES:
                os.remove(saved_path)
                return None, None
            return saved_path, media_type
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        return None, media_type
    except errors.FloodWaitError as e:
        logger.warning("محدودیت FloodWait تلگرام در دانلود مدیا: %s ثانیه", e.seconds)
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        await asyncio.sleep(e.seconds + 2)
        return None, None
    except Exception as e:
        logger.error("خطا در دانلود مدیا از تلگرام: %s", e)
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass
        return None, None


async def download_userbot_media_bytes(
    client: TelegramClient, message_obj: Any
) -> tuple[bytes | None, str | None]:
    """دانلود بایت‌های مدیا با سقف 20MB (در صورت نیاز مستقیم به bytes)."""
    path, media_type = await download_userbot_media_to_temp(client, message_obj)
    if not path:
        return None, media_type
    try:
        with open(path, "rb") as f:
            return f.read(), media_type
    finally:
        try:
            os.remove(path)
        except OSError:
            pass


def _detect_userbot_media_type(msg: Any) -> str | None:
    """تشخیص دقیق نوع مدیا (photo/video/document) از پیام Telethon."""
    if not msg or not getattr(msg, "media", None):
        return None
    if getattr(msg, "video", None):
        return "video"
    media = msg.media
    if isinstance(media, MessageMediaPhoto):
        return "photo"
    if isinstance(media, MessageMediaDocument):
        doc = getattr(media, "document", None)
        if doc:
            mime = getattr(doc, "mime_type", "") or ""
            if mime.startswith("video/") or any(
                isinstance(attr, DocumentAttributeVideo) for attr in getattr(doc, "attributes", [])
            ):
                return "video"
            return "document"
    return None


async def find_best_post_from_userbot(
    client: TelegramClient,
    limit_per_channel: int = 5,
    exclude_post_ids: set[str] | list[str] | None = None,
    require_media: bool = False,
    max_text_len: int | None = None,
) -> dict[str, Any] | None:
    """جستجو بین کانال‌های پست با نگه‌داری فقط برترین کاندیدا جهت بهینه‌سازی مصرف رم."""
    post_channels = await get_post_channels()
    best: dict[str, Any] | None = None
    best_score: tuple[int, int] = (-1, -1)
    exclude_set = set(exclude_post_ids or [])

    for ch in post_channels:
        try:
            entity = await safe_get_entity(client, ch)
            if not entity:
                continue

            await asyncio.sleep(random.uniform(1.8, 3.2))

            messages = await client.get_messages(entity, limit=limit_per_channel)
            ch_title = getattr(entity, "title", str(ch))
            ch_username = getattr(entity, "username", str(ch)) or str(ch)

            for m in messages:
                if not m or (not m.text and not m.media):
                    continue

                post_id = f"{ch_username}/{m.id}"
                if post_id in exclude_set:
                    continue
                if await is_post_processed(post_id):
                    continue

                m_type = _detect_userbot_media_type(m)
                if require_media and m_type not in ("photo", "video"):
                    continue

                rx_count = calculate_reactions(m)
                views = getattr(m, "views", 0) or 0
                score = (rx_count, views)
                if score <= best_score:
                    continue

                raw_text = m.text or ""
                clean_text, configs, inline_proxies = extract_post_elements(raw_text, [ch_username, ch_title])
                if max_text_len is not None and len(clean_text or "") > max_text_len:
                    continue

                best_score = score
                best = {
                    "post_id": post_id,
                    "message_num": m.id,
                    "channel": ch_username,
                    "channel_title": ch_title,
                    "message_obj": m,
                    "media_type": m_type,
                    "clean_text": clean_text,
                    "configs": configs,
                    "proxies": inline_proxies,
                    "reactions": rx_count,
                    "views": views,
                }

        except errors.FloodWaitError as e:
            logger.warning("محدودیت FloodWait تلگرام برای %s ثانیه", e.seconds)
            await asyncio.sleep(e.seconds + 2)
        except Exception as e:
            logger.warning("خطا در خواندن کانال %s: %s", ch, e)

    if not best:
        logger.info("هیچ پست جدید و پردازش‌نشده‌ای در کانال‌ها یافت نشد.")
        return None

    logger.info(
        "برترین پست پیدا شد: %s با %s ری‌اکشن و %s بازدید",
        best["post_id"],
        best["reactions"],
        best["views"],
    )
    return best


async def process_and_forward_to_bot(client: TelegramClient, target_bot: str | None = None) -> bool:
    """پیدا کردن بهترین پست، افزودن پروکسی‌های تازه و ارسال آن به پی‌وی ربات تلگرام."""
    bot_target = target_bot or BOT_USERNAME
    if not bot_target:
        logger.error(
            "یوزرنیم ربات تلگرام تنظیم نشده است! لطفاً BOT_USERNAME را در فایل .env قرار دهید."
        )
        return False

    best_post = await find_best_post_from_userbot(client, limit_per_channel=5)
    if not best_post:
        return False

    proxies = await fetch_fresh_proxies_from_userbot(client, count=3)
    if proxies:
        await mark_proxies_used(proxies)

    footer = await get_setting("footer", None)

    caption = build_caption(
        text=best_post["clean_text"],
        proxies=proxies,
        footer=footer,
        configs=[],  # کانفیگ‌ها را ادمین در ربات اضافه می‌کند
    )

    msg_obj = best_post["message_obj"]
    post_id = best_post["post_id"]

    try:
        bot_entity = await client.get_entity(bot_target)

        # ارسال رسانه همراه با کپشن به ربات تلگرام
        if msg_obj.media:
            await client.send_file(
                bot_entity,
                file=msg_obj.media,
                caption=caption,
                parse_mode="html",
            )
        else:
            await client.send_message(
                bot_entity,
                message=caption,
                parse_mode="html",
            )

        await mark_post_processed(post_id)
        logger.info("✅ پست %s با موفقیت به ربات %s ارسال شد.", post_id, bot_target)
        return True

    except Exception as e:
        logger.error("خطا در ارسال پست به ربات %s: %s", bot_target, e)
        return False


async def userbot_scheduler_loop(client: TelegramClient) -> None:
    """تسک زمان‌بندی خودکار که هر فاصله مشخص اجرا می‌شود."""
    logger.info("تسک زمان‌بندی خودکار یوزربات فعال شد.")
    while True:
        try:
            await asyncio.sleep(60)
            enabled = await is_auto_mode_enabled()
            if not enabled:
                continue

            interval_mins = await get_auto_interval()
            logger.info("در حال بررسی دوره‌ای کانال‌ها توسط یوزربات...")
            await process_and_forward_to_bot(client)
            await asyncio.sleep(interval_mins * 60)

        except asyncio.CancelledError:
            break
        except Exception as e:
            logger.error("خطا در حلقه زمان‌بندی یوزربات: %s", e)
            await asyncio.sleep(15)


def register_userbot_handlers(client: TelegramClient) -> None:
    """ثبت دستورات متنی کنترل یوزربات (در چت Saved Messages یا پی‌وی خودتان)."""

    @client.on(events.NewMessage(outgoing=True, pattern=r"^\.(ping|پینگ)"))
    async def cmd_ping(event: Any) -> None:
        await event.edit("🏓 <b>یوزربات آنلاین و فعال است!</b>", parse_mode="html")

    @client.on(events.NewMessage(outgoing=True, pattern=r"^\.(fetch|دریافت)"))
    async def cmd_fetch(event: Any) -> None:
        await event.edit("🔍 <b>در حال جستجوی بهترین پست از کانال‌ها و ارسال به ربات...</b>", parse_mode="html")
        success = await process_and_forward_to_bot(client)
        if success:
            await event.edit("✅ <b>بهترین پست با بیشترین ری‌اکشن با موفقیت به ربات ارسال شد!</b>", parse_mode="html")
        else:
            await event.edit("❕ <b>پست جدیدی در کانال‌های منبع یافت نشد.</b>", parse_mode="html")

    @client.on(events.NewMessage(outgoing=True, pattern=r"^\.(auto\s+on|اتومات\s+روشن)"))
    async def cmd_auto_on(event: Any) -> None:
        await set_auto_mode(True)
        await event.edit("🟢 <b>حالت ارسال خودکار یوزربات فعال شد.</b>", parse_mode="html")

    @client.on(events.NewMessage(outgoing=True, pattern=r"^\.(auto\s+off|اتومات\s+خاموش)"))
    async def cmd_auto_off(event: Any) -> None:
        await set_auto_mode(False)
        await event.edit("🔴 <b>حالت ارسال خودکار یوزربات غیرفعال شد.</b>", parse_mode="html")


async def fetch_latest_configs_from_userbot_channel(
    client: TelegramClient, ch: str, limit: int = 10
) -> list[dict[str, Any]]:
    """استخراج جدیدترین کانفیگ‌ها از یک کانال منبع کانفیگ با یوزربات."""
    try:
        entity = await safe_get_entity(client, ch)
        if not entity:
            return []
        await asyncio.sleep(random.uniform(0.6, 1.4))
        messages = await client.get_messages(entity, limit=limit)
        ch_title = getattr(entity, "title", str(ch))
        ch_username = getattr(entity, "username", str(ch)) or str(ch)
        results: list[dict[str, Any]] = []
        for m in messages:
            if not m or not m.text:
                continue
            _, configs, _ = extract_post_elements(m.text, [ch_username, ch_title])
            for c in configs:
                results.append(
                    {
                        "config": c,
                        "source_channel": ch_username,
                        "source_post_id": f"{ch_username}/{m.id}",
                    }
                )
        return results
    except Exception as e:
        logger.warning("خطا در واکشی کانفیگ از کانال %s با یوزربات: %s", ch, e)
        return []


async def fetch_latest_post_from_userbot_channel(
    client: TelegramClient, ch: str, prefer_media: bool = True
) -> dict[str, Any] | None:
    """دریافت آخرین پست معتبر از یک کانال منبع با یوزربات (با اولویت پست‌های مدیادار)."""
    try:
        entity = await safe_get_entity(client, ch)
        if not entity:
            return None
        await asyncio.sleep(random.uniform(0.8, 1.5))
        messages = await client.get_messages(entity, limit=5)
        ch_title = getattr(entity, "title", str(ch))
        ch_username = getattr(entity, "username", str(ch)) or str(ch)
        parsed: list[dict[str, Any]] = []
        for m in messages:
            if not m or (not m.text and not m.media):
                continue
            raw_text = m.text or ""
            clean_text, configs, inline_proxies = extract_post_elements(raw_text, [ch_username, ch_title])
            m_type = _detect_userbot_media_type(m)
            if not clean_text and not configs and not m_type:
                continue
            parsed.append(
                {
                    "post_id": f"{ch_username}/{m.id}",
                    "message_num": m.id,
                    "channel": ch_username,
                    "channel_title": ch_title,
                    "message_obj": m,
                    "media_type": m_type,
                    "media_url": None,
                    "raw_text": raw_text,
                    "clean_text": clean_text,
                    "configs": configs,
                    "proxies": inline_proxies,
                    "reactions": calculate_reactions(m),
                    "views": getattr(m, "views", 0) or 0,
                }
            )
        if not parsed:
            return None
        if prefer_media:
            media_posts = [p for p in parsed if p.get("media_type") in ("photo", "video")]
            if media_posts:
                return max(media_posts, key=lambda p: p.get("message_num", 0))
        return max(parsed, key=lambda p: p.get("message_num", 0))
    except Exception as e:
        logger.warning("خطا در واکشی آخرین پست کانال %s با یوزربات: %s", ch, e)
        return None


async def main(enable_scheduler: bool = True) -> None:
    await init_db()
    client = get_telethon_client()

    logger.info("در حال اتصال به حساب تلگرام (Telethon)...")
    await client.start()

    me = await client.get_me()
    logger.info("با موفقیت به عنوان %s (@%s) متصل شدید.", me.first_name, me.username)

    register_userbot_handlers(client)

    scheduler_task = None
    if enable_scheduler:
        scheduler_task = asyncio.create_task(userbot_scheduler_loop(client))

    logger.info("یوزربات آماده به کار است. با زدن Ctrl+C می‌توانید آن را متوقف کنید.")
    try:
        await client.run_until_disconnected()
    finally:
        if scheduler_task:
            scheduler_task.cancel()
        try:
            await client.disconnect()
        except Exception:
            pass


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    )
    asyncio.run(main())
