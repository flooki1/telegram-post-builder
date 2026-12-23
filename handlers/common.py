from aiogram import F, Router
from aiogram.filters import Command, CommandObject, Filter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from config import ADMIN_IDS, DEFAULT_CHANNEL_ID
from database import get_setting, set_setting
from keyboards import channel_settings_kb, footer_settings_kb, main_menu_kb
from states import SettingsStates
from utils import format_footer_to_html, format_text_to_html

router = Router(name="common")


class IsAdmin(Filter):
    """فقط ادمین‌های تعریف‌شده در .env اجازه‌ی استفاده دارند."""

    async def __call__(self, event: Message | CallbackQuery) -> bool:
        user = event.from_user
        return bool(user) and user.id in ADMIN_IDS


router.message.filter(IsAdmin())
router.callback_query.filter(IsAdmin())


@router.message(Command("start"))
async def cmd_start(message: Message, state: FSMContext) -> None:
    await state.clear()
    await message.answer(
        "سلام 👋\n"
        "به ربات ساخت پست خوش آمدید.\n\n"
        "از دکمه‌های زیر برای مدیریت ربات استفاده کنید:\n"
        "• ➕ <b>ساخت پست:</b> شروع فرآیند ساخت و انتشار پست جدید\n"
        "• ✏️ <b>تنظیم کپشن ثابت:</b> امضا و متن ثابت انتهای پست‌ها (Footer)\n"
        "• 📡 <b>تنظیم کانال:</b> تعیین کانال مقصد برای ارسال پست‌ها\n\n"
        "دستورات سریع:\n"
        "• /cancel — لغو عملیات جاری\n"
        "• /status — وضعیت فعلی کانال و فوتر",
        parse_mode="HTML",
        reply_markup=main_menu_kb(),
    )


@router.message(Command("cancel"))
async def cmd_cancel(message: Message, state: FSMContext) -> None:
    from handlers.post_builder import cancel_all_albums

    cancel_all_albums()
    await state.clear()
    await message.answer("عملیات لغو شد.", reply_markup=main_menu_kb())


@router.message(Command("status"))
async def cmd_status(message: Message) -> None:
    channel = await get_setting("channel_id", DEFAULT_CHANNEL_ID or "❕ تنظیم نشده")
    footer = await get_setting("footer", None)
    if footer:
        footer_preview = format_footer_to_html(footer)
        footer_display = f"\n\n✏️ <b>Footer ثابت (هر خط کوت):</b>\n{footer_preview}"
    else:
        footer_display = "\n\n✏️ <b>Footer ثابت:</b> ❕ تنظیم نشده"
    await message.answer(
        f"📡 <b>کانال مقصد:</b> {channel}\n"
        f"👮 <b>تعداد ادمین‌های مجاز:</b> {len(ADMIN_IDS)}"
        f"{footer_display}",
        parse_mode="HTML",
    )


# ---------------------------------------------------------------------------
# تنظیم کپشن ثابت (Footer) - کاملاً دکمه‌ای با پشتیبانی از Quote / فوروارد / متن
# ---------------------------------------------------------------------------


@router.message(F.text == "✏️ تنظیم کپشن ثابت (Footer)")
@router.message(Command("setfooter"))
async def start_set_footer(message: Message, state: FSMContext, command: CommandObject | None = None) -> None:
    # اگر دستور به صورت مستقیم با آرگومان فرستاده شده باشد: /setfooter متن
    if command and command.args:
        arg_text = command.args.strip()
        if arg_text == "-":
            await set_setting("footer", "")
            await state.clear()
            await message.answer("✅ کپشن ثابت حذف شد.", reply_markup=main_menu_kb())
            return
        final_footer = format_footer_to_html(arg_text)
        await set_setting("footer", final_footer)
        await state.clear()
        await message.answer(
            f"✅ <b>کپشن ثابت با موفقیت ذخیره شد:</b>\n\n{final_footer}",
            parse_mode="HTML",
            reply_markup=main_menu_kb(),
        )
        return

    current = await get_setting("footer", None)
    await state.set_state(SettingsStates.waiting_footer)

    if current:
        preview = format_footer_to_html(current)
        msg_text = (
            "✏️ <b>تنظیم کپشن ثابت (Footer)</b>\n\n"
            f"<b>کپشن فعلی شما (هر خط در کوت):</b>\n\n{preview}\n\n"
            "━━━━━━━━━━━━━━\n"
            "👇 <b>لطفاً متن جدید کپشن ثابت را ارسال کنید:</b>\n"
            "• متن شما به طور خودکار <b>هر خط در یک کوت (Quote)</b> قرار می‌گیرد.\n"
            "• تمامی هایپرلینک‌ها، لینک‌های تلگرام و مارک‌داون <code>[عنوان](لینک)</code> به صورت کامل حفظ می‌شوند.\n"
            "• می‌توانید پیامی را فوروارد یا ریپلای کنید.\n"
            "• برای حذف کپشن، روی «🗑 حذف کپشن ثابت» بزنید."
        )
    else:
        msg_text = (
            "✏️ <b>تنظیم کپشن ثابت (Footer)</b>\n\n"
            "❕ در حال حاضر کپشن ثابتی تنظیم نشده است.\n\n"
            "👇 <b>لطفاً متن کپشن ثابت را ارسال کنید:</b>\n"
            "• این متن به انتهای تمام پست‌ها اضافه خواهد شد.\n"
            "• هر خط به صورت خودکار در یک <b>کوت (Quote)</b> قرار می‌گیرد.\n"
            "• از هایپرلینک‌ها و لینک‌های مارک‌داون پشتیبانی می‌شود."
        )

    await message.answer(
        msg_text,
        parse_mode="HTML",
        reply_markup=footer_settings_kb(has_footer=bool(current)),
    )


