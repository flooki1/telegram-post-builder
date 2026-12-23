# -*- coding: utf-8 -*-
import asyncio
import os
import sys

# Ensure UTF-8 output
sys.stdout.reconfigure(encoding="utf-8")

from database import init_db, get_setting, set_setting, log_post, get_recent_posts
from utils import escape_md, escape_code, build_proxy_block, build_caption, caption_too_long
from keyboards import (
    main_menu_kb,
    media_ask_kb,
    media_confirm_kb,
    text_ask_kb,
    text_confirm_kb,
    proxy_ask_kb,
    proxy_confirm_kb,
    preview_kb,
)
from states import PostStates
from handlers.common import IsAdmin
from handlers import common, post_builder

async def test_utils():
    print("Testing Utils...")
    from utils import format_text_to_html, parse_proxies_to_html
    
    # 1. Test markdown link conversion to HTML
    sample_text = "⚡️🚀 [Config vip](https://t.me/example_support)| خرید اشتراک\n[1234567890]@example_channel| کانال ما"
    formatted = format_text_to_html(sample_text)
    assert '<a href="https://t.me/example_support">Config vip</a>' in formatted
    assert "[1234567890]" in formatted
    assert "@example_channel" in formatted
    
    # 2. Test Proxy formatting (Pure Hyperlinks, no decorative lines or header)
    sample_proxies = (
        "[پروکسی](https://t.me/proxy?server=s1&port=443&secret=1) | [پروکسی](https://t.me/proxy?server=s2&port=443&secret=2)\n"
        "[پروکسی](https://t.me/proxy?server=s3&port=443&secret=3)"
    )
    proxies_list = parse_proxies_to_html(sample_proxies)
    block = build_proxy_block(proxies_list)
    assert "━━━━━━━━━━━━━━" not in block
    assert "پروکسی‌های جدید" not in block
    assert '<a href="https://t.me/proxy?server=s1&port=443&secret=1">پروکسی</a>' in block
    assert '<a href="https://t.me/proxy?server=s2&port=443&secret=2">پروکسی</a>' in block

    # 3. Test raw proxy URLs auto-grouping 3 per line
    raw_urls = (
        "https://t.me/proxy?server=p1&port=443&secret=1\n"
        "https://t.me/proxy?server=p2&port=443&secret=2\n"
        "https://t.me/proxy?server=p3&port=443&secret=3\n"
        "https://t.me/proxy?server=p4&port=443&secret=4"
    )
    grouped_proxies = parse_proxies_to_html(raw_urls)
    assert len(grouped_proxies) == 2  # 3 in first line, 1 in second line
    assert " | " in grouped_proxies[0]
    assert '<a href="https://t.me/proxy?server=p1&port=443&secret=1">پروکسی</a>' in grouped_proxies[0]

    # 4. Test HTML already hyperlinked (from Telegram copy/paste)
    tg_html = '<a href="https://t.me/proxy?server=s5&port=443&secret=5">پروکسی</a> | <a href="https://t.me/proxy?server=s6&port=443&secret=6">پروکسی</a>'
    parsed_tg = parse_proxies_to_html(tg_html)
    assert '<a href="https://t.me/proxy?server=s5&port=443&secret=5">پروکسی</a>' in parsed_tg[0]

    # 5. Caption combination with footer (clean, each line of footer is a blockquote with hyperlinks)
    caption = build_caption("پست جدید", proxies_list, footer=sample_text)
    assert "پست جدید" in caption
    assert "━━━━━━━━━━━━━━" not in caption
    assert "<blockquote>" in caption
    assert '<a href="https://t.me/example_support">Config vip</a>' in caption
    assert caption.count("<blockquote>") >= 2  # Each line of footer is quoted

    # 5.1. Test format_footer_to_html directly with hyperlinks and ampersands
    from utils import format_footer_to_html, clean_reactions_from_text
    test_ft = "🆔 کانال: [کانال ما](https://t.me/test?a=1&b=2)\n🌐 وبسایت: <a href=\"https://example.com\">سایت</a>"
    quoted_ft = format_footer_to_html(test_ft)
    assert "<blockquote>🆔 کانال: <a href=\"https://t.me/test?a=1&amp;b=2\">کانال ما</a></blockquote>" in quoted_ft
    assert "<blockquote>🌐 وبسایت: <a href=\"https://example.com\">سایت</a></blockquote>" in quoted_ft

    # 5.2. Test reaction removal from text
    text_with_rx = "متن اصلی پست اینجاست\nتوضیحات بیشتر در خط دوم\n🔥 12  👍 45  ❤️ 9\nپایان متن"
    cleaned_rx = clean_reactions_from_text(text_with_rx)
    assert "متن اصلی پست اینجاست" in cleaned_rx
    assert "توضیحات بیشتر در خط دوم" in cleaned_rx
    assert "پایان متن" in cleaned_rx
    assert "🔥 12" not in cleaned_rx
    assert "👍 45" not in cleaned_rx
    
    # 5.3. Caption limits
    assert not caption_too_long("a" * 1024, has_media=True)
    assert caption_too_long("a" * 1025, has_media=True)
    assert not caption_too_long("a" * 4096, has_media=False)
    assert caption_too_long("a" * 4097, has_media=False)
    # 6. Test expandable blockquote for collapsed config
    from utils import build_config_block, clean_channel_ads
    cfg_sample = ["vless://uuid@server:443?security=reality#my-node"]
    cfg_block = build_config_block(cfg_sample)
    assert "<blockquote expandable>" in cfg_block
    assert "<code>" in cfg_block
    assert "vless://uuid@server:443" in cfg_block

    # 7. Test cleaning channel ads and IDs and reactions
    ad_text = "سلام دوستان این خبر فوری است\n@example_post_channel_1\nhttps://t.me/example_post_channel_1\n👍 1.5K  ❤️ 220\nبه کانال ما بپیوندید\nپایان خبر"
    cleaned = clean_channel_ads(ad_text, ["example_post_channel_1"])
    assert "@example_post_channel_1" not in cleaned
    assert "https://t.me/example_post_channel_1" not in cleaned
    assert "👍 1.5K" not in cleaned
    assert "سلام دوستان این خبر فوری است" in cleaned
    assert "پایان خبر" in cleaned

    # 8. Test crawler HTML parsing does not leak reactions into text and parses emoji reactions
    from crawler import parse_posts_from_html, _parse_number_with_suffix
    assert _parse_number_with_suffix("🤣835") == 835
    assert _parse_number_with_suffix("❤️ 1.2K") == 1200
    assert _parse_number_with_suffix("🤣2.62K") == 2620
    assert _parse_number_with_suffix("57.5K") == 57500

    mock_html = '''
    <div class="tgme_widget_message_wrap">
      <div class="tgme_widget_message" data-post="testchannel/100">
        <div class="tgme_widget_message_bubble">
          <div class="tgme_widget_message_text js-message_text">متن تست پست وب</div>
          <div class="tgme_widget_message_reactions">
            <span class="tgme_reaction"><i class="emoji"><b>🤣</b></i>2.62K</span>
          </div>
          <div class="tgme_widget_message_footer js-message_footer">
            <span class="tgme_widget_message_views">1.2K</span>
          </div>
        </div>
      </div>
    </div>
    '''
    crawled = parse_posts_from_html(mock_html, "testchannel")
    assert len(crawled) == 1
    assert crawled[0]["reactions"] == 2620
    assert crawled[0]["text"] == "متن تست پست وب"
    assert "2.62K" not in crawled[0]["text"]

    # 9. Test advanced ad, empty frame, and reaction cleaning
    sample_user_1 = (
        "گر طبیبانه بیایی به سرِ بالینم...\n\n"
        "به دو عالم ندهم لذت بیماری را🥰\n\n"
        "❤🔥245💔76😭35👎3👍2"
    )
    cl1 = clean_channel_ads(sample_user_1)
    assert "245" not in cl1
    assert "گر طبیبانه بیایی" in cl1

    sample_user_2 = (
        "🔴دانشمندا : برای اینکه بفهمید خودارضایی چقد کار زشتیه...\n\n"
        "🎓『  』\n"
        "🤣2.62K👍259😐115🗿29❤️21💔18🔥6🙏5🆒2😍1👀1"
    )
    cl2 = clean_channel_ads(sample_user_2)
    assert "『" not in cl2
    assert "2.62K" not in cl2
    assert "دانشمندا" in cl2

    sample_user_3 = (
        "سلاطین شب جمعه چگونه میگذرد؟\n\n"
        "      This media is not supported in your browser\n"
        "      VIEW IN TELEGRAM\n\n"
        "  0:39"
    )
    cl3 = clean_channel_ads(sample_user_3)
    assert "This media is not supported" not in cl3
    assert "VIEW IN TELEGRAM" not in cl3
    assert "0:39" not in cl3
    assert "سلاطین شب جمعه چگونه میگذرد؟" in cl3

    sample_user_4 = (
        "شغل مورد علاقم:\n\n"
        "🤣194😍27🌭18❤️8👍3"
    )
    cl4 = clean_channel_ads(sample_user_4)
    assert "194" not in cl4
    assert "شغل مورد علاقم:" in cl4

    print("✓ Utils tests passed!")

