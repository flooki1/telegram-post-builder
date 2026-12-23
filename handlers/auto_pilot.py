"""ماژول مدیریت حالت خودکار، زمان‌بندی و بررسی پست‌ها برای ادمین."""

import asyncio
from datetime import datetime, timedelta, timezone
import gc
import io
import json
import logging
import os
import time
from typing import Any

from aiogram import Bot, F, Router
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import (
    CallbackQuery,
    FSInputFile,
    InlineKeyboardMarkup,
    Message,
)

from config import ADMIN_IDS, DEFAULT_CHANNEL_ID
from crawler import (
    download_media_to_temp,
    fetch_latest_configs_from_channel,
    fetch_latest_post_from_channel,
    find_best_auto_post,
    get_fresh_proxies,
    normalize_channel,
)
from userbot import (
    download_userbot_media_to_temp,
    fetch_fresh_proxies_from_userbot,
    fetch_latest_configs_from_userbot_channel,
    fetch_latest_post_from_userbot_channel,
    find_best_post_from_userbot,
    get_active_userbot_client,
    safe_get_entity,
)
from database import (
    add_blacklist_word,
    add_config_channel,
    add_old_post_name,
    add_post_channel,
    add_proxy_channel,
    cleanup_config_pool,
    get_active_configs_from_pool,
    get_all_feature_flags,
    get_auto_interval,
    get_blacklist_version,
    get_blacklist_words,
    get_config_channels,
    get_config_pool_stats,
    get_config_recheck_interval,
    get_configs_for_recheck,
    get_custom_post_name,
    get_feature_flag,
    get_next_ready_queue_post,
    get_old_post_names,
    get_post_channels,
    get_proxy_channels,
    get_proxy_count,
    get_proxy_shortage_mode,
    get_queue_posts,
    get_report_summary,
    get_scheduler_state,
    get_setting,
    get_source_state,
    is_auto_mode_enabled,
    is_content_hash_published,
    is_post_rejected_for_current_rules,
    log_activity,
    log_post,
    mark_config_pool_used,
    mark_post_processed,
    mark_proxies_used,
    remove_blacklist_word,
    remove_config_channel,
    remove_old_post_name,
    remove_post_channel,
    remove_proxy_channel,
    set_auto_interval,
    set_auto_mode,
    set_custom_post_name,
    set_feature_flag,
    set_proxy_count,
    set_proxy_shortage_mode,
    set_scheduler_state,
    set_setting,
    update_config_pool_status,
    update_queue_post_status,
    update_source_state,
    upsert_config_to_pool,
    upsert_queue_post,
)
from handlers.common import IsAdmin
from keyboards import (
    auto_menu_kb,
    auto_post_review_kb,
    back_to_auto_kb,
    blacklist_kb,
    channel_list_kb,
    feature_toggles_kb,
    interval_settings_kb,
    main_menu_kb,
    name_settings_kb,
    proxy_settings_kb,
    queue_kb,
    reports_kb,
)
from states import AutoPostStates, AutoSettingsStates
from utils import (
    CAPTION_LIMIT_WITH_MEDIA,
    apply_custom_post_name,
    build_caption,
    caption_too_long,
    check_blacklist,
    clean_channel_ads,
    compose_post_caption_no_truncate,
    compute_content_hash,
    config_identity_key,
    extract_post_elements,
    filter_and_test_configs,
    fit_caption_for_telegram,
    format_footer_to_html,
    format_text_to_html,
    parse_proxies_to_html,
    test_config_connectivity,
    validate_config_structure,
)

logger = logging.getLogger(__name__)

router = Router(name="auto_pilot")
router.message.filter(IsAdmin())
router.callback_query.filter(IsAdmin())

# ذخیره پیش‌نویس‌های فعال خودکار برای ادمین‌ها در حافظه (بدون نگه‌داری بایت‌های مدیا در رم)
# کلید: admin_id -> dict
ACTIVE_AUTO_DRAFTS: dict[int, dict[str, Any]] = {}
_DRAFT_TTL_SECONDS = 7200  # پاکسازی خودکار پیش‌نویس‌های رهاشده بعد از ۲ ساعت

# قفل یکتا برای جلوگیری از اجرای هم‌زمان چند زمان‌بند یا انتشار تکراری
_SCHEDULER_LOCK = asyncio.Lock()


def _cleanup_draft_media(draft: dict[str, Any] | None) -> None:
    """حذف فایل موقت مدیا از دیسک در صورت عدم استفاده دیگر ادمین‌ها."""
    if not draft:
        return
    path = draft.get("media_path")
    if not path or not isinstance(path, str):
        return
    # اگر ادمین دیگری هم به همین فایل موقت اشاره دارد حذف نکن
    for other in ACTIVE_AUTO_DRAFTS.values():
        if other is not draft and other.get("media_path") == path:
            return
    if os.path.exists(path):
        try:
            os.remove(path)
        except OSError:
            pass
    draft["media_path"] = None


def _evict_stale_drafts() -> None:
    """حذف پیش‌نویس‌های قدیمی جهت جلوگیری از رشد رم."""
    now = time.monotonic()
    stale_ids = [
        aid for aid, d in ACTIVE_AUTO_DRAFTS.items()
        if now - float(d.get("_created_monotonic", now)) > _DRAFT_TTL_SECONDS
    ]
    for aid in stale_ids:
        old = ACTIVE_AUTO_DRAFTS.pop(aid, None)
        _cleanup_draft_media(old)


def _fmt_iso_short(iso_str: str | None) -> str:
    if not iso_str:
        return "—"
    try:
        dt = datetime.fromisoformat(iso_str)
        return dt.astimezone().strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return str(iso_str)[:19]


async def _build_auto_menu_payload() -> tuple[str, InlineKeyboardMarkup]:
    is_enabled = await is_auto_mode_enabled()
    sched_state = await get_scheduler_state()
    interval = await get_auto_interval()
    proxy_count = await get_proxy_count()
    last_pub = await get_setting("last_publish_at", None)
    next_pub = await get_setting("next_publish_at", None)

    state_labels = {
        "running": "🟢 در حال اجرا",
        "paused": "⏸ متوقف موقت",
        "stopped": "🔴 متوقف",
    }
    status_str = state_labels.get(sched_state, "🔴 متوقف")

    text = (
        "⚙️ <b>پنل مدیریت سیستم خودکار (Auto Mode)</b>\n\n"
        f"• وضعیت زمان‌بند: <b>{status_str}</b>\n"
        f"• فاصله انتشار: <b>هر {interval} دقیقه</b>\n"
        f"• تعداد پروکسی هر پست: <b>{proxy_count}</b>\n"
        f"• آخرین انتشار: <code>{_fmt_iso_short(last_pub)}</code>\n"
        f"• انتشار بعدی: <code>{_fmt_iso_short(next_pub)}</code>\n\n"
        "از دکمه‌های زیر برای کنترل کامل ربات استفاده کنید:"
    )
    kb = auto_menu_kb(
        is_enabled,
        interval,
        scheduler_state=sched_state,
        proxy_count=proxy_count,
    )
    return text, kb


# ---------------------------------------------------------------------------
# ۱. منوی اصلی حالت خودکار
# ---------------------------------------------------------------------------


@router.message(F.text == "⚙️ حالت خودکار (Auto Mode)")
@router.message(Command("auto"))
async def open_auto_menu(message: Message, state: FSMContext) -> None:
    await state.clear()
    text, kb = await _build_auto_menu_payload()
    await message.answer(text, parse_mode="HTML", reply_markup=kb)


