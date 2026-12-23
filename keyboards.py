# pyrefly: ignore [missing-import]
from aiogram.types import  InlineKeyboardButton, InlineKeyboardMarkup,KeyboardButton, ReplyKeyboardMarkup


def main_menu_kb() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="➕ ساخت پست")],
            [KeyboardButton(text="⚙️ حالت خودکار (Auto Mode)")],
            [
                KeyboardButton(text="✏️ تنظیم کپشن ثابت (Footer)"),
                KeyboardButton(text="📡 تنظیم کانال"),
            ],
        ],
        resize_keyboard=True,
    )


def auto_menu_kb(
    is_enabled: bool,
    interval: int,
    scheduler_state: str | None = None,
    proxy_count: int = 5,
) -> InlineKeyboardMarkup:
    state = scheduler_state or ("running" if is_enabled else "stopped")
    if state == "running":
        status_text = "🟢 در حال اجرا"
        sched_row = [
            InlineKeyboardButton(text="⏸ توقف موقت", callback_data="sched_pause"),
            InlineKeyboardButton(text="⏹ توقف کامل", callback_data="sched_stop"),
        ]
    elif state == "paused":
        status_text = "⏸ متوقف موقت"
        sched_row = [
            InlineKeyboardButton(text="▶️ ادامه فعالیت", callback_data="sched_start"),
            InlineKeyboardButton(text="⏹ توقف کامل", callback_data="sched_stop"),
        ]
    else:
        status_text = "🔴 خاموش"
        sched_row = [
            InlineKeyboardButton(text="▶️ شروع انتشار خودکار", callback_data="sched_start"),
        ]

    toggle_text = "🔴 خاموش کردن" if is_enabled else "🟢 روشن کردن"
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text=f"وضعیت: {status_text}", callback_data="auto_noop"),
                InlineKeyboardButton(text=toggle_text, callback_data="toggle_auto_mode"),
            ],
            sched_row,
            [
                InlineKeyboardButton(text="⚡️ دریافت فوری پست", callback_data="auto_fetch_now"),
                InlineKeyboardButton(text="🔄 همگام‌سازی و انتشار صف", callback_data="auto_sync_publish_now"),
            ],
            [
                InlineKeyboardButton(text=f"⏱ زمان‌بندی: {interval} دقیقه", callback_data="auto_change_interval"),
                InlineKeyboardButton(text=f"🌐 تعداد پروکسی: {proxy_count}", callback_data="auto_proxy_settings"),
            ],
            [
                InlineKeyboardButton(text="🎛 دکمه‌های ON/OFF قابلیت‌ها", callback_data="auto_feature_toggles"),
            ],
            [
                InlineKeyboardButton(text="🏷 نام پست و کانفیگ", callback_data="auto_name_settings"),
                InlineKeyboardButton(text="🚫 کلمات ممنوعه", callback_data="auto_blacklist_menu"),
            ],
            [
                InlineKeyboardButton(text="📥 صف انتشار", callback_data="auto_queue_view"),
                InlineKeyboardButton(text="📊 گزارش و خطاها", callback_data="auto_reports_view"),
            ],
            [
                InlineKeyboardButton(text="📋 کانال‌های پست منبع", callback_data="auto_list_post_channels"),
                InlineKeyboardButton(text="🔐 کانال‌های پروکسی منبع", callback_data="auto_list_proxy_channels"),
            ],
            [
                InlineKeyboardButton(text="🔑 کانال‌های کانفیگ منبع (مخزن)", callback_data="auto_list_config_channels"),
            ],
            [
                InlineKeyboardButton(text="🔙 بازگشت به منوی اصلی", callback_data="auto_cancel"),
            ],
        ]
    )


def interval_settings_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="⏱ 20 دقیقه", callback_data="set_interval_20"),
                InlineKeyboardButton(text="⏱ 30 دقیقه", callback_data="set_interval_30"),
            ],
            [
                InlineKeyboardButton(text="⏱ 1 ساعت (60 دقیقه)", callback_data="set_interval_60"),
                InlineKeyboardButton(text="⏱ 2 ساعت (120 دقیقه)", callback_data="set_interval_120"),
            ],
            [
                InlineKeyboardButton(text="✏️ زمان دلخواه (دقیقه)", callback_data="set_interval_custom"),
            ],
            [
                InlineKeyboardButton(text="🔙 بازگشت به مدیریت خودکار", callback_data="back_to_auto_menu"),
            ],
        ]
    )


