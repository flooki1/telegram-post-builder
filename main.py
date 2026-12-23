import asyncio
import logging
import sys

# تنظیم خروجی کنسول روی UTF-8 برای ویندوز
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8")

from aiogram import Bot, Dispatcher
from aiogram.fsm.storage.memory import MemoryStorage

from config import ADMIN_IDS, API_HASH, API_ID, BOT_TOKEN
from crawler import close_http_session
from database import close_db, init_db
from handlers import auto_pilot, common, post_builder

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
logger = logging.getLogger(__name__)


async def main() -> None:
    if not BOT_TOKEN:
        raise RuntimeError(
            "BOT_TOKEN تنظیم نشده است. فایل .env را با توکن ربات خود پر کنید."
        )
    if not ADMIN_IDS:
        logger.warning(
            "ADMIN_IDS خالی است! هیچ‌کس (حتی شما) نمی‌تواند از ربات استفاده کند "
            "تا آیدی عددی خود را در .env قرار دهید."
        )

    await init_db()

    bot = Bot(token=BOT_TOKEN)
    dp = Dispatcher(storage=MemoryStorage())

    # ترتیب ثبت روترها:
    # ۱. مدیریت حالت خودکار (Auto Mode و زمان‌بندی)
    # ۲. ویزارد ساخت پست (هندلرهای دارای State و دکمه ساخت پست)
    # ۳. دستورات عمومی ادمین (/start, /setchannel, /status و هندلر پیش‌فرض ادمین)
    # ۴. روتر محافظ (رد دسترسی کاربران غیرادمین)
    dp.include_router(auto_pilot.router)
    dp.include_router(post_builder.router)
    dp.include_router(common.router)
    dp.include_router(common.guard_router)

    # راه‌اندازی تسک پس‌زمینه زمان‌بندی خودکار
    scheduler_task = asyncio.create_task(auto_pilot.auto_scheduler_task(bot))

    # راه‌اندازی هم‌زمان یوزربات (در صورت تنظیم بودن API_ID و API_HASH)
    userbot_task: asyncio.Task | None = None
    if API_ID and API_HASH:
        async def _start_userbot() -> None:
            try:
                from userbot import main as userbot_main
                await userbot_main(enable_scheduler=False)
            except asyncio.CancelledError:
                pass
            except Exception as exc:
                logger.error("خطا در اجرای یوزربات (ربات به کار خود ادامه می‌دهد): %s", exc)

        logger.info("در حال راه‌اندازی یوزربات Telethon در کنار ربات اصلی...")
        userbot_task = asyncio.create_task(_start_userbot())
    else:
        logger.warning("TELEGRAM_API_ID یا TELEGRAM_API_HASH تنظیم نشده؛ فقط ربات اصلی اجرا می‌شود.")

    await bot.delete_webhook(drop_pending_updates=True)
    logger.info("ربات در حال اجراست (polling)...")
    try:
        await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
    finally:
        scheduler_task.cancel()
        if userbot_task:
            userbot_task.cancel()
        await bot.session.close()
        await close_http_session()
        await close_db()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("توقف توسط کاربر.")
