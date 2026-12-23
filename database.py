import asyncio
import json
import re
from datetime import datetime, timezone

import aiosqlite

import config

# سازگاری با تست‌ها و ماژول‌هایی که DB_PATH را مستقیماً ایمپورت یا تغییر می‌دهند
DB_PATH: str = config.DB_PATH

_DB_CONN: aiosqlite.Connection | None = None
_DB_CONN_PATH: str | None = None
_DB_LOCK = asyncio.Lock()

_CREATE_SETTINGS = """
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT
)
"""

_CREATE_POSTS = """
CREATE TABLE IF NOT EXISTS posts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    admin_id INTEGER NOT NULL,
    channel_id TEXT,
    channel_message_id INTEGER,
    media_type TEXT,
    media_ref TEXT,
    post_text TEXT,
    proxies TEXT,
    created_at TEXT
)
"""

_CREATE_PROCESSED_POSTS = """
CREATE TABLE IF NOT EXISTS processed_posts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    post_identifier TEXT UNIQUE,
    created_at TEXT
)
"""

_CREATE_USED_PROXIES = """
CREATE TABLE IF NOT EXISTS used_proxies (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    proxy_url TEXT UNIQUE,
    created_at TEXT
)
"""

_CREATE_BLACKLIST = """
CREATE TABLE IF NOT EXISTS blacklist_words (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    word TEXT UNIQUE NOT NULL,
    created_at TEXT
)
"""

_CREATE_SOURCE_STATES = """
CREATE TABLE IF NOT EXISTS source_states (
    channel TEXT PRIMARY KEY,
    last_post_id TEXT,
    last_message_num INTEGER DEFAULT 0,
    last_content_hash TEXT,
    updated_at TEXT
)
"""

_CREATE_POST_QUEUE = """
CREATE TABLE IF NOT EXISTS post_queue (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_channel TEXT,
    post_id TEXT UNIQUE,
    content_hash TEXT,
    raw_text TEXT,
    clean_text TEXT,
    configs TEXT,
    proxies TEXT,
    media_type TEXT,
    media_url TEXT,
    status TEXT NOT NULL DEFAULT 'pending',
    reject_reason TEXT,
    error_message TEXT,
    blacklist_version INTEGER DEFAULT 0,
    created_at TEXT,
    updated_at TEXT,
    published_at TEXT
)
"""

_CREATE_ACTIVITY_LOGS = """
CREATE TABLE IF NOT EXISTS activity_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_type TEXT NOT NULL,
    source TEXT,
    message TEXT,
    count INTEGER DEFAULT 0,
    created_at TEXT
)
"""

_CREATE_CONFIG_POOL = """
CREATE TABLE IF NOT EXISTS config_pool (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    config_key TEXT UNIQUE NOT NULL,
    config_text TEXT NOT NULL,
    source_channel TEXT,
    source_post_id TEXT,
    is_alive INTEGER DEFAULT 1,
    last_checked_at TEXT,
    used_count INTEGER DEFAULT 0,
    last_used_at TEXT,
    created_at TEXT
)
"""

DEFAULT_POST_CHANNELS = [
    "example_post_channel_1",
    "example_post_channel_2",
]

DEFAULT_PROXY_CHANNELS = [
    "example_proxy_channel_1",
    "example_proxy_channel_2",
]

DEFAULT_CONFIG_CHANNELS: list[str] = []


async def _get_db() -> aiosqlite.Connection:
    """دریافت اتصال یکتای دیتابیس با تنظیمات کم‌مصرف حافظه (بدون ساخت ترد در هر کوئری)."""
    global _DB_CONN, _DB_CONN_PATH
    async with _DB_LOCK:
        target_path = DB_PATH
        if _DB_CONN is not None and _DB_CONN_PATH == target_path:
            return _DB_CONN
        if _DB_CONN is not None:
            try:
                await _DB_CONN.close()
            except Exception:
                pass
            _DB_CONN = None

        conn = await aiosqlite.connect(target_path)
        await conn.execute("PRAGMA journal_mode=WAL")
        await conn.execute("PRAGMA synchronous=NORMAL")
        await conn.execute("PRAGMA cache_size=-1024")  # حداکثر 1MB کش صفحه در رم
        await conn.execute("PRAGMA mmap_size=0")       # جلوگیری از map شدن فایل در RSS
        await conn.execute("PRAGMA temp_store=FILE")
        _DB_CONN = conn
        _DB_CONN_PATH = target_path
        return conn