@router.callback_query(F.data == "back_to_auto_menu")
async def back_to_auto_menu_cb(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    text, kb = await _build_auto_menu_payload()
    if isinstance(callback.message, Message):
        await callback.message.edit_text(text, parse_mode="HTML", reply_markup=kb)
    await callback.answer()


@router.callback_query(F.data == "auto_cancel")
async def auto_cancel_cb(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    if isinstance(callback.message, Message):
        await callback.message.delete()
        await callback.message.answer("بازگشت به منوی اصلی.", reply_markup=main_menu_kb())
    await callback.answer()


@router.callback_query(F.data == "auto_noop")
async def auto_noop_cb(callback: CallbackQuery) -> None:
    await callback.answer()


# ---------------------------------------------------------------------------
# ۲. روشن / خاموش کردن حالت خودکار
# ---------------------------------------------------------------------------


@router.callback_query(F.data == "toggle_auto_mode")
async def toggle_auto_mode_cb(callback: CallbackQuery) -> None:
    current = await is_auto_mode_enabled()
    new_status = not current
    await set_auto_mode(new_status)
    await set_scheduler_state("running" if new_status else "stopped")
    if new_status:
        interval = await get_auto_interval()
        next_dt = datetime.now(timezone.utc) + timedelta(minutes=interval)
        await set_setting("next_publish_at", next_dt.isoformat())

    alert_msg = "✅ انتشار خودکار روشن شد!" if new_status else "⏹ انتشار خودکار خاموش شد."
    await callback.answer(alert_msg, show_alert=True)

    text, kb = await _build_auto_menu_payload()
    if isinstance(callback.message, Message):
        await callback.message.edit_text(text, parse_mode="HTML", reply_markup=kb)


@router.callback_query(F.data == "sched_start")
async def sched_start_cb(callback: CallbackQuery) -> None:
    await set_scheduler_state("running")
    interval = await get_auto_interval()
    next_dt = datetime.now(timezone.utc) + timedelta(minutes=interval)
    await set_setting("next_publish_at", next_dt.isoformat())
    await callback.answer("▶️ انتشار خودکار شروع / ادامه یافت.", show_alert=True)
    text, kb = await _build_auto_menu_payload()
    if isinstance(callback.message, Message):
        await callback.message.edit_text(text, parse_mode="HTML", reply_markup=kb)


@router.callback_query(F.data == "sched_pause")
async def sched_pause_cb(callback: CallbackQuery) -> None:
    await set_scheduler_state("paused")
    await callback.answer("⏸ انتشار خودکار به صورت موقت متوقف شد.", show_alert=True)
    text, kb = await _build_auto_menu_payload()
    if isinstance(callback.message, Message):
        await callback.message.edit_text(text, parse_mode="HTML", reply_markup=kb)


@router.callback_query(F.data == "sched_stop")
async def sched_stop_cb(callback: CallbackQuery) -> None:
    await set_scheduler_state("stopped")
    await set_setting("next_publish_at", "")
    await callback.answer("⏹ انتشار خودکار متوقف شد.", show_alert=True)
    text, kb = await _build_auto_menu_payload()
    if isinstance(callback.message, Message):
        await callback.message.edit_text(text, parse_mode="HTML", reply_markup=kb)


# ---------------------------------------------------------------------------
# ۳. تغییر فاصله زمانی
# ---------------------------------------------------------------------------


@router.callback_query(F.data == "auto_change_interval")
async def auto_change_interval_cb(callback: CallbackQuery) -> None:
    text = (
        "⏱ <b>تنظیم فاصله زمانی اجرای خودکار</b>\n\n"
        "لطفاً فاصله زمانی دلخواه برای انتشار خودکار را انتخاب کنید:"
    )
    if isinstance(callback.message, Message):
        await callback.message.edit_text(
            text,
            parse_mode="HTML",
            reply_markup=interval_settings_kb(),
        )
    await callback.answer()


@router.callback_query(F.data == "set_interval_custom")
async def set_interval_custom_cb(callback: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(AutoSettingsStates.waiting_interval)
    if isinstance(callback.message, Message):
        await callback.message.edit_text(
            "✏️ <b>زمان دلخواه (برحسب دقیقه)</b>\n\n"
            "لطفاً عدد دقیقه را ارسال کنید (مثلاً <code>15</code> یا <code>90</code>):",
            parse_mode="HTML",
            reply_markup=back_to_auto_kb(),
        )
    await callback.answer()


@router.message(AutoSettingsStates.waiting_interval, F.text)
async def handle_custom_interval(message: Message, state: FSMContext) -> None:
    raw = (message.text or "").strip()
    if not raw.isdigit() or int(raw) < 1 or int(raw) > 10080:
        await message.answer("❌ لطفاً یک عدد معتبر بین ۱ تا ۱۰۰۸۰ دقیقه ارسال کنید.")
        return
    mins = int(raw)
    await set_auto_interval(mins)
    if await get_scheduler_state() == "running":
        next_dt = datetime.now(timezone.utc) + timedelta(minutes=mins)
        await set_setting("next_publish_at", next_dt.isoformat())
    await state.clear()
    text, kb = await _build_auto_menu_payload()
    await message.answer(f"✅ فاصله زمانی روی <b>{mins} دقیقه</b> تنظیم شد.", parse_mode="HTML")
    await message.answer(text, parse_mode="HTML", reply_markup=kb)


@router.callback_query(F.data.startswith("set_interval_"))
async def set_interval_cb(callback: CallbackQuery) -> None:
    mins_str = callback.data.replace("set_interval_", "")
    try:
        mins = int(mins_str)
        await set_auto_interval(mins)
        if await get_scheduler_state() == "running":
            next_dt = datetime.now(timezone.utc) + timedelta(minutes=mins)
            await set_setting("next_publish_at", next_dt.isoformat())
        await callback.answer(f"✅ فاصله زمانی روی {mins} دقیقه تنظیم شد.", show_alert=True)
    except Exception:
        await callback.answer("خطا در تنظیم بازه زمانی.", show_alert=True)

    text, kb = await _build_auto_menu_payload()
    if isinstance(callback.message, Message):
        await callback.message.edit_text(text, parse_mode="HTML", reply_markup=kb)


# ---------------------------------------------------------------------------
# ۳.۵. دکمه‌های ON/OFF قابلیت‌ها، تنظیمات پروکسی، نام پست، بلک‌لیست، صف و گزارش
# ---------------------------------------------------------------------------


@router.callback_query(F.data == "auto_feature_toggles")
async def auto_feature_toggles_cb(callback: CallbackQuery) -> None:
    flags = await get_all_feature_flags()
    if isinstance(callback.message, Message):
        await callback.message.edit_text(
            "🎛 <b>مدیریت دکمه‌های ON/OFF قابلیت‌ها</b>\n\n"
            "تمام وضعیت‌ها در دیتابیس ذخیره می‌شوند و پس از راه‌اندازی مجدد حفظ خواهند شد:",
            parse_mode="HTML",
            reply_markup=feature_toggles_kb(flags),
        )
    await callback.answer()


@router.callback_query(F.data.startswith("ftoggle_"))
async def toggle_feature_flag_cb(callback: CallbackQuery) -> None:
    key = callback.data.replace("ftoggle_", "").strip()
    current = await get_feature_flag(key, True)
    await set_feature_flag(key, not current)
    flags = await get_all_feature_flags()
    if isinstance(callback.message, Message):
        await callback.message.edit_reply_markup(reply_markup=feature_toggles_kb(flags))
    await callback.answer(f"وضعیت {'روشن' if not current else 'خاموش'} شد.")


@router.callback_query(F.data == "auto_proxy_settings")
async def auto_proxy_settings_cb(callback: CallbackQuery) -> None:
    cnt = await get_proxy_count()
    mode = await get_proxy_shortage_mode()
    if isinstance(callback.message, Message):
        await callback.message.edit_text(
            "🌐 <b>تنظیمات پروکسی پست‌ها</b>\n\n"
            f"• تعداد پروکسی در هر پست: <b>{cnt}</b>\n"
            "• پروکسی‌های تکراری و نامعتبر به‌صورت خودکار حذف می‌شوند.\n"
            "• پروکسی‌ها در انتهای پست قرار می‌گیرند.",
            parse_mode="HTML",
            reply_markup=proxy_settings_kb(cnt, mode),
        )
    await callback.answer()


@router.callback_query(F.data == "set_prx_cnt_custom")
async def set_prx_cnt_custom_cb(callback: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(AutoSettingsStates.waiting_proxy_count)
    if isinstance(callback.message, Message):
        await callback.message.edit_text(
            "✏️ <b>تعداد دلخواه پروکسی</b>\n\nلطفاً عددی بین ۱ تا ۵۰ ارسال کنید:",
            parse_mode="HTML",
            reply_markup=back_to_auto_kb(),
        )
    await callback.answer()


@router.message(AutoSettingsStates.waiting_proxy_count, F.text)
async def handle_custom_proxy_count(message: Message, state: FSMContext) -> None:
    raw = (message.text or "").strip()
    if not raw.isdigit() or not (1 <= int(raw) <= 50):
        await message.answer("❌ لطفاً عددی بین ۱ تا ۵۰ وارد کنید.")
        return
    cnt = int(raw)
    await set_proxy_count(cnt)
    await state.clear()
    mode = await get_proxy_shortage_mode()
    await message.answer(
        f"✅ تعداد پروکسی هر پست روی <b>{cnt}</b> تنظیم شد.",
        parse_mode="HTML",
        reply_markup=proxy_settings_kb(cnt, mode),
    )


@router.callback_query(F.data.startswith("set_prx_cnt_"))
async def set_proxy_count_cb(callback: CallbackQuery) -> None:
    val = callback.data.replace("set_prx_cnt_", "")
    if val.isdigit():
        await set_proxy_count(int(val))
        await callback.answer(f"✅ تعداد پروکسی روی {val} تنظیم شد.")
    cnt = await get_proxy_count()
    mode = await get_proxy_shortage_mode()
    if isinstance(callback.message, Message):
        await callback.message.edit_reply_markup(reply_markup=proxy_settings_kb(cnt, mode))


@router.callback_query(F.data == "cycle_prx_shortage")
async def cycle_proxy_shortage_cb(callback: CallbackQuery) -> None:
    order = ["available", "reuse", "skip"]
    cur = await get_proxy_shortage_mode()
    nxt = order[(order.index(cur) + 1) % len(order)] if cur in order else "available"
    await set_proxy_shortage_mode(nxt)
    cnt = await get_proxy_count()
    if isinstance(callback.message, Message):
        await callback.message.edit_reply_markup(reply_markup=proxy_settings_kb(cnt, nxt))
    await callback.answer(f"حالت کمبود پروکسی تغییر یافت: {nxt}")


@router.callback_query(F.data == "auto_name_settings")
async def auto_name_settings_cb(callback: CallbackQuery) -> None:
    custom_name = await get_custom_post_name()
    old_names = await get_old_post_names()
    if isinstance(callback.message, Message):
        await callback.message.edit_text(
            "🏷 <b>مدیریت نام پست و کانفیگ</b>\n\n"
            f"• نام دلخواه فعلی: <b>{custom_name or 'تنظیم نشده'}</b>\n"
            f"• نام‌های قبلی ثبت‌شده برای جایگزینی: <b>{len(old_names)}</b>\n\n"
            "نام دلخواه روی تگ کانفیگ‌ها (بدون تغییر سرور/پورت/کلید) و جایگزینی نام‌های قبلی در متن قبل از انتشار اعمال می‌شود.",
            parse_mode="HTML",
            reply_markup=name_settings_kb(old_names),
        )
    await callback.answer()


@router.callback_query(F.data == "set_custom_post_name")
async def prompt_custom_post_name_cb(callback: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(AutoSettingsStates.waiting_custom_name)
    if isinstance(callback.message, Message):
        await callback.message.edit_text(
            "✏️ لطفاً <b>نام دلخواه جدید</b> برای درج در پست‌ها و کانفیگ‌ها را ارسال کنید:",
            parse_mode="HTML",
            reply_markup=back_to_auto_kb(),
        )
    await callback.answer()


@router.message(AutoSettingsStates.waiting_custom_name, F.text)
async def handle_save_custom_name(message: Message, state: FSMContext) -> None:
    name = (message.text or "").strip()
    await set_custom_post_name(name)
    await state.clear()
    old_names = await get_old_post_names()
    await message.answer(
        f"✅ نام دلخواه «<b>{name}</b>» ذخیره شد.",
        parse_mode="HTML",
        reply_markup=name_settings_kb(old_names),
    )


@router.callback_query(F.data == "clear_custom_post_name")
async def clear_custom_post_name_cb(callback: CallbackQuery) -> None:
    await set_custom_post_name("")
    await callback.answer("🗑 نام دلخواه حذف شد.", show_alert=True)
    old_names = await get_old_post_names()
    if isinstance(callback.message, Message):
        await callback.message.edit_text(
            "🏷 <b>مدیریت نام پست و کانفیگ</b>\n\n• نام دلخواه فعلی: <b>تنظیم نشده</b>",
            parse_mode="HTML",
            reply_markup=name_settings_kb(old_names),
        )


@router.callback_query(F.data == "add_old_post_name")
async def prompt_add_old_name_cb(callback: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(AutoSettingsStates.waiting_old_name)
    if isinstance(callback.message, Message):
        await callback.message.edit_text(
            "➕ لطفاً نام یا عبارت قبلی که باید با نام دلخواه جایگزین شود را ارسال کنید:",
            parse_mode="HTML",
            reply_markup=back_to_auto_kb(),
        )
    await callback.answer()


@router.message(AutoSettingsStates.waiting_old_name, F.text)
async def handle_add_old_name(message: Message, state: FSMContext) -> None:
    await add_old_post_name(message.text or "")
    await state.clear()
    old_names = await get_old_post_names()
    await message.answer("✅ نام قبلی اضافه شد.", reply_markup=name_settings_kb(old_names))


@router.callback_query(F.data.startswith("del_old_name_"))
async def del_old_name_cb(callback: CallbackQuery) -> None:
    target = callback.data.replace("del_old_name_", "")
    await remove_old_post_name(target)
    old_names = await get_old_post_names()
    if isinstance(callback.message, Message):
        await callback.message.edit_reply_markup(reply_markup=name_settings_kb(old_names))
    await callback.answer("حذف شد.")


@router.callback_query(F.data == "auto_blacklist_menu")
async def auto_blacklist_menu_cb(callback: CallbackQuery) -> None:
    words = await get_blacklist_words()
    if isinstance(callback.message, Message):
        await callback.message.edit_text(
            "🚫 <b>مدیریت کلمات ممنوعه (Blacklist)</b>\n\n"
            f"تعداد کلمات ثبت‌شده: <b>{len(words)}</b>\n"
            "پست‌های دارای این کلمات رد می‌شوند، وارد صف آماده نمی‌شوند و در گزارش ثبت می‌گردند.",
            parse_mode="HTML",
            reply_markup=blacklist_kb(words),
        )
    await callback.answer()


@router.callback_query(F.data == "add_blacklist_word")
async def prompt_add_blacklist_cb(callback: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(AutoSettingsStates.waiting_blacklist_word)
    if isinstance(callback.message, Message):
        await callback.message.edit_text(
            "➕ لطفاً کلمه یا عبارت ممنوعه را ارسال کنید (برای چند مورد، هر کدام در یک خط):",
            parse_mode="HTML",
            reply_markup=back_to_auto_kb(),
        )
    await callback.answer()


@router.message(AutoSettingsStates.waiting_blacklist_word, F.text)
async def handle_add_blacklist_word(message: Message, state: FSMContext) -> None:
    lines = [l.strip() for l in (message.text or "").splitlines() if l.strip()]
    added_count = 0
    for w in lines:
        if await add_blacklist_word(w):
            added_count += 1
    await state.clear()
    words = await get_blacklist_words()
    await message.answer(
        f"✅ {added_count} مورد به لیست سیاه اضافه شد.",
        reply_markup=blacklist_kb(words),
    )


@router.callback_query(F.data.startswith("del_bl_"))
async def del_blacklist_word_cb(callback: CallbackQuery) -> None:
    word = callback.data.replace("del_bl_", "")
    await remove_blacklist_word(word)
    words = await get_blacklist_words()
    if isinstance(callback.message, Message):
        await callback.message.edit_reply_markup(reply_markup=blacklist_kb(words))
    await callback.answer("کلمه از لیست سیاه حذف شد.")


@router.callback_query(F.data == "auto_queue_view")
async def auto_queue_view_cb(callback: CallbackQuery) -> None:
    items = await get_queue_posts(limit=10)
    status_fa = {
        "pending": "⏳ در انتظار",
        "ready": "🟢 آماده انتشار",
        "published": "✅ منتشرشده",
        "rejected": "🚫 ردشده",
        "error": "❌ دارای خطا",
    }
    lines = ["📥 <b>وضعیت صف انتشار (۱۰ مورد اخیر)</b>\n"]
    if not items:
        lines.append("صف در حال حاضر خالی است.")
    else:
        for it in items:
            st = status_fa.get(it["status"], it["status"])
            reason = f" ({it['reject_reason']})" if it.get("reject_reason") else ""
            err = f" ({it['error_message']})" if it.get("error_message") else ""
            lines.append(f"• <code>{it['post_id']}</code> — {st}{reason}{err}")

    if isinstance(callback.message, Message):
        await callback.message.edit_text("\n".join(lines), parse_mode="HTML", reply_markup=queue_kb())
    await callback.answer()


@router.callback_query(F.data == "auto_sync_now")
async def auto_sync_now_cb(callback: CallbackQuery) -> None:
    await callback.answer("🔄 در حال همگام‌سازی مخزن کانفیگ و جدیدترین پست‌ها...", show_alert=False)
    cfg_stats = await sync_config_pool()
    stats = await sync_latest_posts_to_queue()
    if isinstance(callback.message, Message):
        await callback.message.answer(
            f"🔄 همگام‌سازی انجام شد:\n"
            f"• کانفیگ‌های ذخیره‌شده در مخزن: <b>{cfg_stats['added']}</b>\n"
            f"• پست‌های جدید و آماده (مدیادار): <b>{stats['ready']}</b>\n"
            f"• ردشده: <b>{stats['rejected']}</b>\n"
            f"• بدون تغییر: <b>{stats['unchanged']}</b>",
            parse_mode="HTML",
        )


@router.callback_query(F.data == "auto_publish_queue_now")
async def auto_publish_queue_now_cb(callback: CallbackQuery, bot: Bot) -> None:
    await callback.answer("🚀 در حال انتشار پست آماده از صف...", show_alert=False)
    ok, msg = await publish_next_from_queue(bot)
    if isinstance(callback.message, Message):
        await callback.message.answer(msg, parse_mode="HTML")


@router.callback_query(F.data == "auto_sync_publish_now")
async def auto_sync_publish_now_cb(callback: CallbackQuery, bot: Bot) -> None:
    await callback.answer("🔄 همگام‌سازی مخزن کانفیگ، پست‌ها و انتشار در حال انجام است...", show_alert=False)
    cfg_stats = await sync_config_pool()
    stats = await sync_latest_posts_to_queue()
    ok, msg = await publish_next_from_queue(bot)
    if isinstance(callback.message, Message):
        await callback.message.answer(
            f"🔄 مخزن کانفیگ: {cfg_stats['added']} جدید | پست‌ها: {stats['ready']} آماده / {stats['rejected']} ردشده\n{msg}",
            parse_mode="HTML",
        )


@router.callback_query(F.data == "auto_reports_view")
async def auto_reports_view_cb(callback: CallbackQuery) -> None:
    rep = await get_report_summary()
    last_f = rep["last_fetched"]
    last_f_str = f"<code>{last_f['post_id']}</code>" if last_f else "—"
    lines = [
        "📊 <b>گزارش عملکرد و خطاها</b>\n",
        f"• تعداد پروکسی‌های اضافه‌شده: <b>{rep['proxies_added']}</b>",
        f"• آخرین پست دریافت‌شده: {last_f_str}",
        f"• تعداد پست‌های منتشرشده: <b>{rep['published_count']}</b>",
        f"• تعداد پست‌های ردشده: <b>{rep['rejected_count']}</b>",
        f"• پست‌های آماده/در انتظار صف: <b>{rep['queued_count']}</b>",
        f"• پست‌های دارای خطا: <b>{rep['error_count']}</b>",
    ]
    if rep["recent_rejects"]:
        lines.append("\n🚫 <b>آخرین موارد ردشده:</b>")
        for r in rep["recent_rejects"]:
            lines.append(f"• <code>{r['post_id']}</code>: {r.get('reject_reason') or 'نامشخص'}")
    if rep["recent_errors"]:
        lines.append("\n⚠️ <b>آخرین خطاها (پروکسی / زمان‌بندی / تلگرام):</b>")
        for e in rep["recent_errors"]:
            src = f"[{e['source']}] " if e.get("source") else ""
            lines.append(f"• <code>{e['event_type']}</code> {src}{str(e.get('message', ''))[:90]}")

    if isinstance(callback.message, Message):
        await callback.message.edit_text("\n".join(lines), parse_mode="HTML", reply_markup=reports_kb())
    await callback.answer()


# ---------------------------------------------------------------------------
# ۴. مدیریت لیست کانال‌های پست منبع
# ---------------------------------------------------------------------------


@router.callback_query(F.data == "auto_list_post_channels")
async def list_post_channels_cb(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    channels = await get_post_channels()
    text = (
        "📋 <b>لیست کانال‌های منبع پست</b>\n\n"
        "ربات ۵ پست آخر این کانال‌ها را بررسی می‌کند و پستی که بیشترین ری‌اکشن را داشته باشد استخراج می‌کند.\n\n"
        f"تعداد کانال‌ها: <b>{len(channels)}</b>\n"
        "برای حذف، روی دکمه ❌ هر کانال بزنید یا با دکمه زیر کانال جدید اضافه کنید:"
    )
    if isinstance(callback.message, Message):
        await callback.message.edit_text(
            text,
            parse_mode="HTML",
            reply_markup=channel_list_kb(channels, "post"),
        )
    await callback.answer()


@router.callback_query(F.data.startswith("del_ch_post_"))
async def delete_post_channel_cb(callback: CallbackQuery) -> None:
    ch = callback.data.replace("del_ch_post_", "").strip()
    await remove_post_channel(ch)
    await callback.answer(f"کانال @{ch} حذف شد.", show_alert=False)

    channels = await get_post_channels()
    text = (
        "📋 <b>لیست کانال‌های منبع پست</b>\n\n"
        f"تعداد کانال‌ها: <b>{len(channels)}</b>\n"
        "برای حذف، روی دکمه ❌ هر کانال بزنید یا با دکمه زیر کانال جدید اضافه کنید:"
    )
    if isinstance(callback.message, Message):
        await callback.message.edit_text(
            text,
            parse_mode="HTML",
            reply_markup=channel_list_kb(channels, "post"),
        )


@router.callback_query(F.data == "add_ch_post")
async def prompt_add_post_channel_cb(callback: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(AutoSettingsStates.waiting_add_post_channel)
    text = (
        "➕ <b>افزودن کانال جدید به لیست پست‌ها</b>\n\n"
        "لطفاً لینک یا یوزرنیم کانال تلگرام را ارسال کنید.\n"
        "مثال‌ها:\n"
        "• <code>@channel_username</code>\n"
        "• <code>https://t.me/channel_username</code>\n"
        "• <code>channel_username</code>"
    )
    if isinstance(callback.message, Message):
        await callback.message.edit_text(
            text,
            parse_mode="HTML",
            reply_markup=back_to_auto_kb(),
        )
    await callback.answer()


@router.message(AutoSettingsStates.waiting_add_post_channel, F.text)
async def handle_save_post_channel(message: Message, state: FSMContext) -> None:
    clean = normalize_channel(message.text)
    if not clean:
        await message.answer("❌ آیدی کانال نامعتبر است. لطفاً مجدداً ارسال کنید.")
        return

    added = await add_post_channel(clean)
    await state.clear()
    channels = await get_post_channels()
    if added:
        await message.answer(
            f"✅ کانال <b>@{clean}</b> با موفقیت به لیست کانال‌های پست اضافه شد.",
            parse_mode="HTML",
            reply_markup=channel_list_kb(channels, "post"),
        )
    else:
        await message.answer(
            f"❕ کانال <b>@{clean}</b> از قبل در لیست وجود داشت.",
            parse_mode="HTML",
            reply_markup=channel_list_kb(channels, "post"),
        )


# ---------------------------------------------------------------------------
# ۵. مدیریت لیست کانال‌های پروکسی منبع
# ---------------------------------------------------------------------------


@router.callback_query(F.data == "auto_list_proxy_channels")
async def list_proxy_channels_cb(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    channels = await get_proxy_channels()
    text = (
        "🔐 <b>لیست کانال‌های منبع پروکسی</b>\n\n"
        "ربات از جدیدترین پست‌های این کانال‌ها لینک‌های پروکسی تلگرام را برمی‌دارد.\n\n"
        f"تعداد کانال‌ها: <b>{len(channels)}</b>\n"
        "برای حذف، روی دکمه ❌ هر کانال بزنید یا با دکمه زیر کانال جدید اضافه کنید:"
    )
    if isinstance(callback.message, Message):
        await callback.message.edit_text(
            text,
            parse_mode="HTML",
            reply_markup=channel_list_kb(channels, "proxy"),
        )
    await callback.answer()


@router.callback_query(F.data.startswith("del_ch_proxy_"))
async def delete_proxy_channel_cb(callback: CallbackQuery) -> None:
    ch = callback.data.replace("del_ch_proxy_", "").strip()
    await remove_proxy_channel(ch)
    await callback.answer(f"کانال پروکسی @{ch} حذف شد.", show_alert=False)

    channels = await get_proxy_channels()
    text = (
        "🔐 <b>لیست کانال‌های منبع پروکسی</b>\n\n"
        f"تعداد کانال‌ها: <b>{len(channels)}</b>\n"
        "برای حذف، روی دکمه ❌ هر کانال بزنید یا با دکمه زیر کانال جدید اضافه کنید:"
    )
    if isinstance(callback.message, Message):
        await callback.message.edit_text(
            text,
            parse_mode="HTML",
            reply_markup=channel_list_kb(channels, "proxy"),
        )


@router.callback_query(F.data == "add_ch_proxy")
async def prompt_add_proxy_channel_cb(callback: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(AutoSettingsStates.waiting_add_proxy_channel)
    text = (
        "➕ <b>افزودن کانال جدید به لیست پروکسی‌ها</b>\n\n"
        "لطفاً لینک یا یوزرنیم کانال پروکسی را ارسال کنید:\n"
        "• <code>@example_proxy_channel</code>\n"
        "• <code>https://t.me/example_proxy_channel</code>"
    )
    if isinstance(callback.message, Message):
        await callback.message.edit_text(
            text,
            parse_mode="HTML",
            reply_markup=back_to_auto_kb(),
        )
    await callback.answer()


@router.message(AutoSettingsStates.waiting_add_proxy_channel, F.text)
async def handle_save_proxy_channel(message: Message, state: FSMContext) -> None:
    clean = normalize_channel(message.text)
    if not clean:
        await message.answer("❌ آیدی کانال نامعتبر است. لطفاً مجدداً ارسال کنید.")
        return

    added = await add_proxy_channel(clean)
    await state.clear()
    channels = await get_proxy_channels()
    if added:
        await message.answer(
            f"✅ کانال پروکسی <b>@{clean}</b> با موفقیت اضافه شد.",
            parse_mode="HTML",
            reply_markup=channel_list_kb(channels, "proxy"),
        )
    else:
        await message.answer(
            f"❕ کانال پروکسی <b>@{clean}</b> از قبل در لیست وجود داشت.",
            parse_mode="HTML",
            reply_markup=channel_list_kb(channels, "proxy"),
        )


# ---------------------------------------------------------------------------
# ۵.۵. مدیریت لیست کانال‌های منبع کانفیگ (جدا از پست‌ها و پروکسی‌ها)
# ---------------------------------------------------------------------------


@router.callback_query(F.data == "auto_list_config_channels")
async def list_config_channels_cb(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    channels = await get_config_channels()
    pool_stats = await get_config_pool_stats()
    text = (
        "🔑 <b>لیست کانال‌های منبع کانفیگ (جدا از پست‌ها)</b>\n\n"
        "کانفیگ‌های جدید از این کانال‌ها در <b>مخزن کانفیگ</b> ذخیره می‌شوند، "
        "به‌صورت دوره‌ای دوباره بررسی (تست) می‌شوند و <b>فقط همراه با پست مدیادار + کپشن کامل + پروکسی</b> ارسال می‌گردند "
        "(هرگز پست جداگانه فقط کانفیگ ارسال نمی‌شود).\n\n"
        f"• تعداد کانال‌های کانفیگ: <b>{len(channels)}</b>\n"
        f"• وضعیت مخزن کانفیگ: <b>{pool_stats['alive']}</b> سالم / <b>{pool_stats['dead']}</b> نامعتبر از <b>{pool_stats['total']}</b> کل\n\n"
        "برای حذف روی ❌ هر کانال بزنید یا کانال جدید اضافه کنید:"
    )
    if isinstance(callback.message, Message):
        await callback.message.edit_text(
            text,
            parse_mode="HTML",
            reply_markup=channel_list_kb(channels, "config"),
        )
    await callback.answer()


@router.callback_query(F.data.startswith("del_ch_config_"))
async def delete_config_channel_cb(callback: CallbackQuery) -> None:
    ch = callback.data.replace("del_ch_config_", "").strip()
    await remove_config_channel(ch)
    await callback.answer(f"کانال کانفیگ @{ch} حذف شد.", show_alert=False)

    channels = await get_config_channels()
    pool_stats = await get_config_pool_stats()
    text = (
        "🔑 <b>لیست کانال‌های منبع کانفیگ (جدا از پست‌ها)</b>\n\n"
        f"• تعداد کانال‌های کانفیگ: <b>{len(channels)}</b>\n"
        f"• مخزن کانفیگ: <b>{pool_stats['alive']}</b> سالم / <b>{pool_stats['total']}</b> کل"
    )
    if isinstance(callback.message, Message):
        await callback.message.edit_text(
            text,
            parse_mode="HTML",
            reply_markup=channel_list_kb(channels, "config"),
        )


@router.callback_query(F.data == "add_ch_config")
async def prompt_add_config_channel_cb(callback: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(AutoSettingsStates.waiting_add_config_channel)
    text = (
        "➕ <b>افزودن کانال جدید به لیست منابع کانفیگ</b>\n\n"
        "لطفاً لینک یا یوزرنیم کانال کانفیگ را ارسال کنید:\n"
        "• <code>@config_channel</code>\n"
        "• <code>https://t.me/config_channel</code>"
    )
    if isinstance(callback.message, Message):
        await callback.message.edit_text(
            text,
            parse_mode="HTML",
            reply_markup=back_to_auto_kb(),
        )
    await callback.answer()


@router.message(AutoSettingsStates.waiting_add_config_channel, F.text)
async def handle_save_config_channel(message: Message, state: FSMContext) -> None:
    clean = normalize_channel(message.text)
    if not clean:
        await message.answer("❌ آیدی کانال نامعتبر است. لطفاً مجدداً ارسال کنید.")
        return

    added = await add_config_channel(clean)
    await state.clear()
    channels = await get_config_channels()
    if added:
        await message.answer(
            f"✅ کانال کانفیگ <b>@{clean}</b> با موفقیت به بخش منابع کانفیگ اضافه شد.",
            parse_mode="HTML",
            reply_markup=channel_list_kb(channels, "config"),
        )
    else:
        await message.answer(
            f"❕ کانال کانفیگ <b>@{clean}</b> از قبل در لیست وجود داشت.",
            parse_mode="HTML",
            reply_markup=channel_list_kb(channels, "config"),
        )


# ---------------------------------------------------------------------------
# ۶. واکشی فوری و ارسال پیش‌نویس پست خودکار به ادمین (Fetch Now)
# ---------------------------------------------------------------------------


async def _max_caption_text_len_for_media(footer: str | None) -> int:
    """محاسبه حداکثر طول مجاز متن پست (کپشن) برای جا شدن با فوتر و حداقل ۱ پروکسی در 1024 کاراکتر."""
    footer_len = len(format_footer_to_html(footer.strip())) if footer and footer.strip() else 0
    # رزرو تقریبی برای فوتر + حداقل یک پروکسی هایپرلینک (~110 کاراکتر) + فاصله‌ها
    return max(80, CAPTION_LIMIT_WITH_MEDIA - footer_len - 120)


async def _fetch_candidate_configs_from_pool(
    limit: int = 10,
    custom_name: str = "",
    old_names: list[str] | None = None,
) -> list[str]:
    """دریافت جدیدترین کانفیگ‌های سالم از مخزن و اعمال نام دلخواه (بدون تغییر مشخصات فنی)."""
    rows = await get_active_configs_from_pool(limit=limit)
    if not rows:
        return []
    raw_cfgs = [r["config_text"] for r in rows if r.get("config_text")]
    if custom_name:
        _, raw_cfgs = apply_custom_post_name("", raw_cfgs, custom_name, old_names or [])
    return raw_cfgs


async def _fetch_media_via_userbot_by_post_id(
    source_channel: str | None, post_id: str | None
) -> tuple[str | None, str | None]:
    """در صورت نداشتن media_url (پست‌های دریافت‌شده توسط یوزربات)، دانلود مجدد مدیا از تلگرام."""
    ub_client = get_active_userbot_client()
    if not ub_client or not ub_client.is_connected() or not post_id or "/" not in post_id:
        return None, None
    ch_part, msg_part = post_id.rsplit("/", 1)
    target_ch = ch_part or source_channel
    if not target_ch or not msg_part.isdigit():
        return None, None
    try:
        entity = await safe_get_entity(ub_client, target_ch)
        if not entity:
            return None, None
        msg = await ub_client.get_messages(entity, ids=int(msg_part))
        if not msg or not getattr(msg, "media", None):
            return None, None
        return await download_userbot_media_to_temp(ub_client, msg)
    except Exception as e:
        logger.warning("خطا در دانلود مجدد مدیا برای %s: %s", post_id, e)
        return None, None


async def generate_and_dispatch_auto_post(
    bot: Bot,
    target_admin_id: int | None = None,
    exclude_post_ids: set[str] | list[str] | None = None,
) -> bool:
    """پیدا کردن بهترین پست مدیادار (با کپشن کامل و بدون برش)، افزودن پروکسی + کانفیگ مخزن و ارسال برای ادمین."""
    logger.info("در حال اجرای فرآیند پیدا کردن برترین پست...")

    _evict_stale_drafts()
    ub_client = get_active_userbot_client()
    require_media = await get_feature_flag("require_media_enabled", True)
    footer = await get_setting("footer", None)
    max_text_len = await _max_caption_text_len_for_media(footer) if require_media else None

    best_post = None
    media_path: str | None = None
    media_type = None

    # ۱. اولویت اول: استفاده از یوزربات فعال (دانلود استریم روی فایل موقت دیسک بدون اشغال رم)
    if ub_client and ub_client.is_connected():
        logger.info("استفاده از یوزربات فعال تلگرام جهت واکشی ایمن...")
        try:
            best_post = await find_best_post_from_userbot(
                ub_client,
                limit_per_channel=10,
                exclude_post_ids=exclude_post_ids,
                require_media=require_media,
                max_text_len=max_text_len,
            )
            if best_post and best_post.get("message_obj"):
                msg_obj = best_post.pop("message_obj")
                if getattr(msg_obj, "media", None):
                    media_path, media_type = await download_userbot_media_to_temp(ub_client, msg_obj)
        except Exception as e:
            logger.error("خطا در واکشی پست از طریق یوزربات: %s", e)

    # ۲. اولویت دوم (فال‌بک): اگر یوزربات فعال نبود، استفاده از اسکرپر وب اصلاح‌شده
    if not best_post:
        logger.info("یوزربات فعال نبود یا پستی یافت نشد، استفاده از ماژول وب اسکرپر...")
        best_post = await find_best_auto_post(
            limit_per_channel=10,
            exclude_post_ids=exclude_post_ids,
            require_media=require_media,
            max_text_len=max_text_len,
        )
        if best_post and best_post.get("media_url"):
            media_type = best_post.get("media_type")
            suffix = ".mp4" if media_type == "video" else ".jpg"
            media_path = await download_media_to_temp(best_post["media_url"], suffix=suffix)

    if not best_post:
        logger.info("پست جدید مدیادار و مناسب (بدون نیاز به کوتاه‌سازی کپشن) یافت نشد.")
        return False

    if require_media and (media_type not in ("photo", "video") or not media_path or not os.path.exists(media_path)):
        logger.info("مدیای پست %s دانلود نشد و به دلیل اجبار وجود مدیا رد شد.", best_post.get("post_id"))
        return False

    # دریافت پروکسی‌های تازه و غیرتکراری (در صورت فعال بودن قابلیت پروکسی)
    fresh_proxies = []
    if await get_feature_flag("add_proxies_enabled", True):
        prx_count = await get_proxy_count()
        prx_shortage = await get_proxy_shortage_mode()
        if ub_client and ub_client.is_connected():
            try:
                fresh_proxies = await fetch_fresh_proxies_from_userbot(
                    ub_client, count=prx_count, shortage_mode=prx_shortage
                )
            except Exception as e:
                logger.warning("خطا در دریافت پروکسی از یوزربات: %s", e)
                await log_activity("proxy_error", str(e), source="userbot")

        if not fresh_proxies:
            fresh_proxies = await get_fresh_proxies(count=prx_count, shortage_mode=prx_shortage)

    raw_text = best_post.get("clean_text") or best_post.get("text") or ""
    custom_name = await get_custom_post_name()
    old_names = await get_old_post_names()

    # دریافت کانفیگ از مخزن (منابع جدا از پست) و نه فقط از خود پست
    pool_configs: list[str] = []
    if await get_feature_flag("auto_replace_config_enabled", True):
        pool_configs = await _fetch_candidate_configs_from_pool(
            limit=10, custom_name=custom_name, old_names=old_names
        )
    raw_configs = list(best_post.get("configs") or [])
    candidate_configs = pool_configs or raw_configs

    # بررسی کلمات ممنوعه روی متن و کانفیگ‌ها
    if await get_feature_flag("blacklist_enabled", True):
        bl_words = await get_blacklist_words()
        blocked, matched_word = check_blacklist(raw_text, candidate_configs, bl_words)
        if blocked:
            await mark_post_processed(best_post["post_id"])
            await log_activity("post_reject", f"کلمه ممنوعه: {matched_word}", source=best_post["post_id"])
            logger.info("پست %s به دلیل کلمه ممنوعه %s رد شد.", best_post["post_id"], matched_word)
            return False

    # اعمال نام دلخواه پست و کانفیگ
    processed_text, processed_configs = apply_custom_post_name(
        raw_text, candidate_configs, custom_name, old_names
    )

    has_media = bool(media_type in ("photo", "video") and media_path and os.path.exists(media_path))
    max_prx = max(1, await get_proxy_count())
    _cap, fits, selected_proxies, selected_configs = compose_post_caption_no_truncate(
        text=processed_text,
        proxies=fresh_proxies,
        footer=footer,
        configs=processed_configs,
        has_media=has_media,
        min_proxies=1 if fresh_proxies else 0,
        max_proxies=max_prx,
        max_configs=1,
    )
    if not fits:
        logger.info("پست %s به دلیل طولانی بودن کپشن (برای عدم حذف/برش متن) رد شد.", best_post["post_id"])
        if media_path and os.path.exists(media_path):
            try:
                os.remove(media_path)
            except OSError:
                pass
        return False

    if selected_proxies:
        await mark_proxies_used(selected_proxies)
        await log_activity("proxy_fetch", "پروکسی‌ها به پیش‌نویس اضافه شدند", count=len(selected_proxies))

    draft_data = {
        "post_id": best_post["post_id"],
        "channel_source": best_post["channel"],
        "text": processed_text,
        "media_type": media_type or best_post.get("media_type"),
        "media_url": best_post.get("media_url"),
        "media_path": media_path,
        "telegram_file_id": None,
        "reactions": best_post.get("reactions", 0),
        "views": best_post.get("views", 0),
        "proxies": selected_proxies,
        "configs": selected_configs,
        "footer": footer,
        "_created_monotonic": time.monotonic(),
    }

    # گیرندگان
    recipients = [target_admin_id] if target_admin_id else list(ADMIN_IDS)

    dispatched = False
    for aid in recipients:
        if not aid:
            continue
        old_draft = ACTIVE_AUTO_DRAFTS.get(aid)
        if old_draft and old_draft is not draft_data:
            _cleanup_draft_media(old_draft)
        ACTIVE_AUTO_DRAFTS[aid] = dict(draft_data)
        try:
            await send_auto_draft_to_admin(bot, aid, ACTIVE_AUTO_DRAFTS[aid])
            dispatched = True
        except Exception as e:
            logger.error("خطا در ارسال پیش‌نویس خودکار به ادمین %s: %s", aid, e)

    return dispatched


async def send_auto_draft_to_admin(bot: Bot, admin_id: int, draft: dict[str, Any]) -> None:
    """ارسال پیش‌نمایش پست پیدا شده همراه با مدیا و ذخیره file_id جهت حذف فایل موقت از دیسک."""
    text = draft.get("text")
    proxies = draft.get("proxies", [])
    configs = draft.get("configs", [])
    footer = draft.get("footer")
    media_type = draft.get("media_type")
    media_path = draft.get("media_path")
    media_url = draft.get("media_url")
    tg_file_id = draft.get("telegram_file_id")

    if not tg_file_id and (not media_path or not os.path.exists(media_path)) and media_url:
        suffix = ".mp4" if media_type == "video" else ".jpg"
        media_path = await download_media_to_temp(media_url, suffix=suffix)
        draft["media_path"] = media_path

    has_media = bool(media_type in ("photo", "video") and (tg_file_id or (media_path and os.path.exists(media_path))))
    caption, overflow_proxies_msg = fit_caption_for_telegram(
        text=text, proxies=proxies, footer=footer, configs=configs, has_media=has_media
    )

    if media_type == "video" and (tg_file_id or (media_path and os.path.exists(media_path))):
        try:
            vid_input = tg_file_id if tg_file_id else FSInputFile(media_path, filename="video.mp4")
            sent = await bot.send_video(
                chat_id=admin_id,
                video=vid_input,
                caption=caption,
                parse_mode="HTML",
                reply_markup=auto_post_review_kb(),
            )
            if getattr(sent, "video", None):
                draft["telegram_file_id"] = sent.video.file_id
                _cleanup_draft_media(draft)
            if overflow_proxies_msg:
                await bot.send_message(chat_id=admin_id, text=overflow_proxies_msg, parse_mode="HTML")
            return
        except Exception as e:
            logger.error("خطا در ارسال ویدیوی پیش‌نمایش: %s", e)

    elif media_type == "photo" and (tg_file_id or (media_path and os.path.exists(media_path))):
        try:
            img_input = tg_file_id if tg_file_id else FSInputFile(media_path, filename="photo.jpg")
            sent = await bot.send_photo(
                chat_id=admin_id,
                photo=img_input,
                caption=caption,
                parse_mode="HTML",
                reply_markup=auto_post_review_kb(),
            )
            if getattr(sent, "photo", None):
                draft["telegram_file_id"] = sent.photo[-1].file_id
                _cleanup_draft_media(draft)
            if overflow_proxies_msg:
                await bot.send_message(chat_id=admin_id, text=overflow_proxies_msg, parse_mode="HTML")
            return
        except Exception as e:
            logger.error("خطا در ارسال تصویر پیش‌نمایش: %s", e)

    await bot.send_message(
        chat_id=admin_id,
        text=caption,
        parse_mode="HTML",
        reply_markup=auto_post_review_kb(),
    )
    _cleanup_draft_media(draft)


@router.callback_query(F.data == "auto_fetch_now")
async def auto_fetch_now_cb(callback: CallbackQuery, bot: Bot) -> None:
    await callback.answer("⏳ در حال جستجو در کانال‌ها و استخراج پروکسی‌ها...", show_alert=False)
    admin_id = callback.from_user.id

    # اگر از قبل پیش‌نویس فعالی برای این ادمین وجود داشته، با کلیک مجدد روی جستجوی پست جدید،
    # پیش‌نویس قبلی رد شده محسوب می‌شود تا دوباره همان پست تکراری به ادمین نمایش داده نشود
    old_draft = ACTIVE_AUTO_DRAFTS.pop(admin_id, None)
    _cleanup_draft_media(old_draft)
    exclude_ids = set()
    if old_draft and old_draft.get("post_id"):
        exclude_ids.add(old_draft["post_id"])
        await mark_post_processed(old_draft["post_id"])
        logger.info("پست قبلی %s به دلیل درخواست پست جدید رد شد.", old_draft["post_id"])

    # همچنین تمام پست‌های پیش‌نویس فعال سایر ادمین‌ها نیز مستثنی می‌شوند
    for d in ACTIVE_AUTO_DRAFTS.values():
        if d.get("post_id"):
            exclude_ids.add(d["post_id"])

    if isinstance(callback.message, Message):
        status_msg = await callback.message.answer("🔍 در حال جستجوی بهترین پست از کانال‌ها و پروکسی‌های تازه...")
    else:
        status_msg = None

    success = await generate_and_dispatch_auto_post(
        bot, target_admin_id=admin_id, exclude_post_ids=exclude_ids
    )
    if status_msg:
        await status_msg.delete()

    if not success:
        await callback.message.answer(
            "❕ پست جدید یا مناسبی در ۵ پست اخیر کانال‌های منبع پیدا نشد (احتمالاً تمام پست‌های اخیر قبلاً بررسی و ارسال شده‌اند)."
        )


# ---------------------------------------------------------------------------
# ۷. ویرایش و افزودن کانفیگ به پست خودکار قبل از ارسال
# ---------------------------------------------------------------------------


@router.callback_query(F.data == "auto_cfg_edit")
async def auto_edit_config_prompt(callback: CallbackQuery, state: FSMContext) -> None:
    admin_id = callback.from_user.id
    draft = ACTIVE_AUTO_DRAFTS.get(admin_id)
    if not draft:
        await callback.answer("پیش‌نویس منقضی شده است.", show_alert=True)
        return

    await state.set_state(AutoPostStates.waiting_config)
    await callback.message.answer(
        "🔑 <b>افزودن یا تغییر کانفیگ (V2Ray / Vless / Vmess / Trojan / SS)</b>\n\n"
        "کانفیگ‌ها را در یک یا چند پیام ارسال یا فوروارد کنید.\n"
        "• تمام کانفیگ‌ها به صورت <b>جمع‌شونده (Expandable Collapse)</b> و <b>مونو‌اسپیس (Code)</b> برای کپی آسان در پست قرار می‌گیرند.\n"
        "• برای حذف کانفیگ‌های قبلی عبارت <code>-</code> را ارسال کنید.",
        parse_mode="HTML",
    )
    await callback.answer()


@router.message(AutoPostStates.waiting_config, F.text)
async def handle_save_auto_config(message: Message, state: FSMContext, bot: Bot) -> None:
    admin_id = message.from_user.id
    draft = ACTIVE_AUTO_DRAFTS.get(admin_id)
    if not draft:
        await state.clear()
        await message.answer("پیش‌نویسی یافت نشد.", reply_markup=main_menu_kb())
        return

    raw_text = message.text.strip()
    if raw_text == "-":
        draft["configs"] = []
    else:
        # استخراج کانفیگ‌ها
        _, extracted_cfgs, _ = extract_post_elements(raw_text)
        if extracted_cfgs:
            draft["configs"] = extracted_cfgs
        else:
            draft["configs"] = [line.strip() for line in raw_text.splitlines() if line.strip()]

    await state.clear()
    await message.answer("✅ کانفیگ‌ها اضافه شدند. پیش‌نمایش جدید:")
    await send_auto_draft_to_admin(bot, admin_id, draft)


@router.callback_query(F.data == "auto_txt_edit")
async def auto_edit_text_prompt(callback: CallbackQuery, state: FSMContext) -> None:
    admin_id = callback.from_user.id
    draft = ACTIVE_AUTO_DRAFTS.get(admin_id)
    if not draft:
        await callback.answer("پیش‌نویس منقضی شده است.", show_alert=True)
        return

    await state.set_state(AutoPostStates.waiting_text)
    await callback.message.answer(
        "✏️ <b>ویرایش متن کپشن پست</b>\n\n"
        "لطفاً متن جدید مورد نظر خود را ارسال کنید (لینک‌ها و اموجی‌ها پشتیبانی می‌شوند):",
        parse_mode="HTML",
    )
    await callback.answer()


@router.message(AutoPostStates.waiting_text, F.text)
async def handle_save_auto_text(message: Message, state: FSMContext, bot: Bot) -> None:
    admin_id = message.from_user.id
    draft = ACTIVE_AUTO_DRAFTS.get(admin_id)
    if not draft:
        await state.clear()
        await message.answer("پیش‌نویسی یافت نشد.", reply_markup=main_menu_kb())
        return

    draft["text"] = message.text.strip()
    await state.clear()
    await message.answer("✅ متن بروزرسانی شد. پیش‌نمایش جدید:")
    await send_auto_draft_to_admin(bot, admin_id, draft)


@router.callback_query(F.data == "auto_prx_edit")
async def auto_edit_proxy_prompt(callback: CallbackQuery, state: FSMContext) -> None:
    admin_id = callback.from_user.id
    draft = ACTIVE_AUTO_DRAFTS.get(admin_id)
    if not draft:
        await callback.answer("پیش‌نویس منقضی شده است.", show_alert=True)
        return

    await state.set_state(AutoPostStates.waiting_proxy)
    await callback.message.answer(
        "✏️ <b>ویرایش پروکسی‌های پست</b>\n\n"
        "لینک‌های پروکسی جدید را بفرستید (یا عبارت <code>-</code> برای حذف پروکسی‌ها):",
        parse_mode="HTML",
    )
    await callback.answer()


@router.message(AutoPostStates.waiting_proxy, F.text)
async def handle_save_auto_proxy(message: Message, state: FSMContext, bot: Bot) -> None:
    admin_id = message.from_user.id
    draft = ACTIVE_AUTO_DRAFTS.get(admin_id)
    if not draft:
        await state.clear()
        await message.answer("پیش‌نویسی یافت نشد.", reply_markup=main_menu_kb())
        return

    raw = message.text.strip()
    if raw == "-":
        draft["proxies"] = []
    else:
        draft["proxies"] = parse_proxies_to_html(raw)

    await state.clear()
    await message.answer("✅ پروکسی‌ها بروزرسانی شدند. پیش‌نمایش جدید:")
    await send_auto_draft_to_admin(bot, admin_id, draft)


# ---------------------------------------------------------------------------
# ۸. رد کردن یا انتشار پست در کانال
# ---------------------------------------------------------------------------


@router.callback_query(F.data == "auto_skip_post")
async def auto_skip_post_cb(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    admin_id = callback.from_user.id
    draft = ACTIVE_AUTO_DRAFTS.pop(admin_id, None)
    _cleanup_draft_media(draft)
    if draft and draft.get("post_id"):
        await mark_post_processed(draft["post_id"])

    if isinstance(callback.message, Message):
        await callback.message.edit_reply_markup()
        await callback.message.answer("🗑 این پست رد شد و در نوبت‌های بعدی پیشنهاد نخواهد شد.", reply_markup=main_menu_kb())
    await callback.answer()


@router.callback_query(F.data == "auto_pub_confirm")
async def auto_publish_cb(callback: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    await state.clear()
    admin_id = callback.from_user.id
    draft = ACTIVE_AUTO_DRAFTS.get(admin_id)
    if not draft:
        await callback.answer("پیش‌نویس یافت نشد یا منقضی شده است.", show_alert=True)
        return

    channel_target = await get_setting("channel_id", DEFAULT_CHANNEL_ID)
    if not channel_target:
        await callback.answer("کانال مقصد تنظیم نشده است! ابتدا از منوی ربات کانال را تنظیم کنید.", show_alert=True)
        return

    text = draft.get("text")
    proxies = draft.get("proxies", [])
    configs = draft.get("configs", [])
    footer = draft.get("footer")
    media_type = draft.get("media_type")
    media_url = draft.get("media_url")
    post_id = draft.get("post_id")

    # بررسی کلمات ممنوعه قبل از انتشار
    if await get_feature_flag("blacklist_enabled", True):
        bl_words = await get_blacklist_words()
        blocked, matched_word = check_blacklist(text, configs, bl_words)
        if blocked:
            await log_activity("post_reject", f"کلمه ممنوعه: {matched_word}", source=post_id)
            await callback.answer(f"🚫 رد شد: کلمه ممنوعه «{matched_word}» یافت شد.", show_alert=True)
            return

    # تست و پالایش کانفیگ در صورت فعال بودن
    if configs and await get_feature_flag("config_test_enabled", True):
        valid_cfgs, _ = await filter_and_test_configs(configs, run_connectivity_test=True)
        if not valid_cfgs:
            await log_activity("post_reject", "کانفیگ معتبر/قابل دسترس یافت نشد", source=post_id)
            await callback.answer("🚫 کانفیگ‌ها نامعتبر یا غیرقابل دسترس هستند.", show_alert=True)
            return
        configs = valid_cfgs

    custom_name = await get_custom_post_name()
    old_names = await get_old_post_names()
    text, configs = apply_custom_post_name(text, configs, custom_name, old_names)

    tg_file_id = draft.get("telegram_file_id")
    media_path = draft.get("media_path")
    if not tg_file_id and (not media_path or not os.path.exists(media_path)) and media_url:
        suffix = ".mp4" if media_type == "video" else ".jpg"
        media_path = await download_media_to_temp(media_url, suffix=suffix)
        draft["media_path"] = media_path

    has_media = bool(
        media_type in ("photo", "video")
        and (tg_file_id or (media_path and os.path.exists(media_path)) or media_url)
    )
    final_caption, overflow_proxies_msg = fit_caption_for_telegram(
        text=text, proxies=proxies, footer=footer, configs=configs, has_media=has_media
    )

    if caption_too_long(final_caption, has_media):
        await callback.answer("متن پست به همراه کانفیگ و پروکسی بیش از حد مجاز تلگرام است!", show_alert=True)
        return

    try:
        sent_msg_id = None

        if media_type == "video" and (tg_file_id or (media_path and os.path.exists(media_path))):
            vid_input = tg_file_id if tg_file_id else FSInputFile(media_path, filename="video.mp4")
            msg = await bot.send_video(
                chat_id=channel_target,
                video=vid_input,
                caption=final_caption,
                parse_mode="HTML",
            )
            sent_msg_id = msg.message_id
        elif media_type == "photo" and (tg_file_id or (media_path and os.path.exists(media_path))):
            img_input = tg_file_id if tg_file_id else FSInputFile(media_path, filename="post.jpg")
            msg = await bot.send_photo(
                chat_id=channel_target,
                photo=img_input,
                caption=final_caption,
                parse_mode="HTML",
            )
            sent_msg_id = msg.message_id
        elif media_type == "video" and media_url:
            try:
                msg = await bot.send_video(
                    chat_id=channel_target,
                    video=media_url,
                    caption=final_caption,
                    parse_mode="HTML",
                )
                sent_msg_id = msg.message_id
            except Exception:
                pass

        if not sent_msg_id:
            msg = await bot.send_message(
                chat_id=channel_target,
                text=final_caption,
                parse_mode="HTML",
            )
            sent_msg_id = msg.message_id

        if overflow_proxies_msg:
            await bot.send_message(
                chat_id=channel_target,
                text=overflow_proxies_msg,
                parse_mode="HTML",
            )

        # علامت‌گذاری پست به عنوان پردازش شده
        if post_id:
            await mark_post_processed(post_id)

        # لاگ در دیتابیس
        await log_post(
            admin_id=admin_id,
            channel_id=channel_target,
            channel_message_id=sent_msg_id,
            media_type=media_type,
            media_ref=[media_url] if media_url else [],
            post_text=final_caption,
            proxies=proxies,
            configs=configs,
        )
        await set_setting("last_publish_at", datetime.now(timezone.utc).isoformat())
        await log_activity("post_publish", f"منتشر در {channel_target}", source=post_id)

        popped = ACTIVE_AUTO_DRAFTS.pop(admin_id, None)
        _cleanup_draft_media(popped)
        gc.collect()

        if isinstance(callback.message, Message):
            await callback.message.edit_reply_markup()
            await callback.message.answer(
                f"🚀 <b>پست با موفقیت در کانال {channel_target} منتشر شد!</b>",
                parse_mode="HTML",
                reply_markup=main_menu_kb(),
            )
        await callback.answer("منتشر شد!", show_alert=True)

    except Exception as e:
        logger.error("خطا در انتشار پست در کانال %s: %s", channel_target, e)
        await log_activity("telegram_error", str(e), source=channel_target)
        await callback.answer(f"خطا در انتشار: {e}", show_alert=True)


# ---------------------------------------------------------------------------
# ۹. همگام‌سازی مخزن کانفیگ (جدا از پست‌ها)، صف انتشار و زمان‌بند یکتای پس‌زمینه
# ---------------------------------------------------------------------------


async def sync_config_pool() -> dict[str, int]:
    """جمع‌آوری کانفیگ‌های جدید از کانال‌های منبع کانفیگ (بدون ارسال پست مستقل فقط‌کانفیگ)."""
    stats = {"added": 0, "rejected": 0, "sources": 0}
    config_channels = await get_config_channels()
    if not config_channels:
        return stats

    ub_client = get_active_userbot_client()
    bl_enabled = await get_feature_flag("blacklist_enabled", True)
    bl_words = await get_blacklist_words() if bl_enabled else []
    cfg_test_enabled = await get_feature_flag("config_test_enabled", True)

    for ch in config_channels:
        stats["sources"] += 1
        try:
            items: list[dict[str, Any]] = []
            if ub_client and ub_client.is_connected():
                items = await fetch_latest_configs_from_userbot_channel(ub_client, ch, limit=10)
            if not items:
                items = await fetch_latest_configs_from_channel(ch, max_posts=10)
            if not items:
                continue

            for item in items:
                cfg = (item.get("config") or "").strip()
                if not cfg:
                    continue
                if bl_enabled and bl_words:
                    blocked, _ = check_blacklist("", [cfg], bl_words)
                    if blocked:
                        stats["rejected"] += 1
                        continue
                fmt_ok, _ = validate_config_structure(cfg)
                if not fmt_ok:
                    stats["rejected"] += 1
                    continue
                is_alive = True
                if cfg_test_enabled:
                    is_alive, _ = await test_config_connectivity(cfg, timeout=3.0)
                if not is_alive:
                    stats["rejected"] += 1
                    continue
                key = config_identity_key(cfg)
                await upsert_config_to_pool(
                    config_key=key,
                    config_text=cfg,
                    source_channel=item.get("source_channel") or ch,
                    source_post_id=item.get("source_post_id"),
                    is_alive=True,
                )
                stats["added"] += 1
        except Exception as e:
            logger.warning("خطا در جمع‌آوری کانفیگ از کانال %s: %s", ch, e)
            await log_activity("scheduler_error", str(e), source=ch)

    await cleanup_config_pool(max_keep=150)
    if stats["added"]:
        await log_activity(
            "config_pool_sync",
            f"{stats['added']} کانفیگ تازه در مخزن ذخیره شد",
            count=stats["added"],
        )
    return stats


async def recheck_config_pool(limit: int = 30) -> dict[str, int]:
    """بررسی مجدد دوره‌ای کانفیگ‌های ذخیره‌شده در مخزن و غیرفعال‌سازی موارد ازکارافتاده."""
    stats = {"checked": 0, "alive": 0, "dead": 0}
    if not await get_feature_flag("config_test_enabled", True):
        return stats
    rows = await get_configs_for_recheck(limit=limit)
    for r in rows:
        stats["checked"] += 1
        cfg_text = r.get("config_text") or ""
        ok, _ = await test_config_connectivity(cfg_text, timeout=3.0)
        await update_config_pool_status(int(r["id"]), ok)
        if ok:
            stats["alive"] += 1
        else:
            stats["dead"] += 1
    await cleanup_config_pool(max_keep=150)
    await set_setting("last_config_recheck_at", datetime.now(timezone.utc).isoformat())
    return stats


async def sync_latest_posts_to_queue() -> dict[str, int]:
    """دریافت آخرین پست معتبر هر منبع پست (ترجیحاً مدیادار و با کپشن مناسب)، بدون ارسال پست مستقل فقط‌کانفیگ."""
    stats = {"ready": 0, "rejected": 0, "unchanged": 0}
    post_channels = await get_post_channels()
    if not post_channels:
        return stats

    ub_client = get_active_userbot_client()
    bl_enabled = await get_feature_flag("blacklist_enabled", True)
    bl_words = await get_blacklist_words() if bl_enabled else []
    bl_ver = await get_blacklist_version()
    cfg_test_enabled = await get_feature_flag("config_test_enabled", True)
    require_media = await get_feature_flag("require_media_enabled", True)
    footer = await get_setting("footer", None)
    max_text_len = await _max_caption_text_len_for_media(footer) if require_media else None
    custom_name = await get_custom_post_name()
    old_names = await get_old_post_names()

    for ch in post_channels:
        try:
            latest = None
            if ub_client and ub_client.is_connected():
                latest = await fetch_latest_post_from_userbot_channel(
                    ub_client, ch, prefer_media=require_media
                )
            if not latest:
                latest = await fetch_latest_post_from_channel(ch)
            if not latest:
                continue

            post_id = latest["post_id"]
            msg_num = int(latest.get("message_num") or 0)
            src_state = await get_source_state(ch)

            if src_state and src_state.get("last_post_id") == post_id:
                stats["unchanged"] += 1
                continue
            if src_state and msg_num and int(src_state.get("last_message_num") or 0) >= msg_num:
                stats["unchanged"] += 1
                continue
            if await is_post_rejected_for_current_rules(post_id, bl_ver):
                stats["unchanged"] += 1
                continue

            raw_text = latest.get("raw_text") or ""
            clean_text = latest.get("clean_text") or latest.get("text") or ""
            configs = list(latest.get("configs") or [])

            # اجبار وجود مدیا (عکس/ویدیو) در صف انتشار
            if require_media and latest.get("media_type") not in ("photo", "video"):
                reason = "پست فاقد مدیا (عکس/ویدیو)"
                c_hash = compute_content_hash(clean_text, configs)
                await upsert_queue_post(
                    source_channel=ch,
                    post_id=post_id,
                    content_hash=c_hash,
                    raw_text=raw_text,
                    clean_text=clean_text,
                    configs=configs,
                    proxies=[],
                    media_type=latest.get("media_type"),
                    media_url=latest.get("media_url"),
                    status="rejected",
                    reject_reason=reason,
                    blacklist_version=bl_ver,
                    replace_existing_for_source=False,
                )
                await update_source_state(ch, post_id, msg_num, c_hash)
                stats["rejected"] += 1
                continue

            # جلوگیری از ورود پست‌هایی که کپشن آن‌ها در سقف مدیا جا نمی‌شود (عدم برش/حذف کپشن)
            if max_text_len is not None and len(clean_text or "") > max_text_len:
                reason = "کپشن پست طولانی است (برای جلوگیری از برش متن)"
                c_hash = compute_content_hash(clean_text, configs)
                await upsert_queue_post(
                    source_channel=ch,
                    post_id=post_id,
                    content_hash=c_hash,
                    raw_text=raw_text,
                    clean_text=clean_text,
                    configs=configs,
                    proxies=[],
                    media_type=latest.get("media_type"),
                    media_url=latest.get("media_url"),
                    status="rejected",
                    reject_reason=reason,
                    blacklist_version=bl_ver,
                    replace_existing_for_source=False,
                )
                await update_source_state(ch, post_id, msg_num, c_hash)
                stats["rejected"] += 1
                continue

            # بررسی کلمات ممنوعه
            if bl_enabled and bl_words:
                blocked, matched_word = check_blacklist(clean_text, configs, bl_words)
                if blocked:
                    reason = f"کلمه ممنوعه: {matched_word}"
                    c_hash = compute_content_hash(clean_text, configs)
                    await upsert_queue_post(
                        source_channel=ch,
                        post_id=post_id,
                        content_hash=c_hash,
                        raw_text=raw_text,
                        clean_text=clean_text,
                        configs=configs,
                        proxies=[],
                        media_type=latest.get("media_type"),
                        media_url=latest.get("media_url"),
                        status="rejected",
                        reject_reason=reason,
                        blacklist_version=bl_ver,
                        replace_existing_for_source=False,
                    )
                    await update_source_state(ch, post_id, msg_num, c_hash)
                    await log_activity("post_reject", reason, source=post_id)
                    stats["rejected"] += 1
                    continue

            # تست و پالایش کانفیگ‌ها
            if configs:
                valid_cfgs, _ = await filter_and_test_configs(
                    configs, run_connectivity_test=cfg_test_enabled
                )
                if not valid_cfgs:
                    reason = "کانفیگ نامعتبر یا غیرقابل دسترس"
                    c_hash = compute_content_hash(clean_text, configs)
                    await upsert_queue_post(
                        source_channel=ch,
                        post_id=post_id,
                        content_hash=c_hash,
                        raw_text=raw_text,
                        clean_text=clean_text,
                        configs=configs,
                        proxies=[],
                        media_type=latest.get("media_type"),
                        media_url=latest.get("media_url"),
                        status="rejected",
                        reject_reason=reason,
                        blacklist_version=bl_ver,
                        replace_existing_for_source=False,
                    )
                    await update_source_state(ch, post_id, msg_num, c_hash)
                    await log_activity("post_reject", reason, source=post_id)
                    stats["rejected"] += 1
                    continue
                configs = valid_cfgs

            # اعمال نام دلخواه
            clean_text, configs = apply_custom_post_name(
                clean_text, configs, custom_name, old_names
            )

            c_hash = compute_content_hash(clean_text, configs)
            if await is_content_hash_published(c_hash):
                reason = "محتوای تکراری"
                await upsert_queue_post(
                    source_channel=ch,
                    post_id=post_id,
                    content_hash=c_hash,
                    raw_text=raw_text,
                    clean_text=clean_text,
                    configs=configs,
                    proxies=[],
                    media_type=latest.get("media_type"),
                    media_url=latest.get("media_url"),
                    status="rejected",
                    reject_reason=reason,
                    blacklist_version=bl_ver,
                    replace_existing_for_source=False,
                )
                await update_source_state(ch, post_id, msg_num, c_hash)
                await log_activity("post_reject", reason, source=post_id)
                stats["rejected"] += 1
                continue

            await upsert_queue_post(
                source_channel=ch,
                post_id=post_id,
                content_hash=c_hash,
                raw_text=raw_text,
                clean_text=clean_text,
                configs=configs,
                proxies=[],
                media_type=latest.get("media_type"),
                media_url=latest.get("media_url"),
                status="ready",
                blacklist_version=bl_ver,
                replace_existing_for_source=True,
            )
            await update_source_state(ch, post_id, msg_num, c_hash)
            await log_activity("post_fetch", "پست جدید در صف آماده شد", source=post_id)
            stats["ready"] += 1

        except Exception as e:
            logger.warning("خطا در همگام‌سازی کانال %s: %s", ch, e)
            await log_activity("scheduler_error", str(e), source=ch)

    return stats


async def publish_next_from_queue(bot: Bot) -> tuple[bool, str]:
    """انتشار جدیدترین پست آماده از صف پس از اعتبارسنجی مجدد و افزودن پروکسی."""
    channel_target = await get_setting("channel_id", DEFAULT_CHANNEL_ID)
    if not channel_target:
        return False, "⚠️ کانال مقصد تنظیم نشده است."

    item = await get_next_ready_queue_post()
    if not item:
        return False, "❕ پست آماده‌ای در صف انتشار وجود ندارد."

    qid = item["id"]
    post_id = item["post_id"]
    text = item.get("clean_text") or ""
    configs = list(item.get("configs") or [])

    # اعتبارسنجی مجدد پیش از ارسال
    if await get_feature_flag("blacklist_enabled", True):
        bl_words = await get_blacklist_words()
        blocked, matched_word = check_blacklist(text, configs, bl_words)
        if blocked:
            reason = f"کلمه ممنوعه: {matched_word}"
            bl_ver = await get_blacklist_version()
            await update_queue_post_status(qid, "rejected", reject_reason=reason, blacklist_version=bl_ver)
            await log_activity("post_reject", reason, source=post_id)
            return False, f"🚫 پست {post_id} در بررسی مجدد رد شد ({reason})."

    if configs and await get_feature_flag("config_test_enabled", True):
        valid_cfgs, _ = await filter_and_test_configs(configs, run_connectivity_test=True)
        if not valid_cfgs:
            reason = "کانفیگ‌ها در اعتبارسنجی مجدد نامعتبر بودند"
            await update_queue_post_status(qid, "rejected", reject_reason=reason)
            await log_activity("post_reject", reason, source=post_id)
            return False, f"🚫 پست {post_id} رد شد: {reason}"
        configs = valid_cfgs

    if await is_content_hash_published(item.get("content_hash") or ""):
        await update_queue_post_status(qid, "rejected", reject_reason="محتوای تکراری")
        return False, f"🚫 پست {post_id} تکراری است و منتشر نشد."

    custom_name = await get_custom_post_name()
    old_names = await get_old_post_names()
    text, configs = apply_custom_post_name(text, configs, custom_name, old_names)

    # دریافت کانفیگ‌های سالم از مخزن کانفیگ (اگر فعال باشد)
    used_pool_keys: list[str] = []
    if await get_feature_flag("auto_replace_config_enabled", True):
        pool_cfgs = await _fetch_candidate_configs_from_pool(
            limit=10, custom_name=custom_name, old_names=old_names
        )
        if pool_cfgs:
            # اولویت با کانفیگ‌های تازه مخزن، سپس کانفیگ خود پست
            configs = pool_cfgs + [c for c in configs if c not in pool_cfgs]

    # دریافت پروکسی‌ها
    proxies: list[str] = []
    if await get_feature_flag("add_proxies_enabled", True):
        prx_count = await get_proxy_count()
        prx_shortage = await get_proxy_shortage_mode()
        ub_client = get_active_userbot_client()
        if ub_client and ub_client.is_connected():
            try:
                proxies = await fetch_fresh_proxies_from_userbot(
                    ub_client, count=prx_count, shortage_mode=prx_shortage
                )
            except Exception as e:
                await log_activity("proxy_error", str(e), source="userbot")
        if not proxies:
            proxies = await get_fresh_proxies(count=prx_count, shortage_mode=prx_shortage)

    footer = await get_setting("footer", None)
    media_type = item.get("media_type")
    media_url = item.get("media_url")
    media_path: str | None = None
    if media_url and media_type in ("photo", "video"):
        suffix = ".mp4" if media_type == "video" else ".jpg"
        media_path = await download_media_to_temp(media_url, suffix=suffix)
    elif media_type in ("photo", "video") and not media_url:
        # دانلود مدیا از طریق یوزربات برای پست‌هایی که لینک وب ندارند
        media_path, detected_type = await _fetch_media_via_userbot_by_post_id(
            item.get("source_channel"), post_id
        )
        if detected_type:
            media_type = detected_type
    has_media = bool(media_type in ("photo", "video") and media_path and os.path.exists(media_path))

    # اجبار وجود مدیا: هرگز پست بدون عکس/ویدیو در کانال ارسال نکن
    require_media = await get_feature_flag("require_media_enabled", True)
    if require_media and not has_media:
        reason = "پست فاقد مدیا (عکس/ویدیو) بود و رد شد"
        await update_queue_post_status(qid, "rejected", reject_reason=reason)
        await log_activity("post_reject", reason, source=post_id)
        return False, f"🚫 پست <code>{post_id}</code> رد شد: {reason}"

    # چیدمان یکپارچه بدون برش/حذف کپشن اصلی: مدیا + کپشن کامل + ۱ تا N پروکسی + (در صورت جا شدن) کانفیگ + فوتر
    max_prx = max(1, await get_proxy_count())
    caption, fits, selected_proxies, selected_configs = compose_post_caption_no_truncate(
        text=text,
        proxies=proxies,
        footer=footer,
        configs=configs,
        has_media=has_media,
        min_proxies=1 if proxies else 0,
        max_proxies=max_prx,
        max_configs=1,
    )
    if not fits or caption is None:
        if media_path and os.path.exists(media_path):
            try:
                os.remove(media_path)
            except OSError:
                pass
        reason = "کپشن پست طولانی است (برای جلوگیری از برش کپشن رد شد)"
        await update_queue_post_status(qid, "rejected", reject_reason=reason)
        await log_activity("post_reject", reason, source=post_id)
        return False, f"🚫 پست <code>{post_id}</code> رد شد: {reason}"

    if selected_proxies:
        await mark_proxies_used(selected_proxies)
        await log_activity("proxy_fetch", "درج پروکسی در انتشار صف", source=post_id, count=len(selected_proxies))
    if selected_configs:
        used_pool_keys = [config_identity_key(c) for c in selected_configs]

    try:
        sent_msg_id = None
        if media_type == "video" and has_media:
            msg = await bot.send_video(
                chat_id=channel_target,
                video=FSInputFile(media_path, filename="video.mp4"),
                caption=caption,
                parse_mode="HTML",
            )
            sent_msg_id = msg.message_id
        elif media_type == "photo" and has_media:
            msg = await bot.send_photo(
                chat_id=channel_target,
                photo=FSInputFile(media_path, filename="post.jpg"),
                caption=caption,
                parse_mode="HTML",
            )
            sent_msg_id = msg.message_id
        else:
            msg = await bot.send_message(
                chat_id=channel_target,
                text=caption,
                parse_mode="HTML",
            )
            sent_msg_id = msg.message_id

        if used_pool_keys:
            await mark_config_pool_used(used_pool_keys)
        await update_queue_post_status(qid, "published")
        await mark_post_processed(post_id)
        await log_post(
            admin_id=0,
            channel_id=channel_target,
            channel_message_id=sent_msg_id,
            media_type=media_type,
            media_ref=[media_url] if media_url else [],
            post_text=caption,
            proxies=selected_proxies,
            configs=selected_configs,
        )
        now_iso = datetime.now(timezone.utc).isoformat()
        await set_setting("last_publish_at", now_iso)
        await log_activity("post_publish", f"منتشر از صف در {channel_target}", source=post_id)
        return True, f"🚀 پست <code>{post_id}</code> با موفقیت منتشر شد."

    except Exception as e:
        logger.error("خطا در ارسال پست صف %s به تلگرام: %s", post_id, e)
        await update_queue_post_status(qid, "error", error_message=str(e)[:200])
        await log_activity("telegram_error", str(e), source=post_id)
        return False, f"❌ خطا در ارسال پست به تلگرام: {e}"
    finally:
        if media_path and os.path.exists(media_path):
            try:
                os.remove(media_path)
            except OSError:
                pass
        gc.collect()


async def auto_scheduler_task(bot: Bot) -> None:
    """تسک پس‌زمینه زمان‌بندی یکتا با ذخیره وضعیت در دیتابیس و قفل ضدتکرار."""
    logger.info("تسک زمان‌بندی خودکار پست‌ها فعال شد.")

    while True:
        try:
            await asyncio.sleep(20)
            sched_state = await get_scheduler_state()
            if sched_state != "running":
                continue

            if _SCHEDULER_LOCK.locked():
                continue

            async with _SCHEDULER_LOCK:
                interval_minutes = await get_auto_interval()
                now_dt = datetime.now(timezone.utc)
                next_pub_raw = await get_setting("next_publish_at", None)

                due = False
                if not next_pub_raw:
                    due = True
                else:
                    try:
                        next_dt = datetime.fromisoformat(next_pub_raw)
                        if next_dt.tzinfo is None:
                            next_dt = next_dt.replace(tzinfo=timezone.utc)
                        if now_dt >= next_dt:
                            due = True
                    except Exception:
                        due = True

                if not due:
                    continue

                logger.info("موعد اجرای زمان‌بند خودکار فرا رسید.")
                next_dt = now_dt + timedelta(minutes=interval_minutes)
                await set_setting("next_publish_at", next_dt.isoformat())

                if await get_feature_flag("auto_fetch_enabled", True):
                    # ۱. ابتدا مخزن کانفیگ‌ها (منابع جداگانه) را به‌روز و در صورت موعد، دوباره تست کن
                    # (هرگز پست مستقل فقط کانفیگ ارسال نمی‌شود!)
                    if await get_feature_flag("auto_replace_config_enabled", True):
                        await sync_config_pool()
                        last_recheck_raw = await get_setting("last_config_recheck_at", None)
                        recheck_mins = await get_config_recheck_interval()
                        recheck_due = True
                        if last_recheck_raw:
                            try:
                                lr_dt = datetime.fromisoformat(last_recheck_raw)
                                if lr_dt.tzinfo is None:
                                    lr_dt = lr_dt.replace(tzinfo=timezone.utc)
                                recheck_due = now_dt >= lr_dt + timedelta(minutes=recheck_mins)
                            except Exception:
                                recheck_due = True
                        if recheck_due:
                            await recheck_config_pool(limit=30)

                        await sync_latest_posts_to_queue()
                        await publish_next_from_queue(bot)
                    else:
                        await generate_and_dispatch_auto_post(bot)
                gc.collect()

        except asyncio.CancelledError:
            logger.info("تسک زمان‌بندی خودکار لغو شد.")
            break
        except Exception as e:
            logger.error("خطا در تسک زمان‌بندی خودکار: %s", e)
            await log_activity("scheduler_error", str(e))
            await asyncio.sleep(10)