async def test_database():
    print("Testing Database...")
    await init_db()
    await set_setting("test_key", "test_val")
    assert await get_setting("test_key") == "test_val"
    await set_setting("test_key", "updated_val")
    assert await get_setting("test_key") == "updated_val"
    
    # Test Auto Mode DB settings
    from database import (
        is_auto_mode_enabled,
        set_auto_mode,
        get_auto_interval,
        set_auto_interval,
        get_post_channels,
        add_post_channel,
        remove_post_channel,
        get_proxy_channels,
        add_proxy_channel,
        remove_proxy_channel,
        is_post_processed,
        mark_post_processed,
    )
    await set_auto_mode(True)
    assert await is_auto_mode_enabled() is True
    await set_auto_mode(False)
    assert await is_auto_mode_enabled() is False

    await set_auto_interval(25)
    assert await get_auto_interval() == 25
    await set_auto_interval(15)
    assert await get_auto_interval() == 15

    # Channels
    post_channels = await get_post_channels()
    assert len(post_channels) > 0
    assert "example_post_channel_1" in post_channels

    await add_post_channel("@test_new_ch")
    assert "test_new_ch" in await get_post_channels()
    await remove_post_channel("test_new_ch")
    assert "test_new_ch" not in await get_post_channels()

    # Processed posts
    import time
    test_pid = f"sample_ch/{time.time()}"
    assert await is_post_processed(test_pid) is False
    await mark_post_processed(test_pid)
    assert await is_post_processed(test_pid) is True

    await log_post(
        admin_id=123456,
        channel_id="@test",
        channel_message_id=99,
        media_type="photo",
        media_ref=[{"type": "photo", "file_id": "abc"}],
        post_text="Test text",
        proxies=["proxy1", "proxy2"],
        configs=["vless://test"]
    )
    posts = await get_recent_posts(1)
    assert len(posts) >= 1
    assert posts[0]["admin_id"] == 123456
    assert posts[0]["channel_id"] == "@test"

    # Test used proxies tracking
    from database import get_used_proxy_urls, mark_proxy_used, mark_proxies_used
    p_test = "https://t.me/proxy?server=test1&port=443&secret=1"
    assert p_test not in await get_used_proxy_urls()
    await mark_proxy_used(p_test)
    assert p_test in await get_used_proxy_urls()

    p_list = [
        "https://t.me/proxy?server=test2&port=443&secret=2",
        "https://t.me/proxy?server=test3&port=443&secret=3",
    ]
    await mark_proxies_used(p_list)
    used_set = await get_used_proxy_urls()
    assert "https://t.me/proxy?server=test2&port=443&secret=2" in used_set
    assert "https://t.me/proxy?server=test3&port=443&secret=3" in used_set

    # Test post exclusion in find_best_auto_post
    from crawler import find_best_auto_post
    # Should safely accept exclude_post_ids parameter
    await find_best_auto_post(limit_per_channel=1, exclude_post_ids={"dummy/123"})

    print("✓ Database tests passed!")

def test_keyboards():
    print("Testing Keyboards...")
    from keyboards import auto_menu_kb, channel_list_kb, auto_post_review_kb, interval_settings_kb
    kb1 = main_menu_kb()
    assert kb1.keyboard[0][0].text == "➕ ساخت پست"
    
    auto_kb = auto_menu_kb(True, 15)
    assert len(auto_kb.inline_keyboard) >= 4

    ch_kb = channel_list_kb(["ch1", "ch2"], "post")
    assert len(ch_kb.inline_keyboard) >= 2

    rev_kb = auto_post_review_kb()
    assert len(rev_kb.inline_keyboard) >= 3

    int_kb = interval_settings_kb()
    assert len(int_kb.inline_keyboard) >= 2

    kb2 = preview_kb()
    callbacks = [btn.callback_data for row in kb2.inline_keyboard for btn in row]
    assert "publish" in callbacks
    assert "edit_media" in callbacks
    assert "edit_text" in callbacks
    assert "edit_proxy" in callbacks
    assert "cancel" in callbacks
    print("✓ Keyboard tests passed!")

async def main():
    await test_utils()
    await test_database()
    test_keyboards()
    print("\nAll unit tests passed successfully!")

if __name__ == "__main__":
    asyncio.run(main())