async def close_db() -> None:
    """بستن تمیز اتصال دیتابیس هنگام توقف برنامه."""
    global _DB_CONN, _DB_CONN_PATH
    async with _DB_LOCK:
        if _DB_CONN is not None:
            try:
                await _DB_CONN.close()
            except Exception:
                pass
            _DB_CONN = None
            _DB_CONN_PATH = None


async def init_db() -> None:
    db = await _get_db()
    await db.execute(_CREATE_SETTINGS)
    await db.execute(_CREATE_POSTS)
    await db.execute(_CREATE_PROCESSED_POSTS)
    await db.execute(_CREATE_USED_PROXIES)
    await db.execute(_CREATE_BLACKLIST)
    await db.execute(_CREATE_SOURCE_STATES)
    await db.execute(_CREATE_POST_QUEUE)
    await db.execute(_CREATE_ACTIVITY_LOGS)
    await db.execute(_CREATE_CONFIG_POOL)
    try:
        await db.execute("ALTER TABLE posts ADD COLUMN configs TEXT")
    except Exception:
        pass
    await db.commit()


async def get_setting(key: str, default: str | None = None) -> str | None:
    db = await _get_db()
    cursor = await db.execute("SELECT value FROM settings WHERE key = ?", (key,))
    row = await cursor.fetchone()
    return row[0] if row else default


