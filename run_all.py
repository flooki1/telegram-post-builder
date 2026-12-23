"""نقطه ورود سازگار با اجراهای قبلی؛ اکنون همه‌چیز در main.py یکپارچه شده است."""

import asyncio
import logging

from main import main as unified_main

logger = logging.getLogger("runner")


async def main() -> None:
    await unified_main()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("توقف توسط کاربر.")
