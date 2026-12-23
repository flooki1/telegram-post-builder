import asyncio

from aiogram import Bot, F, Router
from aiogram.filters import Filter, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import (
    CallbackQuery,
    InputMediaDocument,
    InputMediaPhoto,
    InputMediaVideo,
    Message,
)

from config import DEFAULT_CHANNEL_ID
from database import (
    get_blacklist_words,
    get_custom_post_name,
    get_feature_flag,
    get_old_post_names,
    get_setting,
    log_activity,
    log_post,
)
from handlers.common import IsAdmin
from keyboards import (
    config_ask_kb,
    config_confirm_kb,
    main_menu_kb,
    media_ask_kb,
    media_confirm_kb,
    preview_kb,
    proxy_ask_kb,
    proxy_confirm_kb,
    text_ask_kb,
    text_confirm_kb,
)
from states import PostStates, SettingsStates
from utils import (
    apply_custom_post_name,
    build_caption,
    build_config_block,
    build_proxy_block,
    caption_too_long,
    check_blacklist,
    deduplicate_configs,
    extract_post_elements,
    fit_caption_for_telegram,
    format_text_to_html,
    parse_proxies_to_html,
    validate_config_structure,
)

router = Router(name="post_builder")

# فیلتر ادمین برای امنیت و جلوگیری از دسترسی کاربران غیرمجاز
router.message.filter(IsAdmin())
router.callback_query.filter(IsAdmin())


def is_forwarded_message(message: Message) -> bool:
    """تشخیص اینکه آیا پیام فوروارد شده است یا خیر."""
    return bool(
        getattr(message, "forward_origin", None)
        or getattr(message, "forward_date", None)
        or getattr(message, "forward_from", None)
        or getattr(message, "forward_from_chat", None)
        or getattr(message, "forward_sender_name", None)
    )


def get_message_html(message: Message) -> str:
    """دریافت متن یا کپشن پیام به همراه فرمت‌بندی HTML بدون خطای ویژگی ناموجود."""
    try:
        val = message.html_text
        if val:
            return val
    except Exception:
        pass
    return message.caption or message.text or ""



class IsPostCandidate(Filter):
    """تشخیص پیام‌های متنی که کاندیدای ساخت پست هستند (شامل فوروارد، کانفیگ، پروکسی یا متن پست)."""

    async def __call__(self, message: Message) -> bool:
        if not message.text:
            return False
        text = message.text.strip()
        # نادیده گرفتن دستورات و دکمه‌های منوی اصلی
        if text in ("➕ ساخت پست", "⚙️ حالت خودکار (Auto Mode)", "✏️ تنظیم کپشن ثابت (Footer)", "📡 تنظیم کانال"):
            return False
        if text.startswith("/"):
            return False
        if is_forwarded_message(message):
            return True
        content = message.html_text or message.text or ""
        lower = content.lower()
        if any(c in lower for c in ("vless://", "vmess://", "trojan://", "ss://", "t.me/proxy", "tg://proxy")):
            return True
        # اگر متن دارای شکست خط یا بیش از ۳۰ کاراکتر باشد
        if len(content) > 30 or "\n" in content:
            return True
        return False


# بافر موقت برای جمع‌آوری آلبوم‌ها (media group)
_ALBUM_BUFFERS: dict[str, dict] = {}
_ALBUM_TASKS: dict[str, asyncio.Task] = {}
_CANCELLED_ALBUMS: set[str] = set()


def cancel_all_albums() -> None:
    """لغو تمام تسک‌های در حال جمع‌آوری آلبوم و خالی کردن بافرها."""
    for gid, task in list(_ALBUM_TASKS.items()):
        task.cancel()
        _CANCELLED_ALBUMS.add(gid)
    for gid in list(_ALBUM_BUFFERS.keys()):
        _CANCELLED_ALBUMS.add(gid)
    _ALBUM_BUFFERS.clear()
    _ALBUM_TASKS.clear()
    if len(_CANCELLED_ALBUMS) > 200:
        _CANCELLED_ALBUMS.clear()


# ---------------------------------------------------------------------------
# ورود به ویزارد و مدیریت پیام‌های ارسالی / فورواردی در منوی اصلی
# ---------------------------------------------------------------------------

@router.message(F.text == "➕ ساخت پست")
async def start_post_wizard(message: Message, state: FSMContext) -> None:
    cancel_all_albums()
    await state.clear()
    await state.update_data(text=None, configs=[], proxies=[], media_type=None, media_items=[])
    await _ask_media(message, state)