async def set_setting(key: str, value: str) -> None:
    db = await _get_db()
    await db.execute(
        "INSERT INTO settings (key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )
    await db.commit()


async def is_auto_mode_enabled() -> bool:
    val = await get_setting("auto_mode", "0")
    return val in ("1", "true", "True", "on")


async def set_auto_mode(enabled: bool) -> None:
    await set_setting("auto_mode", "1" if enabled else "0")


async def get_auto_interval() -> int:
    val = await get_setting("auto_interval", "15")
    try:
        return max(1, int(val))
    except ValueError:
        return 15


async def set_auto_interval(minutes: int) -> None:
    await set_setting("auto_interval", str(max(1, minutes)))


async def get_post_channels() -> list[str]:
    raw = await get_setting("post_channels", None)
    if not raw:
        return list(DEFAULT_POST_CHANNELS)
    try:
        data = json.loads(raw)
        return list(data) if isinstance(data, list) else list(DEFAULT_POST_CHANNELS)
    except Exception:
        return list(DEFAULT_POST_CHANNELS)


async def set_post_channels(channels: list[str]) -> None:
    await set_setting("post_channels", json.dumps(channels, ensure_ascii=False))


async def add_post_channel(channel: str) -> bool:
    channels = await get_post_channels()
    clean = channel.strip().lstrip("@").split("/")[-1].strip()
    if not clean or clean in channels:
        return False
    channels.append(clean)
    await set_post_channels(channels)
    return True


async def remove_post_channel(channel: str) -> bool:
    channels = await get_post_channels()
    clean = channel.strip().lstrip("@").split("/")[-1].strip()
    if clean in channels:
        channels.remove(clean)
        await set_post_channels(channels)
        return True
    return False


async def get_proxy_channels() -> list[str]:
    raw = await get_setting("proxy_channels", None)
    if not raw:
        return list(DEFAULT_PROXY_CHANNELS)
    try:
        data = json.loads(raw)
        return list(data) if isinstance(data, list) else list(DEFAULT_PROXY_CHANNELS)
    except Exception:
        return list(DEFAULT_PROXY_CHANNELS)


async def set_proxy_channels(channels: list[str]) -> None:
    await set_setting("proxy_channels", json.dumps(channels, ensure_ascii=False))


async def add_proxy_channel(channel: str) -> bool:
    channels = await get_proxy_channels()
    clean = channel.strip().lstrip("@").split("/")[-1].strip()
    if not clean or clean in channels:
        return False
    channels.append(clean)
    await set_proxy_channels(channels)
    return True


async def remove_proxy_channel(channel: str) -> bool:
    channels = await get_proxy_channels()
    clean = channel.strip().lstrip("@").split("/")[-1].strip()
    if clean in channels:
        channels.remove(clean)
        await set_proxy_channels(channels)
        return True
    return False


async def get_config_channels() -> list[str]:
    """لیست جداگانه کانال‌های منبع کانفیگ (مستقل از کانال‌های پست و پروکسی)."""
    raw = await get_setting("config_channels", None)
    if not raw:
        return list(DEFAULT_CONFIG_CHANNELS)
    try:
        data = json.loads(raw)
        return list(data) if isinstance(data, list) else list(DEFAULT_CONFIG_CHANNELS)
    except Exception:
        return list(DEFAULT_CONFIG_CHANNELS)


async def set_config_channels(channels: list[str]) -> None:
    await set_setting("config_channels", json.dumps(channels, ensure_ascii=False))


async def add_config_channel(channel: str) -> bool:
    channels = await get_config_channels()
    clean = channel.strip().lstrip("@").split("/")[-1].strip()
    if not clean or clean in channels:
        return False
    channels.append(clean)
    await set_config_channels(channels)
    return True


async def remove_config_channel(channel: str) -> bool:
    channels = await get_config_channels()
    clean = channel.strip().lstrip("@").split("/")[-1].strip()
    if clean in channels:
        channels.remove(clean)
        await set_config_channels(channels)
        return True
    return False


async def is_post_processed(post_identifier: str) -> bool:
    db = await _get_db()
    cursor = await db.execute(
        "SELECT 1 FROM processed_posts WHERE post_identifier = ?",
        (post_identifier,),
    )
    row = await cursor.fetchone()
    return bool(row)


async def mark_post_processed(post_identifier: str) -> None:
    db = await _get_db()
    await db.execute(
        "INSERT OR IGNORE INTO processed_posts (post_identifier, created_at) VALUES (?, ?)",
        (post_identifier, datetime.now(timezone.utc).isoformat()),
    )
    await db.execute(
        "DELETE FROM processed_posts WHERE id NOT IN (SELECT id FROM processed_posts ORDER BY id DESC LIMIT 1000)"
    )
    await db.commit()


async def log_post(
    admin_id: int,
    channel_id: str,
    channel_message_id: int | None,
    media_type: str | None,
    media_ref: list,
    post_text: str | None,
    proxies: list[str],
    configs: list[str] | None = None,
) -> None:
    db = await _get_db()
    await db.execute(
        "INSERT INTO posts "
        "(admin_id, channel_id, channel_message_id, media_type, media_ref, post_text, proxies, configs, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            admin_id,
            str(channel_id),
            channel_message_id,
            media_type,
            json.dumps(media_ref, ensure_ascii=False),
            post_text,
            json.dumps(proxies, ensure_ascii=False),
            json.dumps(configs or [], ensure_ascii=False),
            datetime.now(timezone.utc).isoformat(),
        ),
    )
    await db.commit()


async def get_recent_posts(limit: int = 10) -> list[dict]:
    db = await _get_db()
    db.row_factory = aiosqlite.Row
    cursor = await db.execute("SELECT * FROM posts ORDER BY id DESC LIMIT ?", (limit,))
    rows = await cursor.fetchall()
    db.row_factory = None
    return [dict(row) for row in rows]


async def get_used_proxy_urls(limit: int = 150) -> set[str]:
    """دریافت مجموعه لینک‌های پروکسی اخیراً استفاده شده جهت جلوگیری از درج تکراری."""
    db = await _get_db()
    cursor = await db.execute(
        "SELECT proxy_url FROM used_proxies ORDER BY id DESC LIMIT ?",
        (limit,),
    )
    rows = await cursor.fetchall()
    return {r[0] for r in rows}


