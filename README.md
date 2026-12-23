# Telegram Post Builder Bot

![Python](https://img.shields.io/badge/Python-3.11+-3776AB?logo=python&logoColor=white)
![aiogram](https://img.shields.io/badge/aiogram-3.x-2CA5E0?logo=telegram&logoColor=white)
![SQLite](https://img.shields.io/badge/SQLite-aiosqlite-003B57?logo=sqlite&logoColor=white)
![License](https://img.shields.io/badge/License-MIT-green)
![Release](https://img.shields.io/badge/Release-v1.0.0-blue)

> **English Overview:** A modular Telegram admin bot for building, formatting, and publishing channel posts via a step-by-step wizard (Media → Text → Proxy/Config → Preview → Publish) plus an **Auto-Pilot mode** that monitors source channels, removes source ads/IDs, and prepares clean drafts. Built with `Python`, `aiogram`, `Telethon`, and `SQLite`.

---

ربات تلگرامی اختصاصی ادمین/مالک برای ساخت و انتشار سریع پست در یک کانال، با یک ویزارد مرحله‌به‌مرحله (رسانه → متن → پروکسی → پیش‌نمایش → انتشار).

## ویژگی‌ها

- ✅ **موتور هوشمند استخراج خودکار (Auto Mode):**
  - رصد خودکار کانال‌های هدف تلگرام و استخراج ۵ پست آخر هر کانال.
  - تحلیل هوشمند ری‌اکشن‌ها (Reactions) و انتخاب جذاب‌ترین و پرمخاطب‌ترین پست روز.
  - پاکسازی اتوماتیک آیدی‌ها، تبلیغات و لینک‌های کانال منبع.
  - استخراج خودکار جدیدترین پروکسی‌های تلگرام از کانال‌های معتبر و فرمت‌بندی مرتب.
  - ارسال پیش‌نویس کامل به پی‌وی ادمین‌ها هر ۱۵ دقیقه (یا بازه قابل تنظیم) همراه با دکمه‌های بررسی سریع.
  - امکان روشن/خاموش کردن، دریافت فوری پست (`Fetch Now`) و افزودن/حذف کانال‌های منبع از منوی ربات.
- ✅ **پشتیبانی حرفه‌ای از کانفیگ‌ها (V2Ray / Vless / Vmess / Trojan / SS):**
  - نمایش کانفیگ‌ها در قالب **کوت جمع‌شونده (Expandable Collapse Blockquote)**:
    `<blockquote expandable><code>...</code></blockquote>`
  - کپی سریع با یک لمس (Monospace Code).
- ✅ **ساخت دستی و مستقیم پست:** فوروارد پیام، ارسال عکس/ویدیو/آلبوم، متن، کانفیگ و پروکسی.
- ✅ محدود به ادمین‌های مشخص‌شده (بر اساس آیدی عددی تلگرام).
- ✅ پیش‌نمایش کامل پست پیش از انتشار نهایی با قابلیت ادیت هر بخش.
- ✅ جلوگیری از ارسال پست‌های تکراری با ثبت در دیتابیس `processed_posts`.
- ✅ ثبت لاگ پست‌های منتشرشده در SQLite.
- ✅ تنظیم کانال مقصد از داخل تلگرام با دکمه و دستور `/setchannel`.


## پیش‌نیازها

- Python 3.11+
- یک ربات تلگرام ساخته‌شده با [@BotFather](https://t.me/BotFather)
- ربات باید به‌عنوان **ادمین** با دسترسی ارسال پیام در کانال مقصد اضافه شده باشد

## نصب

```bash
cd telegram_post_builder
python3 -m venv venv
source venv/bin/activate       # ویندوز: venv\Scripts\activate
pip install -r requirements.txt
```

سپس فایل تنظیمات را بسازید:

```bash
cp .env.example .env
```

و مقادیر زیر را در `.env` پر کنید:

| متغیر | توضیح |
|---|---|
| `BOT_TOKEN` | توکن ربات از BotFather |
| `ADMIN_IDS` | آیدی عددی تلگرام ادمین‌های مجاز، با کاما جدا شده |
| `CHANNEL_ID` | (اختیاری) یوزرنیم یا آیدی عددی کانال مقصد |
| `DB_PATH` | (اختیاری) مسیر فایل دیتابیس SQLite |

> آیدی عددی خودتان را می‌توانید از ربات‌هایی مثل `@userinfobot` بگیرید.

## اجرا

```bash
python main.py
```

## دستورات ربات

| دستور / دکمه | کاربرد |
|---|---|
| `/start` | نمایش منوی اصلی |
| `⚙️ حالت خودکار (Auto Mode)` یا `/auto` | ورود به منوی مدیریت حالت خودکار |
| `➕ ساخت پست` | شروع ویزارد ساخت دستی پست |
| `✏️ تنظیم کپشن ثابت (Footer)` یا `/setfooter` | تنظیم متن ثابت یا امضای انتهای پست‌ها |
| `📡 تنظیم کانال` یا `/setchannel` | تنظیم یا تغییر کانال مقصد |
| `/cancel` | لغو عملیات جاری در هر مرحله |
| `/status` | نمایش وضعیت کانال، فوتر و تعداد ادمین‌ها |

## ساختار پروژه

```
telegram_post_builder/
├── main.py              # نقطه‌ی ورود و راه‌اندازی polling و تسک زمان‌بندی
├── crawler.py           # استخراج هوشمند پست‌ها، ری‌اکشن‌ها و پروکسی‌ها
├── config.py            # خواندن تنظیمات از .env
├── database.py          # لایه‌ی SQLite (aiosqlite) و جداول پست‌ها و کانال‌ها
├── states.py            # State های FSM
├── keyboards.py         # کیبوردهای منوی اصلی، حالت خودکار و ویزارد
├── utils.py             # قالب‌بندی HTML، کانفیگ جمع‌شونده و پاکسازی تبلیغات
├── handlers/
│   ├── common.py        # /start، /cancel، /setchannel، فیلتر ادمین
│   ├── post_builder.py  # ویزارد کامل ساخت پست دستی
│   └── auto_pilot.py    # مدیریت حالت خودکار و انتشار پیش‌نویس‌های اسکرپ‌شده
├── test_core.py         # تست‌های واحد
├── test_flow.py         # تست‌های سناریو و جریان ربات
├── requirements.txt
└── .env.example
```


---

## 🤝 همکاری و ارتباط

برای گزارش مشکل، پیشنهاد بهبود، ویرایش یا همکاری در این پروژه می‌توانید از طریق تلگرام در ارتباط باشید:

- تلگرام: [@Its_invincible1](https://t.me/Its_invincible1)

## 📄 لایسنس

این پروژه تحت لایسنس [MIT](LICENSE) منتشر شده است — Copyright (c) 2026 alij.