async def _ask_media(message: Message, state: FSMContext) -> None:
    await state.set_state(PostStates.waiting_media)
    await message.answer(
        "📎 رسانه‌ی پست را ارسال یا فوروارد کنید (عکس، ویدیو، گیف یا فایل/سند).\n"
        "می‌توانید چند رسانه را هم به‌صورت آلبوم (Media Group) بفرستید.\n"
        "اگر پست بدون رسانه است، متن را مستقیماً بفرستید یا روی «🚫 بدون رسانه» بزنید.",
        reply_markup=media_ask_kb(),
    )


@router.message(StateFilter(None), F.text, IsPostCandidate())
async def handle_direct_text_post(message: Message, state: FSMContext) -> None:
    """دریافت مستقیم یا فوروارد پیام متنی در منوی اصلی بدون نیاز به زدن دکمه ساخت پست."""
    cancel_all_albums()
    await state.clear()
    content = message.html_text or message.text or ""
    parsed_text, configs, proxies = extract_post_elements(content)
    await state.update_data(
        media_type=None,
        media_items=[],
        text=parsed_text,
        configs=configs,
        proxies=proxies,
    )
    await state.set_state(PostStates.preview)
    await message.answer("✅ پست متنی با موفقیت دریافت شد.")
    await _send_final_preview(message, state)


# ---------------------------------------------------------------------------
# STEP 1: رسانه (عکس، ویدیو، گیف، سند، آلبوم) - پشتیبانی کامل از فوروارد
# ---------------------------------------------------------------------------

@router.callback_query(PostStates.waiting_media, F.data == "media_none")
async def media_none(callback: CallbackQuery, state: FSMContext) -> None:
    await state.update_data(media_type=None, media_items=[])
    await state.set_state(PostStates.waiting_text)
    if isinstance(callback.message, Message):
        await callback.message.edit_reply_markup()
        await callback.message.answer(
            "📝 متن اصلی پست را ارسال کنید.\nاگر متن ندارد، روی «بدون متن» بزنید.",
            reply_markup=text_ask_kb(),
        )
    await callback.answer()


@router.message(~StateFilter(SettingsStates), F.media_group_id, F.photo | F.video | F.document)
async def handle_album_item(message: Message, state: FSMContext) -> None:
    gid = message.media_group_id
    if not gid or gid in _CANCELLED_ALBUMS:
        return

    if gid not in _ALBUM_BUFFERS:
        _ALBUM_BUFFERS[gid] = {
            "items": [],
            "caption": None,
            "is_forward": is_forwarded_message(message),
        }

    buf = _ALBUM_BUFFERS[gid]
    if message.photo:
        buf["items"].append({"type": "photo", "file_id": message.photo[-1].file_id})
    elif message.video:
        buf["items"].append({"type": "video", "file_id": message.video.file_id})
    elif message.document:
        buf["items"].append({"type": "document", "file_id": message.document.file_id})
    else:
        return

    raw_cap = get_message_html(message)
    if raw_cap and not buf["caption"]:
        buf["caption"] = raw_cap

    if is_forwarded_message(message):
        buf["is_forward"] = True

    if gid in _ALBUM_TASKS:
        _ALBUM_TASKS[gid].cancel()
    _ALBUM_TASKS[gid] = asyncio.create_task(_finalize_album(gid, message, state))


async def _finalize_album(gid: str, message: Message, state: FSMContext) -> None:
    try:
        await asyncio.sleep(1.2)
    except asyncio.CancelledError:
        return

    buf = _ALBUM_BUFFERS.pop(gid, None)
    _ALBUM_TASKS.pop(gid, None)
    if not buf or not buf["items"]:
        return

    items = buf["items"]
    caption = buf["caption"]
    current_state = await state.get_state()

    if caption:
        text, configs, proxies = extract_post_elements(caption)
        await state.update_data(
            media_type="group",
            media_items=items,
            text=text,
            configs=configs,
            proxies=proxies,
        )
        await state.set_state(PostStates.preview)
        await message.answer(f"✅ آلبوم شامل {len(items)} رسانه با موفقیت دریافت شد.")
        await _send_final_preview(message, state)
    else:
        await state.update_data(
            media_type="group",
            media_items=items,
            text=None,
            configs=[],
            proxies=[],
        )
        if current_state == PostStates.waiting_media:
            await message.answer(
                f"✅ آلبومی شامل {len(items)} رسانه دریافت شد.",
                reply_markup=media_confirm_kb(),
            )
        else:
            await state.set_state(PostStates.waiting_text)
            await message.answer(
                f"✅ آلبومی شامل {len(items)} رسانه دریافت شد.\n\n"
                "📝 لطفاً متن یا کپشن این آلبوم را ارسال کنید (یا روی «بدون متن» بزنید):",
                reply_markup=text_ask_kb(),
            )