async def mark_proxy_used(proxy_url: str) -> None:
    """علامت‌گذاری یک پروکسی به عنوان استفاده شده."""
    if not proxy_url:
        return
    clean_url = proxy_url.strip()
    db = await _get_db()
    await db.execute(
        "INSERT OR REPLACE INTO used_proxies (proxy_url, created_at) VALUES (?, ?)",
        (clean_url, datetime.now(timezone.utc).isoformat()),
    )
    await db.execute(
        "DELETE FROM used_proxies WHERE id NOT IN (SELECT id FROM used_proxies ORDER BY id DESC LIMIT 200)"
    )
    await db.commit()


async def mark_proxies_used(proxy_urls: list[str]) -> None:
    """علامت‌گذاری گروهی لینک‌های پروکسی به عنوان استفاده شده."""
    if not proxy_urls:
        return
    now_str = datetime.now(timezone.utc).isoformat()
    db = await _get_db()
    for p in proxy_urls:
        urls = re.findall(
            r"(?:https?://(?:t|telegram)\.me/(?:proxy|socks)\?[^\s\)\"\'<>]+|tg://(?:proxy|socks)\?[^\s\)\"\'<>]+)",
            p,
            flags=re.IGNORECASE,
        )
        if not urls:
            urls = [p.strip()]
        for u in urls:
            clean_url = u.replace("&amp;", "&").strip()
            if clean_url:
                await db.execute(
                    "INSERT OR REPLACE INTO used_proxies (proxy_url, created_at) VALUES (?, ?)",
                    (clean_url, now_str),
                )
    await db.execute(
        "DELETE FROM used_proxies WHERE id NOT IN (SELECT id FROM used_proxies ORDER BY id DESC LIMIT 200)"
    )
    await db.commit()


# ---------------------------------------------------------------------------
# تنظیمات قابلیت‌ها (ON/OFF)، پروکسی، نام پست، زمان‌بندی، بلک‌لیست، صف و گزارش
# ---------------------------------------------------------------------------

FEATURE_DEFAULTS: dict[str, bool] = {
    "auto_mode": False,               # انتشار خودکار ON/OFF
    "auto_fetch_enabled": True,       # دریافت خودکار پست ON/OFF
    "require_media_enabled": True,    # اجبار وجود مدیا (عکس/ویدیو) در پست ارسالی
    "add_proxies_enabled": True,      # اضافه کردن پروکسی ON/OFF
    "auto_replace_config_enabled": True,  # دریافت و جایگزینی کانفیگ جدید در مخزن ON/OFF
    "blacklist_enabled": True,        # بررسی کلمات ممنوعه ON/OFF
    "config_test_enabled": True,      # تست کانفیگ ON/OFF
}


async def get_feature_flag(key: str, default: bool | None = None) -> bool:
    if default is None:
        default = FEATURE_DEFAULTS.get(key, True)
    val = await get_setting(key, "1" if default else "0")
    return val in ("1", "true", "True", "on")


async def set_feature_flag(key: str, enabled: bool) -> None:
    await set_setting(key, "1" if enabled else "0")
    if key == "auto_mode":
        await set_setting("scheduler_state", "running" if enabled else "stopped")


async def get_all_feature_flags() -> dict[str, bool]:
    flags: dict[str, bool] = {}
    for k, d in FEATURE_DEFAULTS.items():
        flags[k] = await get_feature_flag(k, d)
    return flags


async def get_proxy_count() -> int:
    val = await get_setting("proxy_count", "5")
    try:
        return max(1, min(50, int(val)))
    except (TypeError, ValueError):
        return 5


async def set_proxy_count(count: int) -> None:
    await set_setting("proxy_count", str(max(1, min(50, int(count)))))


async def get_proxy_shortage_mode() -> str:
    """رفتار در کمبود پروکسی معتبر: 'available' | 'reuse' | 'skip'."""
    val = await get_setting("proxy_shortage_mode", "available")
    return val if val in ("available", "reuse", "skip") else "available"


async def set_proxy_shortage_mode(mode: str) -> None:
    if mode in ("available", "reuse", "skip"):
        await set_setting("proxy_shortage_mode", mode)