def feature_toggles_kb(flags: dict[str, bool]) -> InlineKeyboardMarkup:
    items = [
        ("auto_mode", "انتشار خودکار"),
        ("auto_fetch_enabled", "دریافت خودکار پست"),
        ("require_media_enabled", "اجبار وجود مدیا (عکس/ویدیو)"),
        ("add_proxies_enabled", "اضافه کردن پروکسی"),
        ("auto_replace_config_enabled", "مخزن و درج کانفیگ جدید"),
        ("blacklist_enabled", "بررسی کلمات ممنوعه"),
        ("config_test_enabled", "تست کانفیگ"),
    ]
    rows = []
    for key, label in items:
        state_icon = "🟢 ON" if flags.get(key, False) else "🔴 OFF"
        rows.append([InlineKeyboardButton(text=f"{label}: {state_icon}", callback_data=f"ftoggle_{key}")])
    rows.append([InlineKeyboardButton(text="🔙 بازگشت به مدیریت خودکار", callback_data="back_to_auto_menu")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def proxy_settings_kb(proxy_count: int, shortage_mode: str) -> InlineKeyboardMarkup:
    mode_labels = {
        "available": "درج تعداد موجود",
        "reuse": "تکمیل با قبلی‌ها",
        "skip": "عدم درج در کمبود",
    }
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="5 پروکسی", callback_data="set_prx_cnt_5"),
                InlineKeyboardButton(text="10 پروکسی", callback_data="set_prx_cnt_10"),
            ],
            [
                InlineKeyboardButton(text="15 پروکسی", callback_data="set_prx_cnt_15"),
                InlineKeyboardButton(text="20 پروکسی", callback_data="set_prx_cnt_20"),
            ],
            [
                InlineKeyboardButton(text=f"✏️ تعداد دلخواه (فعلی: {proxy_count})", callback_data="set_prx_cnt_custom"),
            ],
            [
                InlineKeyboardButton(
                    text=f"⚙️ کمبود پروکسی: {mode_labels.get(shortage_mode, 'درج تعداد موجود')}",
                    callback_data="cycle_prx_shortage",
                ),
            ],
            [
                InlineKeyboardButton(text="🔙 بازگشت به مدیریت خودکار", callback_data="back_to_auto_menu"),
            ],
        ]
    )


def name_settings_kb(old_names: list[str]) -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(text="✏️ تنظیم نام دلخواه جدید", callback_data="set_custom_post_name")],
        [InlineKeyboardButton(text="🗑 حذف نام دلخواه", callback_data="clear_custom_post_name")],
        [InlineKeyboardButton(text="➕ افزودن نام قبلی جهت جایگزینی", callback_data="add_old_post_name")],
    ]
    for name in old_names[:10]:
        rows.append([InlineKeyboardButton(text=f"❌ حذف «{name}»", callback_data=f"del_old_name_{name[:40]}")])
    rows.append([InlineKeyboardButton(text="🔙 بازگشت به مدیریت خودکار", callback_data="back_to_auto_menu")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def blacklist_kb(words: list[str]) -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(text="➕ افزودن کلمه / عبارت ممنوعه", callback_data="add_blacklist_word")],
    ]
    row: list[InlineKeyboardButton] = []
    for w in words[:20]:
        row.append(InlineKeyboardButton(text=f"❌ {w}", callback_data=f"del_bl_{w[:40]}"))
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([InlineKeyboardButton(text="🔙 بازگشت به مدیریت خودکار", callback_data="back_to_auto_menu")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def queue_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🔄 همگام‌سازی جدیدترین کانفیگ‌ها", callback_data="auto_sync_now")],
            [InlineKeyboardButton(text="🚀 انتشار فوری پست آماده از صف", callback_data="auto_publish_queue_now")],
            [InlineKeyboardButton(text="🔙 بازگشت به مدیریت خودکار", callback_data="back_to_auto_menu")],
        ]
    )


def reports_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🔄 بروزرسانی گزارش", callback_data="auto_reports_view")],
            [InlineKeyboardButton(text="🔙 بازگشت به مدیریت خودکار", callback_data="back_to_auto_menu")],
        ]
    )


def channel_list_kb(channels: list[str], channel_type: str) -> InlineKeyboardMarkup:
    # channel_type: 'post' or 'proxy'
    buttons = []
    # دو به دو دکمه حذف برای هر کانال
    row = []
    for ch in channels:
        row.append(InlineKeyboardButton(text=f"❌ @{ch}", callback_data=f"del_ch_{channel_type}_{ch}"))
        if len(row) == 2:
            buttons.append(row)
            row = []
    if row:
        buttons.append(row)

    buttons.append([InlineKeyboardButton(text=f"➕ افزودن کانال به این لیست", callback_data=f"add_ch_{channel_type}")])
    buttons.append([InlineKeyboardButton(text="🔙 بازگشت به مدیریت خودکار", callback_data="back_to_auto_menu")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def back_to_auto_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🔙 بازگشت به مدیریت خودکار", callback_data="back_to_auto_menu")]
        ]
    )