@router.message(~StateFilter(SettingsStates), F.photo, ~F.media_group_id)
async def handle_photo(message: Message, state: FSMContext) -> None:
    current_state = await state.get_state()
    file_id = message.photo[-1].file_id
    caption = get_message_html(message)
    is_fwd = is_forwarded_message(message)

    if current_state == PostStates.waiting_text and not caption and not is_fwd:
        await handle_text_invalid(message)
        return

    if caption:
        text, configs, proxies = extract_post_elements(caption)
        await state.update_data(
            media_type="photo",
            media_items=[{"type": "photo", "file_id": file_id}],
            text=text,
            configs=configs,
            proxies=proxies,
        )
        if is_fwd or current_state is None:
            await state.set_state(PostStates.preview)
            await message.answer("✅ عکس همراه با کپشن دریافت شد.")
            await _send_final_preview(message, state)
        else:
            await state.set_state(PostStates.waiting_media)
            await message.answer("✅ عکس دریافت شد.", reply_markup=media_confirm_kb())
    else:
        await state.update_data(
            media_type="photo",
            media_items=[{"type": "photo", "file_id": file_id}],
            text=None,
            configs=[],
            proxies=[],
        )
        if current_state == PostStates.waiting_media:
            await message.answer("✅ عکس دریافت شد.", reply_markup=media_confirm_kb())
        else:
            await state.set_state(PostStates.waiting_text)
            await message.answer(
                "✅ عکس دریافت شد.\n\n"
                "📝 لطفاً متن اصلی پست را ارسال کنید (یا روی «بدون متن» بزنید):",
                reply_markup=text_ask_kb(),
            )


@router.message(~StateFilter(SettingsStates), F.video, ~F.media_group_id)
async def handle_video(message: Message, state: FSMContext) -> None:
    current_state = await state.get_state()
    file_id = message.video.file_id
    caption = get_message_html(message)
    is_fwd = is_forwarded_message(message)

    if current_state == PostStates.waiting_text and not caption and not is_fwd:
        await handle_text_invalid(message)
        return

    if caption:
        text, configs, proxies = extract_post_elements(caption)
        await state.update_data(
            media_type="video",
            media_items=[{"type": "video", "file_id": file_id}],
            text=text,
            configs=configs,
            proxies=proxies,
        )
        if is_fwd or current_state is None:
            await state.set_state(PostStates.preview)
            await message.answer("✅ ویدیو همراه با کپشن دریافت شد.")
            await _send_final_preview(message, state)
        else:
            await state.set_state(PostStates.waiting_media)
            await message.answer("✅ ویدیو دریافت شد.", reply_markup=media_confirm_kb())
    else:
        await state.update_data(
            media_type="video",
            media_items=[{"type": "video", "file_id": file_id}],
            text=None,
            configs=[],
            proxies=[],
        )
        if current_state == PostStates.waiting_media:
            await message.answer("✅ ویدیو دریافت شد.", reply_markup=media_confirm_kb())
        else:
            await state.set_state(PostStates.waiting_text)
            await message.answer(
                "✅ ویدیو دریافت شد.\n\n"
                "📝 لطفاً متن اصلی پست را ارسال کنید (یا روی «بدون متن» بزنید):",
                reply_markup=text_ask_kb(),
            )


@router.message(~StateFilter(SettingsStates), F.animation)
async def handle_animation(message: Message, state: FSMContext) -> None:
    current_state = await state.get_state()
    file_id = message.animation.file_id
    caption = get_message_html(message)
    is_fwd = is_forwarded_message(message)

    if current_state == PostStates.waiting_text and not caption and not is_fwd:
        await handle_text_invalid(message)
        return

    if caption:
        text, configs, proxies = extract_post_elements(caption)
        await state.update_data(
            media_type="animation",
            media_items=[{"type": "animation", "file_id": file_id}],
            text=text,
            configs=configs,
            proxies=proxies,
        )
        if is_fwd or current_state is None:
            await state.set_state(PostStates.preview)
            await message.answer("✅ گیف/انیمیشن همراه با کپشن دریافت شد.")
            await _send_final_preview(message, state)
        else:
            await state.set_state(PostStates.waiting_media)
            await message.answer("✅ گیف/انیمیشن دریافت شد.", reply_markup=media_confirm_kb())
    else:
        await state.update_data(
            media_type="animation",
            media_items=[{"type": "animation", "file_id": file_id}],
            text=None,
            configs=[],
            proxies=[],
        )
        if current_state == PostStates.waiting_media:
            await message.answer("✅ گیف/انیمیشن دریافت شد.", reply_markup=media_confirm_kb())
        else:
            await state.set_state(PostStates.waiting_text)
            await message.answer(
                "✅ گیف/انیمیشن دریافت شد.\n\n"
                "📝 لطفاً متن اصلی پست را ارسال کنید (یا روی «بدون متن» بزنید):",
                reply_markup=text_ask_kb(),
            )