async def get_custom_post_name() -> str:
    return (await get_setting("custom_post_name", "") or "").strip()


async def set_custom_post_name(name: str) -> None:
    await set_setting("custom_post_name", name.strip())


async def get_old_post_names() -> list[str]:
    raw = await get_setting("old_post_names", "[]")
    try:
        data = json.loads(raw or "[]")
        return [str(x).strip() for x in data if str(x).strip()] if isinstance(data, list) else []
    except Exception:
        return []


async def add_old_post_name(name: str) -> bool:
    clean = name.strip()
    if not clean:
        return False
    names = await get_old_post_names()
    if clean in names:
        return False
    names.append(clean)
    await set_setting("old_post_names", json.dumps(names, ensure_ascii=False))
    return True


async def remove_old_post_name(name: str) -> bool:
    clean = name.strip()
    names = await get_old_post_names()
    if clean in names:
        names.remove(clean)
        await set_setting("old_post_names", json.dumps(names, ensure_ascii=False))
        return True
    return False


async def get_scheduler_state() -> str:
    """وضعیت زمان‌بند: 'running' | 'paused' | 'stopped'."""
    val = await get_setting("scheduler_state", None)
    if val in ("running", "paused", "stopped"):
        return val
    return "running" if await is_auto_mode_enabled() else "stopped"


async def set_scheduler_state(state: str) -> None:
    if state not in ("running", "paused", "stopped"):
        return
    await set_setting("scheduler_state", state)
    await set_setting("auto_mode", "1" if state == "running" else "0")


async def get_blacklist_version() -> int:
    val = await get_setting("blacklist_version", "1")
    try:
        return int(val)
    except (TypeError, ValueError):
        return 1


async def bump_blacklist_version() -> int:
    ver = await get_blacklist_version() + 1
    await set_setting("blacklist_version", str(ver))
    return ver


async def get_blacklist_words() -> list[str]:
    db = await _get_db()
    cursor = await db.execute("SELECT word FROM blacklist_words ORDER BY id ASC")
    rows = await cursor.fetchall()
    return [r[0] for r in rows]


async def add_blacklist_word(word: str) -> bool:
    clean = word.strip()
    if not clean:
        return False
    db = await _get_db()
    cursor = await db.execute(
        "INSERT OR IGNORE INTO blacklist_words (word, created_at) VALUES (?, ?)",
        (clean, datetime.now(timezone.utc).isoformat()),
    )
    await db.commit()
    changed = cursor.rowcount > 0
    if changed:
        await bump_blacklist_version()
    return changed


async def remove_blacklist_word(word: str) -> bool:
    clean = word.strip()
    db = await _get_db()
    cursor = await db.execute("DELETE FROM blacklist_words WHERE word = ?", (clean,))
    await db.commit()
    changed = cursor.rowcount > 0
    if changed:
        await bump_blacklist_version()
    return changed


async def get_source_state(channel: str) -> dict | None:
    db = await _get_db()
    db.row_factory = aiosqlite.Row
    cursor = await db.execute("SELECT * FROM source_states WHERE channel = ?", (channel,))
    row = await cursor.fetchone()
    db.row_factory = None
    return dict(row) if row else None


async def update_source_state(
    channel: str,
    last_post_id: str,
    last_message_num: int,
    last_content_hash: str,
) -> None:
    now_str = datetime.now(timezone.utc).isoformat()
    db = await _get_db()
    await db.execute(
        """
        INSERT INTO source_states (channel, last_post_id, last_message_num, last_content_hash, updated_at)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(channel) DO UPDATE SET
            last_post_id = excluded.last_post_id,
            last_message_num = excluded.last_message_num,
            last_content_hash = excluded.last_content_hash,
            updated_at = excluded.updated_at
        """,
        (channel, last_post_id, last_message_num, last_content_hash, now_str),
    )
    await db.commit()


