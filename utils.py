"""ابزارهای کمکی برای ساخت کپشن نهایی با فرمت HTML تلگرام و هایپرلینک پروکسی‌ها."""

import asyncio
import base64
import hashlib
import html
import json
import re
from urllib.parse import parse_qs, quote, unquote, urlparse

CAPTION_LIMIT_WITH_MEDIA = 1024
CAPTION_LIMIT_TEXT_ONLY = 4096

_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\(((?:https?://|tg://)[^\s\)]+)\)")
_PROXY_URL_RE = re.compile(
    r"(?:https?://(?:t|telegram)\.me/(?:proxy|socks)\?[^\s\)\"\'<>]+|tg://(?:proxy|socks)\?[^\s\)\"\'<>]+)",
    re.IGNORECASE,
)

CONFIG_PREFIXES = (
    "vless://",
    "vmess://",
    "trojan://",
    "ss://",
    "ssr://",
    "tuic://",
    "hysteria://",
    "hysteria2://",
    "hy2://",
    "wireguard://",
    "warp://",
)


# الگوهای شناسایی خطوط و توکن‌های ری‌اکشن تلگرام (مانند ❤️ 125 یا 🤣2.62K👍259😐115)
_REACTION_TOKEN_RE = re.compile(
    r"(?:[\U00010000-\U0010ffff\u2600-\u27bf\u2300-\u23ff\u2b50\u200d\uFE0F]+\s*[\d,\.]+[kKmM]?|[\d,\.]+[kKmM]?\s*[\U00010000-\U0010ffff\u2600-\u27bf\u2300-\u23ff\u2b50\u200d\uFE0F]+)"
)

# عبارات و آرتیفکت‌های زائد وب‌پریویو تلگرام
_WEB_ARTIFACT_PATTERNS = [
    re.compile(r"^\s*this\s+media\s+is\s+not\s+supported\s+in\s+your\s+browser\s*$", re.IGNORECASE),
    re.compile(r"^\s*view\s+in\s+telegram\s*$", re.IGNORECASE),
    re.compile(r"^\s*\d{1,2}:\d{2}(?::\d{2})?\s*$"),  # ثانیه‌ها و مدت ویدیو مانند 0:39
]

# کلمات کلیدی تبلیغات، شرط‌بندی و عضویت در کانال‌های ایرانی
_AD_LINE_KEYWORDS = [
    "پیش‌بینی", "پیش بینی", "ضرایب ویژه", "بونوس ویژه", "ثبت‌نام برای کاربران",
    "اسپورت‌نود", "زومابت", "zomabet", "1xbet", "وان‌ایکس", "بت فوروارد",
    "عضویت در کانال", "کانال رسمی", "لینک کانال", "به ما بپیوندید", "عضو شوید",
    "تبلیغات", "تعرفه تبلیغات", "رزرو تبلیغات", "ادمین تبلیغات", "جهت تبلیغ",
    "پروکسی متصل", "پروکسی اختصاصی", "پروکسی پرسرعت", "اتصال به پروکسی",
    "soundcloude", "soundcloud", "spotify", "#tk"
]


def strip_html_tags(text: str) -> str:
    """حذف تمام تگ‌های HTML جهت بررسی محتوای خام متنی."""
    if not text:
        return ""
    return re.sub(r"<[^>]+>", "", text)


def is_reaction_line(line: str) -> bool:
    """تشخیص خطوطی که حاوی ری‌اکشن‌ها و شمارنده‌ها هستند (مانند: 👍 14 یا 🤣2.62K👍259)."""
    raw = strip_html_tags(line).strip()
    if not raw:
        return False
    # اگر کلیدواژه ری‌اکشن در خط باشد
    if re.match(r"^(?:reactions?|ری‌اکشن‌ها?|واکنش‌ها?)\s*[:：]?", raw, flags=re.IGNORECASE):
        return True

    # استخراج توکن‌های ری‌اکشن (اموجی + عدد)
    matches = _REACTION_TOKEN_RE.findall(raw)
    if not matches:
        return False

    # حذف تمام توکن‌های ری‌اکشن از خط و بررسی باقیمانده
    leftover = _REACTION_TOKEN_RE.sub("", raw).strip()
    # حذف جداکننده‌ها، فاصله‌ها و علائم معمول
    leftover = re.sub(r"[\s,\|\-–—/\\•]+", "", leftover)

    # اگر حرف الفبایی (فارسی یا انگلیسی) در خط نمانده باشد، خط ری‌اکشن است
    letters = re.findall(r"[a-zA-Z\u0600-\u06FF\u0750-\u077F\uFB50-\uFDFF\uFE70-\uFEFF]", leftover)
    return len(letters) == 0


def is_meaningless_or_decorative_line(line: str) -> bool:
    """تشخیص خطوطی که صرفاً قاب خالی، براکت، آیکون، خط جداکننده یا متن بی‌معنی وب هستند."""
    raw = strip_html_tags(line).strip()
    if not raw:
        return True

    # بررسی عبارات وب تلگرام
    for pat in _WEB_ARTIFACT_PATTERNS:
        if pat.match(raw):
            return True

    # حذف قاب‌های تزیینی و براکت‌ها مثل: 🎓『 』, 【 】, [ ], ( ), « », ⭕️ ⭕️
    # اگر بعد از حذف تمام علائم نگارشی، نمادها، براکت‌ها و اموجی‌ها هیچ حرف الفبا یا عددی نماند:
    text_content = re.sub(
        r"[^\w\d\u0600-\u06FF]|[\U00010000-\U0010ffff\u2600-\u27bf\u2300-\u23ff\u2b50\u200d\uFE0F_]",
        "",
        raw,
    ).strip()

    if not text_content:
        return True

    return False


def is_ad_line(line: str, channel_names: list[str] | None = None) -> bool:
    """تشخیص خطوط تبلیغاتی، اسپانسری یا معرفی کانال."""
    raw = strip_html_tags(line).strip()
    lower_raw = raw.lower()

    # بررسی لینک‌های عضویت تلگرام (به جز پروکسی)
    if re.search(r"(?:https?://)?(?:t(?:elegram)?\.me)/(?!proxy|socks)[a-zA-Z0-9_+/]+", raw):
        return True
    if re.search(r"(?:tg://)(?!proxy|socks)[a-zA-Z0-9_+/]+", raw):
        return True

    # بررسی کلمات تبلیغاتی / اسپانسری
    for kw in _AD_LINE_KEYWORDS:
        if kw in lower_raw:
            return True

    # بررسی تطابق با نام‌های کانال منبع
    if channel_names:
        for ch in channel_names:
            c = ch.lower().strip().lstrip("@")
            if c and (f"@{c}" in lower_raw or c in lower_raw):
                if len(raw) < 80 or any(w in lower_raw for w in ("منبع", "کانال", "رسانه", "channel", "join")):
                    return True

    return False


def clean_reactions_from_text(text: str | None) -> str:
    """حذف خطوط ری‌اکشن و اعداد اموجی از متن استخراج‌شده."""
    if not text:
        return ""
    lines = []
    for line in text.splitlines():
        if is_reaction_line(line):
            continue
        lines.append(line)
    return "\n".join(lines).strip()


def fix_href_ampersands(html_str: str) -> str:
    """اطمینان از escape بودن کاراکتر & در لینک‌های HTML جهت جلوگیری از ارور تلگرام."""
    def _fix(match: re.Match) -> str:
        prefix = match.group(1)
        url = match.group(2)
        suffix = match.group(3)
        fixed_url = re.sub(r"&(?!(?:amp|lt|gt|quot);)", "&amp;", url)
        return f"{prefix}{fixed_url}{suffix}"

    return re.sub(r'(<a\s+[^>]*href=["\'])([^"\']+)(["\'])', _fix, html_str, flags=re.IGNORECASE)


def extract_post_elements(
    raw_content: str | None,
    channel_usernames: list[str] | None = None,
) -> tuple[str, list[str], list[str]]:
    """استخراج متن اصلی، کانفیگ‌ها و پروکسی‌ها از یک متن خام یا کپشن فورواردشده.

    خروجی:
        (text, configs, proxies)
    """
    if not raw_content:
        return "", [], []

    configs: list[str] = []
    text_lines: list[str] = []

    # 1. استخراج تمام آدرس‌های پروکسی تلگرام
    proxy_urls = _PROXY_URL_RE.findall(raw_content)

    # 2. بررسی خط به خط برای شناسایی کانفیگ‌ها، ری‌اکشن‌ها و خطوط خالص پروکسی
    for line in raw_content.splitlines():
        stripped = line.strip()
        if not stripped:
            text_lines.append("")
            continue

        # بررسی و حذف خطوط ری‌اکشن
        if is_reaction_line(stripped):
            continue

        # بررسی آیا خط کانفیگ است
        is_cfg = False
        lower_stripped = stripped.lower()
        for prefix in CONFIG_PREFIXES:
            if lower_stripped.startswith(prefix) or (
                lower_stripped.startswith(("<code>", "<pre>", "<blockquote>"))
                and prefix in lower_stripped
            ):
                clean_cfg = stripped
                for tag in ("<code>", "</code>", "<pre>", "</pre>", "<blockquote>", "</blockquote>"):
                    clean_cfg = clean_cfg.replace(tag, "")
                clean_cfg = clean_cfg.strip()
                if clean_cfg:
                    configs.append(clean_cfg)
                is_cfg = True
                break
        if is_cfg:
            continue

        # اگر خط شامل لینک پروکسی است و متن غیرپروکسی قابل توجهی ندارد، به بخش پروکسی منتقل می‌شود
        if _PROXY_URL_RE.search(stripped):
            without_proxies = _PROXY_URL_RE.sub("", strip_html_tags(stripped))
            without_proxies = re.sub(r"(?:پروکسی|proxy|\||•|[-–—:\[\]()])", "", without_proxies, flags=re.IGNORECASE).strip()
            if not without_proxies:
                continue

        text_lines.append(line)

    text = "\n".join(text_lines).strip()
    # پاکسازی نهایی متن از تبلیغات، تگ‌های کانال، قاب‌های خالی و عبارات زائد وب
    text = clean_channel_ads(text, channel_usernames)
    proxies = parse_proxies_to_html(proxy_urls) if proxy_urls else []
    return text, configs, proxies



def format_text_to_html(raw: str | None) -> str:
    """تبدیل متن به HTML امن برای تلگرام.
    لینک‌های مارک‌داون مانند [متن](آدرس) به <a href="آدرس">متن</a> تبدیل می‌شوند.
    اگر متن دارای تگ‌های مجاز HTML تلگرام (مثل blockquote ناشی از کوت کردن، b، i و غیره) باشد،
    آن تگ‌ها حفظ شده و فقط لینک‌های مارک‌داون پردازش می‌شوند.
    """
    if not raw:
        return ""

    has_html_tags = bool(
        re.search(r"</?(?:blockquote|b|i|u|s|tg-spoiler|code|pre|a)[^>]*>", raw, re.IGNORECASE)
    )
    if has_html_tags:
        return _MD_LINK_RE.sub(r'<a href="\2">\1</a>', raw)

    parts: list[str] = []
    last_idx = 0
    for m in _MD_LINK_RE.finditer(raw):
        parts.append(html.escape(raw[last_idx : m.start()]))
        label = html.escape(m.group(1))
        url = m.group(2)
        parts.append(f'<a href="{url}">{label}</a>')
        last_idx = m.end()
    parts.append(html.escape(raw[last_idx:]))
    return "".join(parts)


def is_valid_proxy_url(url: str) -> bool:
    """اعتبارسنجی دقیق ساختار لینک پروکسی تلگرام (server, port, secret)."""
    if not url or not isinstance(url, str):
        return False
    clean = html.unescape(url).replace("&amp;", "&").strip()
    if not _PROXY_URL_RE.fullmatch(clean):
        return False
    try:
        parsed = urlparse(clean)
        qs = parse_qs(parsed.query)
        server = (qs.get("server") or [""])[0].strip()
        port_str = (qs.get("port") or [""])[0].strip()
        if not server or len(server) > 253 or any(c.isspace() for c in server):
            return False
        if not port_str.isdigit():
            return False
        port = int(port_str)
        if not (1 <= port <= 65535):
            return False

        is_mtproto = "proxy" in (parsed.netloc.lower() + parsed.path.lower())
        if is_mtproto:
            secret = (qs.get("secret") or [""])[0].strip()
            if not secret or any(c.isspace() for c in secret):
                return False
        return True
    except Exception:
        return False


def _normalize_proxy_url(url: str) -> str:
    return html.unescape(url).replace("&amp;", "&").strip()


def _format_proxy_href(url: str) -> str:
    clean = _normalize_proxy_url(url)
    return re.sub(r"&(?!(?:amp|lt|gt|quot);)", "&amp;", clean)


def parse_proxies_to_html(raw_input: str | list[str]) -> list[str]:
    """پردازش پروکسی‌های ورودی به فرمت هایپرلینک HTML استاندارد بدون تکرار و بدون موارد نامعتبر."""
    if isinstance(raw_input, list):
        full_text = "\n".join(raw_input)
    else:
        full_text = str(raw_input)

    if not full_text.strip():
        return []

    seen_keys: set[str] = set()
    items: list[tuple[str, str]] = []  # (url, label)

    # 1. استخراج لینک‌های <a href="...">label</a>
    for m in re.finditer(r'<a\s+[^>]*href=["\']([^"\']+)["\'][^>]*>(.*?)</a>', full_text, flags=re.IGNORECASE | re.DOTALL):
        url = _normalize_proxy_url(m.group(1))
        label = strip_html_tags(m.group(2)).strip() or "پروکسی"
        if is_valid_proxy_url(url):
            key = proxy_identity_key(url)
            if key not in seen_keys:
                seen_keys.add(key)
                items.append((url, label))

    # 2. استخراج لینک‌های مارک‌داون [label](url)
    for m in _MD_LINK_RE.finditer(full_text):
        label = m.group(1).strip() or "پروکسی"
        url = _normalize_proxy_url(m.group(2))
        if is_valid_proxy_url(url):
            key = proxy_identity_key(url)
            if key not in seen_keys:
                seen_keys.add(key)
                items.append((url, label))

    # 3. استخراج لینک‌های خام پروکسی
    for raw_url in _PROXY_URL_RE.findall(full_text):
        url = _normalize_proxy_url(raw_url)
        if is_valid_proxy_url(url):
            key = proxy_identity_key(url)
            if key not in seen_keys:
                seen_keys.add(key)
                items.append((url, "پروکسی"))

    if not items:
        return []

    lines: list[str] = []
    for i in range(0, len(items), 3):
        chunk = items[i : i + 3]
        row = " | ".join(f'<a href="{_format_proxy_href(u)}">{html.escape(lbl)}</a>' for u, lbl in chunk)
        lines.append(row)
    return lines


def build_proxy_block(proxies: list[str]) -> str:
    """ساخت بلاک پروکسی‌ها (فقط خطوط پروکسی‌های هایپرلینک شده بدون هیچ خط یا متن اضافه)."""
    if not proxies:
        return ""
    return "\n".join(proxies)


def clean_channel_ads(text: str | None, channel_usernames: list[str] | None = None) -> str:
    """پاکسازی فوق‌پیشرفته و هوشمند متن پست از آیدی کانال، تبلیغات، قاب‌های خالی و ری‌اکشن‌ها."""
    if not text:
        return ""

    lines = []
    ch_names = []
    if channel_usernames:
        for ch in channel_usernames:
            if not ch:
                continue
            clean_ch = ch.strip().lstrip("@").lower()
            if clean_ch:
                ch_names.append(clean_ch)

    for line in text.splitlines():
        line_clean = line.strip()
        if not line_clean:
            lines.append("")
            continue

        # ۱. بررسی خطوط ری‌اکشن
        if is_reaction_line(line_clean):
            continue

        # ۲. بررسی وب‌آرتیفکت‌ها و تزیینات خالی مثل 🎓『 』
        if is_meaningless_or_decorative_line(line_clean):
            continue

        # ۳. بررسی خطوط تبلیغاتی / اسپانسر / عضویت
        if is_ad_line(line_clean, ch_names):
            continue

        # ۴. حذف آیدی‌های تلگرام از داخل خط (مثل @channel_name)
        line_processed = re.sub(r"@[a-zA-Z0-9_]{3,}", "", line_clean)
        # حذف لینک‌های t.me غیر پروکسی از داخل خط
        line_processed = re.sub(r"https?://t(?:elegram)?\.me/(?!proxy|socks)[a-zA-Z0-9_+/]+", "", line_processed)

        # پاکسازی باقی‌مانده‌های تزییناتی مثل 『 』 یا [ ] یا | که بعد از حذف آیدی جا مانده
        line_processed = re.sub(r"[『【\[\(«]\s*[』】\]\)»]", "", line_processed)
        line_processed = re.sub(r"\|\s*$", "", line_processed)
        line_processed = re.sub(r"^\s*\|", "", line_processed)
        line_processed = line_processed.strip()

        # بررسی مجدد اگر بعد از حذف آیدی خط خالی یا بی‌معنی شده بود
        if is_meaningless_or_decorative_line(line_processed):
            continue

        # بررسی مجدد ری‌اکشن در صورتی که بعد از پردازش خط تبدیل به ری‌اکشن شده
        if is_reaction_line(line_processed):
            continue

        lines.append(line_processed)

    # اتصال مجدد و جلوگیری از خطوط خالی مکرر
    res = "\n".join(lines).strip()
    res = re.sub(r"\n{3,}", "\n\n", res)
    return res


def build_config_block(configs: list[str]) -> str:
    """ساخت بلاک کانفیگ‌ها به‌صورت Quote جمع‌شونده (Expandable Blockquote) و Monospace (Code) برای کپی آسان."""
    if not configs:
        return ""
    blocks = []
    for c in configs:
        c_clean = c.strip()
        if not c_clean:
            continue
        # پاکسازی هرگونه تگ قبلی
        for tag in ("<blockquote expandable>", "<blockquote>", "</blockquote>", "<code>", "</code>", "<pre>", "</pre>"):
            c_clean = c_clean.replace(tag, "")
        c_clean = c_clean.strip()
        if not c_clean:
            continue
        escaped = html.escape(c_clean)
        blocks.append(f"<blockquote expandable><code>{escaped}</code></blockquote>")
    return "\n".join(blocks)


def format_footer_to_html(raw_footer: str | None) -> str:
    """فرمت‌بندی فوتر پست به صورت کوت (blockquote) خط‌به‌خط همراه با حفظ و اصلاح هایپرلینک‌ها.

    تمام لینک‌های مارک‌داون [عنوان](آدرس) یا تگ‌های <a href="آدرس">عنوان</a> به درستی
    پشتیبانی می‌شوند و هر خط غیرخالی در یک تگ <blockquote> مجزا قرار می‌گیرد.
    """
    if not raw_footer:
        return ""

    content = str(raw_footer).strip()
    if not content:
        return ""

    # ۱. پاکسازی تگ‌های blockquote قبلی جهت جلوگیری از تکرار یا تداخل کوت‌ها
    content = re.sub(r"</?blockquote[^>]*>", "", content, flags=re.IGNORECASE).strip()

    # ۲. تبدیل لینک‌های مارک‌داون [عنوان](لینک) به تگ <a>
    content = _MD_LINK_RE.sub(r'<a href="\2">\1</a>', content)

    # ۳. اصلاح کاراکتر & در آدرس‌های href
    content = fix_href_ampersands(content)

    # ۴. پردازش خط به خط: قرار دادن هر خط غیرخالی در تگ blockquote
    quoted_lines: list[str] = []
    for line in content.splitlines():
        line_clean = line.strip()
        if not line_clean:
            continue
        quoted_lines.append(f"<blockquote>{line_clean}</blockquote>")

    return "\n".join(quoted_lines)


def build_caption(
    text: str | None,
    proxies: list[str] | None = None,
    footer: str | None = None,
    configs: list[str] | None = None,
) -> str:
    """ترکیب متن اصلی، بلاک کانفیگ (Quote+Mono)، بلاک پروکسی و footer در قالب نهایی پست (HTML)."""
    parts: list[str] = []
    if text:
        parts.append(format_text_to_html(text))
    config_block = build_config_block(configs or [])
    if config_block:
        parts.append(config_block)
    proxy_block = build_proxy_block(proxies or [])
    if proxy_block:
        parts.append(proxy_block)
    if footer and footer.strip():
        parts.append(format_footer_to_html(footer.strip()))
    return "\n\n".join(parts).strip()


def caption_too_long(caption: str, has_media: bool) -> bool:
    limit = CAPTION_LIMIT_WITH_MEDIA if has_media else CAPTION_LIMIT_TEXT_ONLY
    return len(caption) > limit


# توابع سازگاری برای توابع قبلی
def escape_md(text: str) -> str:
    return format_text_to_html(text)


def escape_code(text: str) -> str:
    if not text:
        return ""
    return html.escape(text)


def proxy_identity_key(url: str) -> str:
    """استخراج کلید یکتای پروکسی (server:port:secret) جهت جلوگیری از تکرار بین tg:// و t.me."""
    clean = url.replace("&amp;", "&").strip()
    try:
        parsed = urlparse(clean)
        qs = parse_qs(parsed.query)
        server = (qs.get("server") or [""])[0].strip().lower()
        port = (qs.get("port") or [""])[0].strip()
        secret = (qs.get("secret") or [""])[0].strip()
        if server and port:
            return f"{server}:{port}:{secret}"
    except Exception:
        pass
    return clean


def select_newest_proxies(
    candidates: list[tuple[str, float]],
    used_proxies: set[str],
    count: int = 5,
    shortage_mode: str = "available",
) -> list[str]:
    """انتخاب جدیدترین پروکسی‌های معتبر و غیرتکراری بر اساس زمان انتشار پست‌ها."""
    if not candidates or count <= 0:
        return []

    sorted_candidates = sorted(candidates, key=lambda item: item[1], reverse=True)
    used_clean = {_normalize_proxy_url(u) for u in used_proxies if u}
    used_keys = {proxy_identity_key(u) for u in used_clean}

    unique_urls: list[str] = []
    seen_keys: set[str] = set()
    for url, _ts in sorted_candidates:
        clean_u = _normalize_proxy_url(url)
        if not clean_u or not is_valid_proxy_url(clean_u):
            continue
        key = proxy_identity_key(clean_u)
        if key in seen_keys:
            continue
        seen_keys.add(key)
        unique_urls.append(clean_u)

    unused = [
        u
        for u in unique_urls
        if u not in used_clean and proxy_identity_key(u) not in used_keys
    ]
    result: list[str] = list(unused[:count])

    if len(result) < count:
        if shortage_mode == "skip":
            return []
        if shortage_mode == "reuse":
            remaining = [u for u in unique_urls if u not in result]
            result.extend(remaining[: count - len(result)])

    return parse_proxies_to_html(result[:count])


def extract_individual_proxy_items(proxies: list[str] | str | None) -> list[str]:
    """استخراج تک‌تک آیتم‌های هایپرلینک پروکسی (برای چیدمان دقیق ۱ تا N پروکسی بدون برش HTML)."""
    if not proxies:
        return []
    raw = "\n".join(proxies) if isinstance(proxies, list) else str(proxies)
    items: list[str] = []
    seen_keys: set[str] = set()

    for m in re.finditer(
        r'<a\s+[^>]*href=["\']([^"\']+)["\'][^>]*>(.*?)</a>',
        raw,
        flags=re.IGNORECASE | re.DOTALL,
    ):
        url = _normalize_proxy_url(m.group(1))
        label = strip_html_tags(m.group(2)).strip() or "پروکسی"
        if is_valid_proxy_url(url):
            key = proxy_identity_key(url)
            if key not in seen_keys:
                seen_keys.add(key)
                items.append(f'<a href="{_format_proxy_href(url)}">{html.escape(label)}</a>')

    if not items:
        for raw_url in _PROXY_URL_RE.findall(raw):
            url = _normalize_proxy_url(raw_url)
            if is_valid_proxy_url(url):
                key = proxy_identity_key(url)
                if key not in seen_keys:
                    seen_keys.add(key)
                    items.append(f'<a href="{_format_proxy_href(url)}">پروکسی</a>')
    return items


def _group_proxy_items_to_lines(items: list[str], per_row: int = 3) -> list[str]:
    if not items:
        return []
    return [" | ".join(items[i : i + per_row]) for i in range(0, len(items), per_row)]


def compose_post_caption_no_truncate(
    text: str | None,
    proxies: list[str] | None = None,
    footer: str | None = None,
    configs: list[str] | None = None,
    has_media: bool = True,
    min_proxies: int = 1,
    max_proxies: int = 5,
    max_configs: int = 1,
) -> tuple[str | None, bool, list[str], list[str]]:
    """ساخت کپشن یکپارچه بدون هیچ‌گونه برش یا حذف متن اصلی (کپشن).

    قوانین:
    - هرگز متن پست (text) یا فوتر را کوتاه نمی‌کند.
    - حداقل min_proxies پروکسی (در صورت موجود بودن) باید جا شود.
    - در صورت جا شدن، تا max_configs کانفیگ (معمولاً ۱ عدد) به پست اضافه می‌شود.
    - اگر فضا اجازه دهد، تعداد پروکسی‌ها تا max_proxies (مثلاً ۴ یا ۵ عدد) افزایش می‌یابد.
    - اگر حتی متن + فوتر + حداقل پروکسی در سقف تلگرام (1024 برای مدیا) جا نشود،
      (None, False, [], []) برمی‌گردد تا پست دیگری انتخاب شود.
    """
    limit = CAPTION_LIMIT_WITH_MEDIA if has_media else CAPTION_LIMIT_TEXT_ONLY
    proxy_items = extract_individual_proxy_items(proxies)
    proxy_items = proxy_items[: max(0, max_proxies)]
    candidate_configs = [c.strip() for c in (configs or []) if c and c.strip()]

    effective_min_proxies = min(min_proxies, len(proxy_items))

    # ۱. بررسی اولیه: آیا متن کامل + فوتر + حداقل تعداد پروکسی جا می‌شود؟
    min_proxy_lines = _group_proxy_items_to_lines(proxy_items[:effective_min_proxies])
    base_cap = build_caption(text=text, proxies=min_proxy_lines, footer=footer, configs=[])
    if len(base_cap) > limit:
        return None, False, [], []

    selected_proxies = list(proxy_items[:effective_min_proxies])
    selected_configs: list[str] = []

    # ۲. تلاش برای درج کانفیگ (تا max_configs) در صورت جا شدن در سقف تلگرام
    if max_configs > 0 and candidate_configs:
        for cfg in candidate_configs:
            if len(selected_configs) >= max_configs:
                break
            trial_cfgs = selected_configs + [cfg]
            trial_cap = build_caption(
                text=text,
                proxies=_group_proxy_items_to_lines(selected_proxies),
                footer=footer,
                configs=trial_cfgs,
            )
            if len(trial_cap) <= limit:
                selected_configs.append(cfg)

    # ۳. افزودن پروکسی‌های بیشتر (تا max_proxies) در صورت وجود فضای باقیمانده
    for prx in proxy_items[effective_min_proxies:]:
        trial_proxies = selected_proxies + [prx]
        trial_cap = build_caption(
            text=text,
            proxies=_group_proxy_items_to_lines(trial_proxies),
            footer=footer,
            configs=selected_configs,
        )
        if len(trial_cap) <= limit:
            selected_proxies.append(prx)
        else:
            break

    final_proxy_lines = _group_proxy_items_to_lines(selected_proxies)
    final_caption = build_caption(
        text=text,
        proxies=final_proxy_lines,
        footer=footer,
        configs=selected_configs,
    )
    if len(final_caption) > limit:
        return None, False, [], []

    return final_caption, True, final_proxy_lines, selected_configs


def fit_caption_for_telegram(
    text: str | None,
    proxies: list[str] | None = None,
    footer: str | None = None,
    configs: list[str] | None = None,
    has_media: bool = False,
) -> tuple[str, str | None]:
    """ساخت کپشن سازگار با محدودیت طول تلگرام (1024 با مدیا، 4096 بدون مدیا).

    اگر کپشن با مدیا از 1024 کاراکتر بیشتر شود، بلاک پروکسی به عنوان پیام مکمل برگردانده می‌شود
    تا نه پروکسی‌ها حذف شوند و نه ارسال تلگرام با خطای caption is too long مواجه شود.
    """
    limit = CAPTION_LIMIT_WITH_MEDIA if has_media else CAPTION_LIMIT_TEXT_ONLY
    full_caption = build_caption(text=text, proxies=proxies, footer=footer, configs=configs)
    if len(full_caption) <= limit:
        return full_caption, None

    if has_media and proxies:
        without_proxies = build_caption(text=text, proxies=[], footer=footer, configs=configs)
        proxy_msg = build_proxy_block(proxies)
        if len(without_proxies) <= CAPTION_LIMIT_WITH_MEDIA and len(proxy_msg) <= CAPTION_LIMIT_TEXT_ONLY:
            return without_proxies, proxy_msg

    # کوتاه‌سازی ایمن متن در صورت طولانی بودن بیش از حد
    if text:
        base_without_text = build_caption(text="", proxies=proxies if not has_media else [], footer=footer, configs=configs)
        available = limit - len(base_without_text) - 20
        if available > 40:
            trimmed_text = text[:available].rstrip() + "..."
            trimmed_caption = build_caption(
                text=trimmed_text,
                proxies=[] if has_media else proxies,
                footer=footer,
                configs=configs,
            )
            if len(trimmed_caption) <= limit:
                overflow = build_proxy_block(proxies or []) if (has_media and proxies) else None
                return trimmed_caption, overflow

    return full_caption[:limit], None


# ---------------------------------------------------------------------------
# اعتبارسنجی، تست اتصال، تغییر نام و بررسی تکرار کانفیگ‌ها
# ---------------------------------------------------------------------------


def _decode_vmess_json(cfg: str) -> dict | None:
    if not cfg.lower().startswith("vmess://"):
        return None
    payload = cfg[8:].strip()
    if not payload:
        return None
    # اصلاح padding base64
    padded = payload + "=" * ((4 - len(payload) % 4) % 4)
    try:
        raw = base64.b64decode(padded).decode("utf-8")
        data = json.loads(raw)
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _encode_vmess_json(data: dict) -> str:
    raw = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return "vmess://" + base64.b64encode(raw).decode("ascii")


def extract_config_host_port(cfg: str) -> tuple[str | None, int | None]:
    """استخراج هاست و پورت از کانفیگ جهت تست اتصال و شناسایی تکرار."""
    c = cfg.strip()
    lower = c.lower()
    if lower.startswith("vmess://"):
        data = _decode_vmess_json(c)
        if not data:
            return None, None
        host = str(data.get("add") or "").strip()
        port_raw = str(data.get("port") or "").strip()
        if host and port_raw.isdigit():
            p = int(port_raw)
            if 1 <= p <= 65535:
                return host, p
        return None, None

    try:
        parsed = urlparse(c)
        host = parsed.hostname
        port = parsed.port
        if host and port and 1 <= port <= 65535:
            return host, port
    except Exception:
        pass
    return None, None


def validate_config_structure(cfg: str) -> tuple[bool, str]:
    """بررسی ساختار و فرمت کانفیگ (بدون ادعای سالم بودن ترافیک صرفاً با فرمت)."""
    if not cfg or not isinstance(cfg, str):
        return False, "کانفیگ خالی است"
    c = cfg.strip()
    lower = c.lower()
    if not any(lower.startswith(p) for p in CONFIG_PREFIXES):
        return False, "پروتکل پشتیبانی نمی‌شود"

    if lower.startswith("vmess://"):
        data = _decode_vmess_json(c)
        if not data:
            return False, "ساختار Base64/JSON کانفیگ VMess نامعتبر است"
        host = str(data.get("add") or "").strip()
        port_str = str(data.get("port") or "").strip()
        uid = str(data.get("id") or "").strip()
        if not host or not port_str.isdigit() or not (1 <= int(port_str) <= 65535) or not uid:
            return False, "فیلدهای اصلی VMess (آدرس، پورت یا UUID) ناقص است"
        return True, "فرمت معتبر"

    if lower.startswith(("vless://", "trojan://", "tuic://", "hysteria://", "hysteria2://", "hy2://")):
        try:
            parsed = urlparse(c)
            if not parsed.username or not parsed.hostname or not parsed.port or not (1 <= parsed.port <= 65535):
                return False, "شناسه کاربر، سرور یا پورت کانفیگ ناقص است"
            return True, "فرمت معتبر"
        except Exception:
            return False, "ساختار URI کانفیگ نامعتبر است"

    if lower.startswith("ss://"):
        body = c[5:].split("#", 1)[0].strip()
        if not body:
            return False, "بدنه Shadowsocks خالی است"
        if "@" in body:
            try:
                parsed = urlparse(c)
                if parsed.hostname and parsed.port and (1 <= parsed.port <= 65535):
                    return True, "فرمت معتبر"
            except Exception:
                return False, "ساختار Shadowsocks نامعتبر است"
        else:
            padded = body + "=" * ((4 - len(body) % 4) % 4)
            try:
                decoded = base64.urlsafe_b64decode(padded).decode("utf-8", errors="ignore")
                if "@" in decoded and ":" in decoded:
                    return True, "فرمت معتبر"
            except Exception:
                pass
        return False, "ساختار Shadowsocks ناقص است"

    # سایر پروتکل‌ها (ssr, wireguard, warp)
    body = c.split("://", 1)[1].strip()
    if len(body) < 8:
        return False, "محتوای کانفیگ بسیار کوتاه یا ناقص است"
    return True, "فرمت معتبر"


def config_identity_key(cfg: str) -> str:
    """کلید یکتای کانفیگ بدون در نظر گرفتن نام/تگ (#remarks) جهت حذف موارد تکراری."""
    c = cfg.strip()
    lower = c.lower()
    if lower.startswith("vmess://"):
        data = _decode_vmess_json(c)
        if data:
            return f"vmess:{str(data.get('add','')).lower()}:{data.get('port','')}:{data.get('id','')}"
    try:
        parsed = urlparse(c)
        if parsed.scheme and parsed.hostname and parsed.port:
            return f"{parsed.scheme.lower()}:{parsed.username or ''}:{parsed.hostname.lower()}:{parsed.port}:{parsed.path}"
    except Exception:
        pass
    return c.split("#", 1)[0].strip()


def deduplicate_configs(configs: list[str]) -> list[str]:
    """حذف کانفیگ‌های تکراری بر اساس مشخصات فنی."""
    seen: set[str] = set()
    result: list[str] = []
    for cfg in configs:
        c = cfg.strip()
        if not c:
            continue
        key = config_identity_key(c)
        if key in seen:
            continue
        seen.add(key)
        result.append(c)
    return result


async def test_config_connectivity(cfg: str, timeout: float = 3.0) -> tuple[bool, str]:
    """تست واقعی اتصال TCP به سرور و پورت کانفیگ (بدون ادعای تست کامل تانل)."""
    valid_fmt, reason = validate_config_structure(cfg)
    if not valid_fmt:
        return False, reason

    host, port = extract_config_host_port(cfg)
    if not host or not port:
        return False, "امکان استخراج سرور/پورت برای تست اتصال وجود ندارد"

    try:
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(host, port),
            timeout=timeout,
        )
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:
            pass
        return True, f"اتصال TCP به {host}:{port} موفق بود"
    except asyncio.TimeoutError:
        return False, f"عدم پاسخ سرور {host}:{port} (Timeout)"
    except Exception as e:
        return False, f"خطای اتصال به {host}:{port}: {e}"


async def filter_and_test_configs(
    configs: list[str],
    run_connectivity_test: bool = False,
) -> tuple[list[str], list[dict]]:
    """پاکسازی تکراری‌ها، اعتبارسنجی ساختار و در صورت فعال بودن، تست اتصال TCP."""
    unique_cfgs = deduplicate_configs(configs)
    valid_cfgs: list[str] = []
    report: list[dict] = []

    for cfg in unique_cfgs:
        fmt_ok, fmt_msg = validate_config_structure(cfg)
        if not fmt_ok:
            report.append({"config": cfg, "ok": False, "reason": fmt_msg})
            continue
        if run_connectivity_test:
            conn_ok, conn_msg = await test_config_connectivity(cfg, timeout=3.0)
            if not conn_ok:
                report.append({"config": cfg, "ok": False, "reason": conn_msg})
                continue
            report.append({"config": cfg, "ok": True, "reason": conn_msg})
        else:
            report.append({"config": cfg, "ok": True, "reason": "فقط ساختار بررسی شد (تست اتصال غیرفعال)"})
        valid_cfgs.append(cfg)

    return valid_cfgs, report


def rename_config(cfg: str, new_name: str) -> str:
    """تغییر نام نمایشی کانفیگ بدون دستکاری اطلاعات فنی سرور/پورت/کلید."""
    clean_name = new_name.strip()
    if not clean_name:
        return cfg
    c = cfg.strip()
    lower = c.lower()
    if lower.startswith("vmess://"):
        data = _decode_vmess_json(c)
        if data:
            data["ps"] = clean_name
            return _encode_vmess_json(data)
        return c

    if any(lower.startswith(p) for p in CONFIG_PREFIXES):
        base = c.split("#", 1)[0]
        return f"{base}#{quote(clean_name, safe='-_@| ')}"
    return c


def apply_custom_post_name(
    text: str | None,
    configs: list[str] | None,
    new_name: str,
    old_names: list[str] | None = None,
) -> tuple[str, list[str]]:
    """جایگزینی نام دلخواه در متن (برای نام‌های قدیمی مشخص‌شده) و نام کانفیگ‌ها."""
    out_text = text or ""
    clean_new = (new_name or "").strip()
    out_configs = list(configs or [])

    if clean_new:
        if old_names:
            for old in old_names:
                o = old.strip()
                if o:
                    out_text = re.sub(re.escape(o), clean_new, out_text, flags=re.IGNORECASE)
        out_configs = [rename_config(c, new_name=clean_new) for c in out_configs]

    return out_text.strip(), out_configs


def check_blacklist(
    text: str | None,
    configs: list[str] | None,
    blacklist_words: list[str],
) -> tuple[bool, str | None]:
    """بررسی وجود کلمات ممنوعه در متن یا کانفیگ‌ها. خروجی: (آیا رد شود، کلمه یافت‌شده)."""
    if not blacklist_words:
        return False, None
    haystack_parts = [strip_html_tags(text or "")]
    if configs:
        haystack_parts.extend(configs)
    haystack = "\n".join(haystack_parts).lower()

    for w in blacklist_words:
        cw = w.strip().lower()
        if cw and cw in haystack:
            return True, w.strip()
    return False, None


def compute_content_hash(text: str | None, configs: list[str] | None) -> str:
    """محاسبه هش یکتا از محتوای اصلی جهت جلوگیری از انتشار تکراری."""
    norm_cfgs = sorted(config_identity_key(c) for c in (configs or []) if c.strip())
    norm_text = re.sub(r"\s+", " ", strip_html_tags(text or "")).strip().lower()
    payload = "|".join(norm_cfgs) + "::" + norm_text
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()