@router.message(~StateFilter(SettingsStates), F.document, ~F.media_group_id)
async def handle_document(message: Message, state: FSMContext) -> None:
    current_state = await state.get_state()
    doc_name = message.document.file_name or "فایل"
    file_id = message.document.file_id
    caption = get_message_html(message)
    is_fwd = is_forwarded_message(message)

    if current_state == PostStates.waiting_text and not caption and not is_fwd:
        await handle_text_invalid(message)
        return

    if caption:
        text, configs, proxies = extract_post_elements(caption)
        await state.update_data(
            media_type="document",
            media_items=[{"type": "document", "file_id": file_id}],
            text=text,
            configs=configs,
            proxies=proxies,
        )
        if is_fwd or current_state is None:
            await state.set_state(PostStates.preview)
            await message.answer(f"✅ فایل «{doc_name}» همراه با کپشن دریافت شد.")
            await _send_final_preview(message, state)
        else:
            await state.set_state(PostStates.waiting_media)
            await message.answer(f"✅ فایل «{doc_name}» دریافت شد.", reply_markup=media_confirm_kb())
    else:
        await state.update_data(
            media_type="document",
            media_items=[{"type": "document", "file_id": file_id}],
            text=None,
            configs=[],
            proxies=[],
        )
        if current_state == PostStates.waiting_media:
            await message.answer(f"✅ فایل «{doc_name}» دریافت شد.", reply_markup=media_confirm_kb())
        else:
            await state.set_state(PostStates.waiting_text)
            await message.answer(
                f"✅ فایل «{doc_name}» دریافت شد.\n\n"
                "📝 لطفاً متن اصلی پست را ارسال کنید (یا روی «بدون متن» بزنید):",
                reply_markup=text_ask_kb(),
            )


@router.message(PostStates.waiting_media, F.text)
async def handle_text_in_waiting_media(message: Message, state: FSMContext) -> None:
    """در صورت ارسال متن در مرحله انتظار رسانه، پست به‌صورت بدون رسانه پردازش می‌شود."""
    content = message.html_text or message.text or ""
    text, configs, proxies = extract_post_elements(content)
    await state.update_data(
        media_type=None,
        media_items=[],
        text=text,
        configs=configs,
        proxies=proxies,
    )
    if is_forwarded_message(message) or configs or proxies:
        await state.set_state(PostStates.preview)
        await message.answer("✅ پست متنی با موفقیت دریافت شد.")
        await _send_final_preview(message, state)
    else:
        await state.set_state(PostStates.waiting_text)
        await _show_text_preview(message, state)


@router.message(PostStates.waiting_media)
async def handle_media_invalid(message: Message) -> None:
    await message.answer("⚠️ لطفاً یک عکس، ویدیو، گیف یا فایل/سند ارسال کنید یا روی «🚫 بدون رسانه» بزنید.")


@router.callback_query(F.data == "media_retry")
async def media_retry(callback: CallbackQuery, state: FSMContext) -> None:
    await state.update_data(media_type=None, media_items=[])
    if isinstance(callback.message, Message):
        await callback.message.edit_reply_markup()
        await _ask_media(callback.message, state)
    await callback.answer()


@router.callback_query(F.data == "media_confirm")
async def media_confirm(callback: CallbackQuery, state: FSMContext) -> None:
    data = await state.get_data()
    existing_text = data.get("text")
    await state.set_state(PostStates.waiting_text)
    if isinstance(callback.message, Message):
        await callback.message.edit_reply_markup()
        if existing_text:
            preview = format_text_to_html(existing_text)
            await callback.message.answer(
                f"متن دریافت‌شده از رسانه:\n\n{preview}",
                parse_mode="HTML",
                reply_markup=text_confirm_kb(),
            )
        else:
            await callback.message.answer(
                "📝 متن اصلی پست را ارسال کنید.\nاگر متن ندارد، روی «بدون متن» بزنید.",
                reply_markup=text_ask_kb(),
            )
    await callback.answer()



# ---------------------------------------------------------------------------
# STEP 2: متن اصلی
# ---------------------------------------------------------------------------

@router.callback_query(PostStates.waiting_text, F.data == "text_none")
async def text_none(callback: CallbackQuery, state: FSMContext) -> None:
    await state.update_data(text=None)
    if isinstance(callback.message, Message):
        await _show_text_preview(callback.message, state)
    await callback.answer()