async def is_content_hash_published(content_hash: str) -> bool:
    if not content_hash:
        return False
    db = await _get_db()
    cursor = await db.execute(
        "SELECT 1 FROM post_queue WHERE content_hash = ? AND status = 'published' LIMIT 1",
        (content_hash,),
    )
    return bool(await cursor.fetchone())


async def is_post_rejected_for_current_rules(post_id: str, blacklist_version: int) -> bool:
    db = await _get_db()
    cursor = await db.execute(
        "SELECT 1 FROM post_queue WHERE post_id = ? AND status = 'rejected' AND blacklist_version = ? LIMIT 1",
        (post_id, blacklist_version),
    )
    return bool(await cursor.fetchone())


async def upsert_queue_post(
    source_channel: str,
    post_id: str,
    content_hash: str,
    raw_text: str,
    clean_text: str,
    configs: list[str],
    proxies: list[str],
    media_type: str | None = None,
    media_url: str | None = None,
    status: str = "ready",
    reject_reason: str | None = None,
    blacklist_version: int = 0,
    replace_existing_for_source: bool = True,
) -> int:
    """افزودن یا جایگزینی پست در صف انتشار برای یک منبع."""
    now_str = datetime.now(timezone.utc).isoformat()
    db = await _get_db()
    if replace_existing_for_source and status in ("pending", "ready"):
        await db.execute(
            "DELETE FROM post_queue WHERE source_channel = ? AND status IN ('pending', 'ready') AND post_id != ?",
            (source_channel, post_id),
        )
    await db.execute(
        """
        INSERT INTO post_queue (
            source_channel, post_id, content_hash, raw_text, clean_text,
            configs, proxies, media_type, media_url, status,
            reject_reason, blacklist_version, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(post_id) DO UPDATE SET
            content_hash = excluded.content_hash,
            raw_text = excluded.raw_text,
            clean_text = excluded.clean_text,
            configs = excluded.configs,
            proxies = excluded.proxies,
            media_type = excluded.media_type,
            media_url = excluded.media_url,
            status = excluded.status,
            reject_reason = excluded.reject_reason,
            blacklist_version = excluded.blacklist_version,
            updated_at = excluded.updated_at
        """,
        (
            source_channel,
            post_id,
            content_hash,
            raw_text,
            clean_text,
            json.dumps(configs, ensure_ascii=False),
            json.dumps(proxies, ensure_ascii=False),
            media_type,
            media_url,
            status,
            reject_reason,
            blacklist_version,
            now_str,
            now_str,
        ),
    )
    cursor = await db.execute("SELECT id FROM post_queue WHERE post_id = ?", (post_id,))
    row = await cursor.fetchone()
    # هرس صف قدیمی جهت جلوگیری از رشد بی‌رویه دیتابیس
    await db.execute(
        "DELETE FROM post_queue WHERE status NOT IN ('pending', 'ready') "
        "AND id NOT IN (SELECT id FROM post_queue ORDER BY id DESC LIMIT 200)"
    )
    await db.commit()
    return int(row[0]) if row else 0


async def get_next_ready_queue_post() -> dict | None:
    db = await _get_db()
    db.row_factory = aiosqlite.Row
    cursor = await db.execute(
        "SELECT * FROM post_queue WHERE status = 'ready' ORDER BY id DESC LIMIT 1"
    )
    row = await cursor.fetchone()
    db.row_factory = None
    if not row:
        return None
    d = dict(row)
    d["configs"] = json.loads(d.get("configs") or "[]")
    d["proxies"] = json.loads(d.get("proxies") or "[]")
    return d


async def update_queue_post_status(
    queue_id: int,
    status: str,
    reject_reason: str | None = None,
    error_message: str | None = None,
    blacklist_version: int | None = None,
) -> None:
    now_str = datetime.now(timezone.utc).isoformat()
    published_at = now_str if status == "published" else None
    db = await _get_db()
    if blacklist_version is not None:
        await db.execute(
            """
            UPDATE post_queue
            SET status = ?, reject_reason = ?, error_message = ?,
                blacklist_version = ?, updated_at = ?,
                published_at = COALESCE(?, published_at)
            WHERE id = ?
            """,
            (status, reject_reason, error_message, blacklist_version, now_str, published_at, queue_id),
        )
    else:
        await db.execute(
            """
            UPDATE post_queue
            SET status = ?, reject_reason = ?, error_message = ?,
                updated_at = ?, published_at = COALESCE(?, published_at)
            WHERE id = ?
            """,
            (status, reject_reason, error_message, now_str, published_at, queue_id),
        )
    await db.commit()