@router.message(SettingsStates.waiting_footer, F.text | F.caption)
async def handle_save_footer(message: Message, state: FSMContext) -> None:
    # دریافت محتوای HTML تلگرام (شامل هایپرلینک‌ها، متن و ساختار)
    raw_content = message.html_text or message.text or message.caption or ""
    final_footer = format_footer_to_html(raw_content)

    await set_setting("footer", final_footer)
    await state.clear()

    await message.answer(
        f"✅ <b>کپشن ثابت با موفقیت ذخیره شد:</b>\n\n{final_footer}\n\n"
        "از این پس این متن با فرمت کوت خط‌به‌خط به انتهای تمامی پست‌ها اضافه می‌شود.",
        parse_mode="HTML",
        reply_markup=main_menu_kb(),
    )


@router.callback_query(F.data == "delete_footer")
async def delete_footer_callback(callback: CallbackQuery, state: FSMContext) -> None:
    await set_setting("footer", "")
    await state.clear()
    if isinstance(callback.message, Message):
        await callback.message.edit_reply_markup()
        await callback.message.answer("✅ کپشن ثابت با موفقیت حذف شد.", reply_markup=main_menu_kb())
    await callback.answer()


@router.callback_query(F.data == "cancel_footer")
async def cancel_footer_callback(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    if isinstance(callback.message, Message):
        await callback.message.edit_reply_markup()
        await callback.message.answer("عملیات لغو شد.", reply_markup=main_menu_kb())
    await callback.answer()


# ---------------------------------------------------------------------------
# تنظیم کانال - کاملاً دکمه‌ای
# ---------------------------------------------------------------------------


@router.message(F.text == "📡 تنظیم کانال")
@router.message(Command("setchannel"))
async def start_set_channel(message: Message, state: FSMContext, command: CommandObject | None = None) -> None:
    if command and command.args:
        channel = command.args.strip()
        await set_setting("channel_id", channel)
        await state.clear()
        await message.answer(
            f"✅ کانال مقصد تنظیم شد:\n<b>{channel}</b>",
            parse_mode="HTML",
            reply_markup=main_menu_kb(),
        )
        return

    current = await get_setting("channel_id", DEFAULT_CHANNEL_ID or "❕ هنوز تنظیم نشده")
    await state.set_state(SettingsStates.waiting_channel)
    await message.answer(
        f"📡 <b>تنظیم کانال مقصد</b>\n\n"
        f"کانال فعلی: <b>{current}</b>\n\n"
        "لطفاً آیدی کانال مقصد را ارسال کنید:\n"
        "• آیدی عمومی: <code>@your_channel</code>\n"
        "• یا آیدی عددی: <code>-1001234567890</code>\n\n"
        "<i>نکته: ربات باید در کانال عضو و ادمین باشد (دسترسی ارسال پیام).</i>",
        parse_mode="HTML",
        reply_markup=channel_settings_kb(),
    )


@router.message(SettingsStates.waiting_channel, F.text)
async def handle_save_channel(message: Message, state: FSMContext) -> None:
    channel = message.text.strip()
    await set_setting("channel_id", channel)
    await state.clear()
    await message.answer(
        f"✅ کانال مقصد با موفقیت تنظیم شد:\n<b>{channel}</b>",
        parse_mode="HTML",
        reply_markup=main_menu_kb(),
    )


@router.callback_query(F.data == "cancel_channel")
async def cancel_channel_callback(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    if isinstance(callback.message, Message):
        await callback.message.edit_reply_markup()
        await callback.message.answer("عملیات لغو شد.", reply_markup=main_menu_kb())
    await callback.answer()


@router.message()
async def cmd_unknown(message: Message) -> None:
    await message.answer(
        "دستور نامشخص است.\n"
        "از دکمه‌های زیر برای انتخاب عملیات مورد نظر استفاده کنید.",
        reply_markup=main_menu_kb(),
    )


# ---------------------------------------------------------------------------
# روتر محافظ: فقط کاربران غیرمجاز را رد می‌کند.
# باید همیشه آخرین روتر ثبت‌شده در main.py باشد.
# ---------------------------------------------------------------------------
guard_router = Router(name="guard")
guard_router.message.filter(~IsAdmin())
guard_router.callback_query.filter(~IsAdmin())


@guard_router.message()
async def deny_access(message: Message) -> None:
    await message.answer("⛔️ شما اجازه‌ی استفاده از این ربات را ندارید.")


@guard_router.callback_query()
async def deny_access_cb(callback: CallbackQuery) -> None:
    await callback.answer("⛔️ دسترسی ندارید.", show_alert=True)