@router.message(PostStates.waiting_text, F.text | F.caption)
async def handle_text(message: Message, state: FSMContext) -> None:
    content = get_message_html(message)
    await state.update_data(text=content)
    await _show_text_preview(message, state)


@router.message(PostStates.waiting_text)
async def handle_text_invalid(message: Message) -> None:
    await message.answer(
        "⚠️ لطفاً متن اصلی را به‌صورت پیام متنی ارسال کنید یا روی «🚫 بدون متن» بزنید.",
        reply_markup=text_ask_kb(),
    )


async def _show_text_preview(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    text = data.get("text")
    if text:
        preview = format_text_to_html(text)
        await message.answer(f"متن دریافت‌شده:\n\n{preview}", parse_mode="HTML", reply_markup=text_confirm_kb())
    else:
        await message.answer("(بدون متن)", reply_markup=text_confirm_kb())


@router.callback_query(F.data == "text_edit")
async def text_edit(callback: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(PostStates.waiting_text)
    if isinstance(callback.message, Message):
        await callback.message.answer("📝 متن جدید را ارسال کنید.", reply_markup=text_ask_kb())
    await callback.answer()


@router.callback_query(F.data == "text_back")
async def text_back(callback: CallbackQuery, state: FSMContext) -> None:
    if isinstance(callback.message, Message):
        await _ask_media(callback.message, state)
    await callback.answer()


@router.callback_query(F.data == "text_confirm")
async def text_confirm(callback: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(PostStates.waiting_config)
    if isinstance(callback.message, Message):
        await callback.message.answer(
            "🔑 کانفیگ‌های این پست را ارسال کنید (Vless، Vmess، Trojan و...).\n"
            "می‌توانید یک یا چند کانفیگ را هر کدام در یک خط ارسال کنید.\n"
            "کانفیگ‌ها به‌صورت خودکار در حالت کوت (Quote) و مونو (Mono) قرار می‌گیرند تا با یک کلیک کپی شوند.\n\n"
            "اگر کانفیگ ندارید، روی «🚫 بدون کانفیگ» بزنید.",
            reply_markup=config_ask_kb(),
        )
    await callback.answer()


# ---------------------------------------------------------------------------
# STEP 3: کانفیگ (Quote + Mono)
# ---------------------------------------------------------------------------

@router.callback_query(PostStates.waiting_config, F.data == "config_none")
async def config_none(callback: CallbackQuery, state: FSMContext) -> None:
    await state.update_data(configs=[])
    if isinstance(callback.message, Message):
        await _show_config_preview(callback.message, state)
    await callback.answer()


@router.message(PostStates.waiting_config, F.text | F.caption)
async def handle_config(message: Message, state: FSMContext) -> None:
    raw_text = message.text or message.caption or ""
    clean_lines = []
    for line in raw_text.splitlines():
        l = line.strip()
        if not l or l in ("```", "'''", "`"):
            continue
        if l.startswith("```") and l.endswith("```") and len(l) > 6:
            l = l[3:-3].strip()
        elif l.startswith("`") and l.endswith("`") and len(l) > 2:
            l = l[1:-1].strip()
        if l:
            clean_lines.append(l)
    await state.update_data(configs=clean_lines)
    await _show_config_preview(message, state)


@router.message(PostStates.waiting_config)
async def handle_config_invalid(message: Message) -> None:
    await message.answer(
        "⚠️ لطفاً کانفیگ‌ها را به‌صورت متن ارسال کنید یا روی «🚫 بدون کانفیگ» بزنید.",
        reply_markup=config_ask_kb(),
    )


async def _show_config_preview(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    configs = data.get("configs", [])
    if configs:
        block = build_config_block(configs)
        if len(block) > 4096:
            await message.answer(
                f"⚠️ طول لیست کانفیگ‌ها از حد مجاز تلگرام بیشتر است ({len(block)} کاراکتر). "
                "لطفاً تعداد کانفیگ‌ها را کمتر کنید.",
                reply_markup=config_confirm_kb(),
            )
        else:
            await message.answer(
                f"کانفیگ‌های دریافت‌شده (کوت و مونو شده):\n\n{block}",
                parse_mode="HTML",
                reply_markup=config_confirm_kb(),
            )
    else:
        await message.answer("بدون کانفیگ.", reply_markup=config_confirm_kb())


@router.callback_query(F.data == "config_edit")
async def config_edit(callback: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(PostStates.waiting_config)
    if isinstance(callback.message, Message):
        await callback.message.answer("🔑 کانفیگ‌های جدید را ارسال کنید.", reply_markup=config_ask_kb())
    await callback.answer()


@router.callback_query(F.data == "config_back")
async def config_back(callback: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(PostStates.waiting_text)
    if isinstance(callback.message, Message):
        await callback.message.answer(
            "📝 متن اصلی پست را ارسال کنید.\nاگر متن ندارد، روی «بدون متن» بزنید.",
            reply_markup=text_ask_kb(),
        )
    await callback.answer()


@router.callback_query(F.data == "config_confirm")
async def config_confirm(callback: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(PostStates.waiting_proxy)
    if isinstance(callback.message, Message):
        await callback.message.answer(
            "🌐 پروکسی‌های این پست را وارد کنید.\n"
            "می‌توانید لینک‌ها را فوروارد، کپی، یا به شکل زیر ارسال کنید:\n"
            "پروکسی | پروکسی | پروکسی\n\n"
            "اگر پروکسی ندارید، روی «بدون پروکسی» بزنید.",
            reply_markup=proxy_ask_kb(),
        )
    await callback.answer()


# ---------------------------------------------------------------------------
# STEP 4: پروکسی
# ---------------------------------------------------------------------------

@router.callback_query(PostStates.waiting_proxy, F.data == "proxy_none")
async def proxy_none(callback: CallbackQuery, state: FSMContext) -> None:
    await state.update_data(proxies=[])
    if isinstance(callback.message, Message):
        await _show_proxy_preview(callback.message, state)
    await callback.answer()


@router.message(PostStates.waiting_proxy, F.text | F.caption)
async def handle_proxy(message: Message, state: FSMContext) -> None:
    raw_content = get_message_html(message)
    lines = parse_proxies_to_html(raw_content)
    await state.update_data(proxies=lines)
    await _show_proxy_preview(message, state)


@router.message(PostStates.waiting_proxy)
async def handle_proxy_invalid(message: Message) -> None:
    await message.answer(
        "⚠️ لطفاً پروکسی‌ها را به‌صورت متن ارسال کنید یا روی «🚫 بدون پروکسی» بزنید.",
        reply_markup=proxy_ask_kb(),
    )


async def _show_proxy_preview(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    proxies = data.get("proxies", [])
    if proxies:
        block = build_proxy_block(proxies)
        if len(block) > 4096:
            await message.answer(
                f"⚠️ طول لیست پروکسی‌ها از حد مجاز تلگرام بیشتر است ({len(block)} کاراکتر). "
                "لطفاً تعداد پروکسی‌ها را کمتر کنید.",
                reply_markup=proxy_confirm_kb(),
            )
        else:
            await message.answer(block, parse_mode="HTML", reply_markup=proxy_confirm_kb())
    else:
        await message.answer("بدون پروکسی.", reply_markup=proxy_confirm_kb())


@router.callback_query(F.data == "proxy_edit")
async def proxy_edit(callback: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(PostStates.waiting_proxy)
    if isinstance(callback.message, Message):
        await callback.message.answer("🌐 پروکسی‌های جدید را ارسال کنید.", reply_markup=proxy_ask_kb())
    await callback.answer()


@router.callback_query(F.data == "proxy_back")
async def proxy_back(callback: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(PostStates.waiting_config)
    if isinstance(callback.message, Message):
        await callback.message.answer(
            "🔑 کانفیگ‌های این پست را ارسال کنید.\nاگر کانفیگ ندارد، روی «بدون کانفیگ» بزنید.",
            reply_markup=config_ask_kb(),
        )
    await callback.answer()


@router.callback_query(F.data == "proxy_confirm")
async def proxy_confirm(callback: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(PostStates.preview)
    if isinstance(callback.message, Message):
        await _send_final_preview(callback.message, state)
    await callback.answer()


# ---------------------------------------------------------------------------
# STEP 4: پیش‌نمایش نهایی و انتشار
# ---------------------------------------------------------------------------

def _build_media_group(media_items: list[dict], caption: str) -> list:
    media = []
    for i, item in enumerate(media_items):
        cap = caption if (i == 0 and caption) else None
        pm = "HTML" if cap else None
        if item["type"] == "photo":
            media.append(InputMediaPhoto(media=item["file_id"], caption=cap, parse_mode=pm))
        elif item["type"] == "video":
            media.append(InputMediaVideo(media=item["file_id"], caption=cap, parse_mode=pm))
        elif item["type"] == "document":
            media.append(InputMediaDocument(media=item["file_id"], caption=cap, parse_mode=pm))
    return media


async def _send_final_preview(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    footer = await get_setting("footer", None) or None
    caption = build_caption(data.get("text"), data.get("proxies", []), footer=footer, configs=data.get("configs", []))
    media_type = data.get("media_type")
    media_items = data.get("media_items", [])

    if not media_type and not caption:
        await message.answer(
            "⚠️ پست در حال حاضر کاملاً خالی است (بدون رسانه، متن، کانفیگ و پروکسی).\n"
            "لطفاً با استفاده از دکمه‌های زیر، حداقل متن، کانفیگ، پروکسی یا رسانه اضافه کنید.",
            reply_markup=preview_kb(),
        )
        return

    if caption_too_long(caption, has_media=media_type is not None):
        await message.answer(
            "⚠️ توجه: طول متن پست از محدودیت تلگرام بیشتر است "
            f"({len(caption)} کاراکتر). لطفاً متن، کانفیگ‌ها یا تعداد پروکسی‌ها را کاهش دهید."
        )

    await message.answer("📋 پیش‌نمایش نهایی پست:")

    if media_type == "photo":
        await message.answer_photo(media_items[0]["file_id"], caption=caption or None, parse_mode="HTML" if caption else None)
    elif media_type == "video":
        await message.answer_video(media_items[0]["file_id"], caption=caption or None, parse_mode="HTML" if caption else None)
    elif media_type == "animation":
        await message.answer_animation(media_items[0]["file_id"], caption=caption or None, parse_mode="HTML" if caption else None)
    elif media_type == "document":
        await message.answer_document(media_items[0]["file_id"], caption=caption or None, parse_mode="HTML" if caption else None)
    elif media_type == "group":
        await message.answer_media_group(_build_media_group(media_items, caption))
    else:
        await message.answer(caption or "(پست متنی بدون رسانه)", parse_mode="HTML" if caption else None)

    await message.answer("این پست آماده‌ی انتشار است. یکی از گزینه‌ها را انتخاب کنید:", reply_markup=preview_kb())


@router.callback_query(PostStates.preview, F.data == "edit_media")
async def edit_media(callback: CallbackQuery, state: FSMContext) -> None:
    await state.update_data(media_type=None, media_items=[])
    if isinstance(callback.message, Message):
        await _ask_media(callback.message, state)
    await callback.answer()


@router.callback_query(PostStates.preview, F.data == "edit_text")
async def edit_text_from_preview(callback: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(PostStates.waiting_text)
    if isinstance(callback.message, Message):
        await callback.message.answer("📝 متن جدید را ارسال کنید.", reply_markup=text_ask_kb())
    await callback.answer()


@router.callback_query(PostStates.preview, F.data == "edit_config")
async def edit_config_from_preview(callback: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(PostStates.waiting_config)
    if isinstance(callback.message, Message):
        await callback.message.answer("🔑 کانفیگ‌های جدید را ارسال کنید.", reply_markup=config_ask_kb())
    await callback.answer()


@router.callback_query(PostStates.preview, F.data == "edit_proxy")
async def edit_proxy_from_preview(callback: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(PostStates.waiting_proxy)
    if isinstance(callback.message, Message):
        await callback.message.answer("🌐 پروکسی‌های جدید را ارسال کنید.", reply_markup=proxy_ask_kb())
    await callback.answer()


@router.callback_query(PostStates.preview, F.data == "publish")
async def publish_post(callback: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    data = await state.get_data()
    channel_id = await get_setting("channel_id", DEFAULT_CHANNEL_ID)
    footer = await get_setting("footer", None) or None

    if not channel_id:
        if isinstance(callback.message, Message):
            await callback.message.answer(
                "⚠️ کانال مقصد تنظیم نشده است.\n"
                "با دستور زیر یا دکمه تنظیم کانال آن را مشخص کنید:\n"
                "/setchannel @your_channel"
            )
        await callback.answer()
        return

    raw_text_val = data.get("text")
    raw_configs_val = data.get("configs", [])
    proxies_val = data.get("proxies", [])

    # بررسی کلمات ممنوعه (در صورت فعال بودن)
    if await get_feature_flag("blacklist_enabled", True):
        bl_words = await get_blacklist_words()
        is_blocked, matched_word = check_blacklist(raw_text_val, raw_configs_val, bl_words)
        if is_blocked:
            await log_activity("post_reject", f"رد در انتشار دستی: کلمه ممنوعه «{matched_word}»")
            if isinstance(callback.message, Message):
                await callback.message.answer(
                    f"🚫 انتشار متوقف شد: کلمه ممنوعه «{matched_word}» در متن یا کانفیگ یافت شد."
                )
            await callback.answer()
            return

    # بررسی ساختار و حذف تکراری کانفیگ‌ها (در صورت فعال بودن)
    if raw_configs_val and await get_feature_flag("config_test_enabled", True):
        deduped = deduplicate_configs(raw_configs_val)
        valid_cfgs = [c for c in deduped if validate_config_structure(c)[0]]
        if not valid_cfgs:
            await log_activity("post_reject", "رد در انتشار دستی: هیچ کانفیگ با ساختار معتبر یافت نشد")
            if isinstance(callback.message, Message):
                await callback.message.answer("🚫 انتشار متوقف شد: ساختار کانفیگ‌ها نامعتبر یا ناقص است.")
            await callback.answer()
            return
        raw_configs_val = valid_cfgs

    # اعمال نام دلخواه پست و کانفیگ
    custom_name = await get_custom_post_name()
    old_names = await get_old_post_names()
    processed_text, processed_configs = apply_custom_post_name(
        raw_text_val, raw_configs_val, custom_name, old_names
    )

    media_type = data.get("media_type")
    media_items = data.get("media_items", [])
    has_media = media_type is not None

    caption, overflow_proxies_msg = fit_caption_for_telegram(
        text=processed_text,
        proxies=proxies_val,
        footer=footer,
        configs=processed_configs,
        has_media=has_media,
    )

    if not media_type and not caption:
        if isinstance(callback.message, Message):
            await callback.message.answer(
                "❌ پست خالی قابل انتشار نیست. لطفاً حداقل رسانه، متن، کانفیگ یا پروکسی اضافه کنید."
            )
        await callback.answer()
        return

    if caption_too_long(caption, has_media=has_media):
        if isinstance(callback.message, Message):
            await callback.message.answer(
                "❌ انتشار متوقف شد: طول متن پست از محدودیت مجاز تلگرام بیشتر است "
                f"({len(caption)} کاراکتر). لطفاً ابتدا متن، کانفیگ‌ها یا پروکسی‌ها را کوتاه‌تر کنید."
            )
        await callback.answer()
        return

    try:
        sent = None
        pm = "HTML" if caption else None

        if media_type == "photo":
            sent = await bot.send_photo(channel_id, media_items[0]["file_id"], caption=caption or None, parse_mode=pm)
        elif media_type == "video":
            sent = await bot.send_video(channel_id, media_items[0]["file_id"], caption=caption or None, parse_mode=pm)
        elif media_type == "animation":
            sent = await bot.send_animation(channel_id, media_items[0]["file_id"], caption=caption or None, parse_mode=pm)
        elif media_type == "document":
            sent = await bot.send_document(channel_id, media_items[0]["file_id"], caption=caption or None, parse_mode=pm)
        elif media_type == "group":
            sent_list = await bot.send_media_group(channel_id, _build_media_group(media_items, caption))
            sent = sent_list[0] if sent_list else None
        else:
            sent = await bot.send_message(channel_id, caption or "", parse_mode=pm)

        if overflow_proxies_msg:
            await bot.send_message(channel_id, overflow_proxies_msg, parse_mode="HTML")

        await log_post(
            admin_id=callback.from_user.id,
            channel_id=channel_id,
            channel_message_id=sent.message_id if sent else None,
            media_type=media_type,
            media_ref=media_items,
            post_text=processed_text,
            proxies=proxies_val,
            configs=processed_configs,
        )

        if isinstance(callback.message, Message):
            await callback.message.answer("✅ پست با موفقیت در کانال منتشر شد.", reply_markup=main_menu_kb())

    except Exception as exc:  # noqa: BLE001 - نمایش خطای واقعی تلگرام به ادمین مفید است
        if isinstance(callback.message, Message):
            await callback.message.answer(f"❌ خطا در انتشار پست:\n{exc}")

    await state.clear()
    cancel_all_albums()
    await callback.answer()


@router.callback_query(F.data == "cancel")
async def cancel_wizard(callback: CallbackQuery, state: FSMContext) -> None:
    cancel_all_albums()
    await state.clear()
    if isinstance(callback.message, Message):
        try:
            await callback.message.edit_reply_markup(reply_markup=None)
        except Exception:
            pass
        await callback.message.answer("❌ ساخت پست لغو شد.", reply_markup=main_menu_kb())
    await callback.answer()


@router.callback_query()
async def fallback_callback(callback: CallbackQuery, state: FSMContext) -> None:
    """پاسخ به دکمه‌های شیشه‌ای منقضی‌شده برای جلوگیری از لودینگ بی‌نهایت."""
    current_state = await state.get_state()
    if not current_state:
        await callback.answer("⚠️ این عملیات منقضی شده است. لطفاً از منوی اصلی شروع کنید.", show_alert=True)
        if isinstance(callback.message, Message):
            try:
                await callback.message.edit_reply_markup(reply_markup=None)
            except Exception:
                pass
    else:
        await callback.answer("⚠️ عملیات نامعتبر است.", show_alert=False)