async def get_queue_posts(limit: int = 15) -> list[dict]:
    db = await _get_db()
    db.row_factory = aiosqlite.Row
    cursor = await db.execute(
        "SELECT * FROM post_queue ORDER BY id DESC LIMIT ?", (limit,)
    )
    rows = await cursor.fetchall()
    db.row_factory = None
    result = []
    for r in rows:
        d = dict(r)
        d["configs"] = json.loads(d.get("configs") or "[]")
        d["proxies"] = json.loads(d.get("proxies") or "[]")
        result.append(d)
    return result


async def log_activity(
    event_type: str,
    message: str,
    source: str | None = None,
    count: int = 0,
) -> None:
    db = await _get_db()
    await db.execute(
        "INSERT INTO activity_logs (event_type, source, message, count, created_at) VALUES (?, ?, ?, ?, ?)",
        (event_type, source, message, count, datetime.now(timezone.utc).isoformat()),
    )
    await db.execute(
        "DELETE FROM activity_logs WHERE id NOT IN (SELECT id FROM activity_logs ORDER BY id DESC LIMIT 500)"
    )
    await db.commit()


async def get_report_summary() -> dict:
    db = await _get_db()
    db.row_factory = aiosqlite.Row

    cur = await db.execute("SELECT COALESCE(SUM(count), 0) FROM activity_logs WHERE event_type = 'proxy_fetch'")
    proxies_added = (await cur.fetchone())[0]

    cur = await db.execute("SELECT COUNT(*) FROM post_queue WHERE status = 'published'")
    published_count = (await cur.fetchone())[0]

    cur = await db.execute("SELECT COUNT(*) FROM post_queue WHERE status = 'rejected'")
    rejected_count = (await cur.fetchone())[0]

    cur = await db.execute("SELECT COUNT(*) FROM post_queue WHERE status IN ('pending', 'ready')")
    queued_count = (await cur.fetchone())[0]

    cur = await db.execute("SELECT COUNT(*) FROM post_queue WHERE status = 'error'")
    error_count = (await cur.fetchone())[0]

    cur = await db.execute(
        "SELECT post_id, source_channel, created_at FROM post_queue ORDER BY id DESC LIMIT 1"
    )
    last_fetched = await cur.fetchone()

    cur = await db.execute(
        "SELECT post_id, reject_reason, updated_at FROM post_queue WHERE status = 'rejected' ORDER BY id DESC LIMIT 5"
    )
    recent_rejects = [dict(r) for r in await cur.fetchall()]

    cur = await db.execute(
        "SELECT event_type, source, message, created_at FROM activity_logs "
        "WHERE event_type IN ('proxy_error', 'scheduler_error', 'telegram_error') "
        "ORDER BY id DESC LIMIT 8"
    )
    recent_errors = [dict(r) for r in await cur.fetchall()]
    db.row_factory = None

    return {
        "proxies_added": proxies_added,
        "published_count": published_count,
        "rejected_count": rejected_count,
        "queued_count": queued_count,
        "error_count": error_count,
        "last_fetched": dict(last_fetched) if last_fetched else None,
        "recent_rejects": recent_rejects,
        "recent_errors": recent_errors,
    }


# ---------------------------------------------------------------------------
# مخزن کانفیگ‌ها (Config Pool) — جدا از پست‌ها برای ذخیره، بررسی دوره‌ای و درج در پست مدیادار
# ---------------------------------------------------------------------------


async def get_config_recheck_interval() -> int:
    val = await get_setting("config_recheck_interval", "30")
    try:
        return max(5, int(val))
    except (TypeError, ValueError):
        return 30


