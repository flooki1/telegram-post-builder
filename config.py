import os
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

BOT_TOKEN: str = os.getenv("BOT_TOKEN", "")


def _parse_admin_ids(raw: str) -> set[int]:
    ids: set[int] = set()
    for part in raw.split(","):
        part = part.strip()
        if part.isdigit():
            ids.add(int(part))
    return ids


# آیدی عددی ادمین‌های مجاز (با کاما جدا شده در .env)
ADMIN_IDS: set[int] = _parse_admin_ids(os.getenv("ADMIN_IDS", ""))

# کانال پیش‌فرض؛ اگر خالی باشد باید با دستور /setchannel تنظیم شود
DEFAULT_CHANNEL_ID: str = os.getenv("CHANNEL_ID", "")

DB_PATH: str = os.getenv("DB_PATH", "post_builder.db")

# پروکسی در صورت نیاز به دور زدن فیلترینگ تلگرام (مانند http://127.0.0.1:10809 یا socks5://127.0.0.1:10808)
TELEGRAM_PROXY: str = os.getenv("TELEGRAM_PROXY", "")

# تنظیمات یوزربات (Telethon)
API_ID: int = int(os.getenv("TELEGRAM_API_ID", "0")) if os.getenv("TELEGRAM_API_ID", "").strip().isdigit() else 0
API_HASH: str = os.getenv("TELEGRAM_API_HASH", "").strip()
BOT_USERNAME: str = os.getenv("BOT_USERNAME", "").strip()
USERBOT_SESSION: str = os.getenv("USERBOT_SESSION", "userbot").strip()