def auto_post_review_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🔑 ➕ افزودن / تغییر کانفیگ (V2Ray)", callback_data="auto_cfg_edit")],
            [InlineKeyboardButton(text="✏️ ویرایش متن", callback_data="auto_txt_edit"), InlineKeyboardButton(text="✏️ ویرایش پروکسی", callback_data="auto_prx_edit")],
            [InlineKeyboardButton(text="🚀 انتشار در کانال", callback_data="auto_pub_confirm")],
            [InlineKeyboardButton(text="🗑 رد کردن این پست (Skip)", callback_data="auto_skip_post")],
        ]
    )



def footer_settings_kb(has_footer: bool = False) -> InlineKeyboardMarkup:
    buttons = []
    if has_footer:
        buttons.append([InlineKeyboardButton(text="🗑 حذف کپشن ثابت", callback_data="delete_footer")])
    buttons.append([InlineKeyboardButton(text="🔙 بازگشت به منوی اصلی", callback_data="cancel_footer")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def channel_settings_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🔙 بازگشت به منوی اصلی", callback_data="cancel_channel")]
        ]
    )


def media_ask_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🚫 بدون رسانه", callback_data="media_none")],
            [InlineKeyboardButton(text="❌ لغو", callback_data="cancel")],
        ]
    )


def media_confirm_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="✅ تأیید و ادامه", callback_data="media_confirm")],
            [InlineKeyboardButton(text="🔄 ارسال رسانه جدید", callback_data="media_retry")],
            [InlineKeyboardButton(text="❌ لغو", callback_data="cancel")],
        ]
    )


def text_ask_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🚫 بدون متن", callback_data="text_none")],
            [InlineKeyboardButton(text="❌ لغو", callback_data="cancel")],
        ]
    )


def text_confirm_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="✅ تأیید", callback_data="text_confirm")],
            [InlineKeyboardButton(text="✏️ ویرایش متن", callback_data="text_edit")],
            [InlineKeyboardButton(text="⬅️ مرحله قبل", callback_data="text_back")],
            [InlineKeyboardButton(text="❌ لغو", callback_data="cancel")],
        ]
    )


def config_ask_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🚫 بدون کانفیگ", callback_data="config_none")],
            [InlineKeyboardButton(text="⬅️ مرحله قبل", callback_data="config_back")],
            [InlineKeyboardButton(text="❌ لغو", callback_data="cancel")],
        ]
    )


def config_confirm_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="✅ تأیید", callback_data="config_confirm")],
            [InlineKeyboardButton(text="✏️ ویرایش کانفیگ", callback_data="config_edit")],
            [InlineKeyboardButton(text="⬅️ مرحله قبل", callback_data="config_back")],
            [InlineKeyboardButton(text="❌ لغو", callback_data="cancel")],
        ]
    )


def proxy_ask_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🚫 بدون پروکسی", callback_data="proxy_none")],
            [InlineKeyboardButton(text="⬅️ مرحله قبل", callback_data="proxy_back")],
            [InlineKeyboardButton(text="❌ لغو", callback_data="cancel")],
        ]
    )


def proxy_confirm_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="✅ تأیید", callback_data="proxy_confirm")],
            [InlineKeyboardButton(text="✏️ ویرایش پروکسی‌ها", callback_data="proxy_edit")],
            [InlineKeyboardButton(text="⬅️ مرحله قبل", callback_data="proxy_back")],
            [InlineKeyboardButton(text="❌ لغو", callback_data="cancel")],
        ]
    )


def preview_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🚀 انتشار در کانال", callback_data="publish")],
            [InlineKeyboardButton(text="🔄 تغییر رسانه", callback_data="edit_media")],
            [InlineKeyboardButton(text="✏️ ویرایش متن", callback_data="edit_text")],
            [InlineKeyboardButton(text="🔑 ویرایش کانفیگ", callback_data="edit_config")],
            [InlineKeyboardButton(text="✏️ ویرایش پروکسی‌ها", callback_data="edit_proxy")],
            [InlineKeyboardButton(text="❌ لغو", callback_data="cancel")],
        ]
    )