async def upsert_config_to_pool(
    config_key: str,
    config_text: str,
    source_channel: str | None = None,
    source_post_id: str | None = None,
    is_alive: bool = True,
) -> None:
    """افزودن یا به‌روزرسانی یک کانفیگ در مخزن (با جایگزینی نسخه جدیدتر)."""
    now_str = datetime.now(timezone.utc).isoformat()
    db = await _get_db()
    await db.execute(
        """
        INSERT INTO config_pool (
            config_key, config_text, source_channel, source_post_id,
            is_alive, last_checked_at, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(config_key) DO UPDATE SET
            config_text = excluded.config_text,
            source_channel = excluded.source_channel,
            source_post_id = excluded.source_post_id,
            is_alive = excluded.is_alive,
            last_checked_at = excluded.last_checked_at
        """,
        (
            config_key,
            config_text.strip(),
            source_channel,
            source_post_id,
            1 if is_alive else 0,
            now_str,
            now_str,
        ),
    )
    await db.commit()


async def get_active_configs_from_pool(limit: int = 20) -> list[dict]:
    """دریافت جدیدترین کانفیگ‌های سالم از مخزن (اولویت با کمتر استفاده‌شده و جدیدتر)."""
    db = await _get_db()
    db.row_factory = aiosqlite.Row
    cursor = await db.execute(
        """
        SELECT * FROM config_pool
        WHERE is_alive = 1
        ORDER BY used_count ASC, id DESC
        LIMIT ?
        """,
        (max(1, limit),),
    )
    rows = await cursor.fetchall()
    db.row_factory = None
    return [dict(r) for r in rows]


async def get_configs_for_recheck(limit: int = 30) -> list[dict]:
    """دریافت کانفیگ‌های مخزن برای بررسی مجدد دوره‌ای (قدیمی‌ترین بررسی اول)."""
    db = await _get_db()
    db.row_factory = aiosqlite.Row
    cursor = await db.execute(
        """
        SELECT * FROM config_pool
        ORDER BY COALESCE(last_checked_at, '') ASC, id DESC
        LIMIT ?
        """,
        (max(1, limit),),
    )
    rows = await cursor.fetchall()
    db.row_factory = None
    return [dict(r) for r in rows]


async def update_config_pool_status(config_id: int, is_alive: bool) -> None:
    now_str = datetime.now(timezone.utc).isoformat()
    db = await _get_db()
    await db.execute(
        "UPDATE config_pool SET is_alive = ?, last_checked_at = ? WHERE id = ?",
        (1 if is_alive else 0, now_str, config_id),
    )
    await db.commit()


async def mark_config_pool_used(config_keys: list[str]) -> None:
    if not config_keys:
        return
    now_str = datetime.now(timezone.utc).isoformat()
    db = await _get_db()
    for key in config_keys:
        if key:
            await db.execute(
                "UPDATE config_pool SET used_count = used_count + 1, last_used_at = ? WHERE config_key = ?",
                (now_str, key),
            )
    await db.commit()


async def cleanup_config_pool(max_keep: int = 150) -> None:
    """حذف کانفیگ‌های مرده قدیمی و نگه داشتن سقف منطقی در دیتابیس."""
    db = await _get_db()
    await db.execute(
        "DELETE FROM config_pool WHERE is_alive = 0 AND id NOT IN "
        "(SELECT id FROM config_pool WHERE is_alive = 0 ORDER BY id DESC LIMIT 30)"
    )
    await db.execute(
        "DELETE FROM config_pool WHERE id NOT IN "
        "(SELECT id FROM config_pool ORDER BY id DESC LIMIT ?)",
        (max(20, max_keep),),
    )
    await db.commit()


async def get_config_pool_stats() -> dict[str, int]:
    db = await _get_db()
    cur = await db.execute("SELECT COUNT(*) FROM config_pool")
    total = (await cur.fetchone())[0]
    cur = await db.execute("SELECT COUNT(*) FROM config_pool WHERE is_alive = 1")
    alive = (await cur.fetchone())[0]
    return {"total": total, "alive": alive, "dead": max(0, total - alive)}
