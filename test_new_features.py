# -*- coding: utf-8 -*-
import asyncio
import base64
import json
import os
import sys
import tempfile

sys.stdout.reconfigure(encoding="utf-8")

# استفاده از دیتابیس موقت ایزوله برای تست کامل بدون دستکاری دیتابیس اصلی
_TMP_DB = os.path.join(tempfile.gettempdir(), "test_post_builder_suite.db")
if os.path.exists(_TMP_DB):
    os.remove(_TMP_DB)
os.environ["DB_PATH"] = _TMP_DB

import config
config.DB_PATH = _TMP_DB

import database as db
db.DB_PATH = _TMP_DB

from utils import (
    apply_custom_post_name,
    check_blacklist,
    compute_content_hash,
    deduplicate_configs,
    extract_post_elements,
    filter_and_test_configs,
    fit_caption_for_telegram,
    is_valid_proxy_url,
    parse_proxies_to_html,
    rename_config,
    select_newest_proxies,
    validate_config_structure,
)
from handlers import auto_pilot
from keyboards import (
    auto_menu_kb,
    blacklist_kb,
    feature_toggles_kb,
    interval_settings_kb,
    name_settings_kb,
    proxy_settings_kb,
    queue_kb,
    reports_kb,
)


async def test_1_and_2_proxy_debug_and_count():
    print("1 & 2. Testing Proxy Debug, Validation, Deduplication & Custom Count...")
    # باگ قدیمی: وجود <br/> یا </a> بعد از لینک پروکسی نباید وارد URL شود
    dirty_html = (
        '<a href="https://t.me/proxy?server=1.1.1.1&amp;port=443&amp;secret=dd000000000000000000000000000000">پروکسی</a><br/>'
        'tg://proxy?server=1.1.1.1&port=443&secret=dd000000000000000000000000000000<br/>'
        'https://t.me/proxy?server=bad_no_port<br/>'
        'https://t.me/proxy?server=2.2.2.2&port=99999&secret=dd1111111111111111<br/>'
    )
    parsed = parse_proxies_to_html(dirty_html)
    assert len(parsed) == 1
    assert "<br" not in parsed[0]
    assert "bad_no_port" not in parsed[0]
    assert "99999" not in parsed[0]
    assert parsed[0].count("پروکسی") == 1  # تکراری tg:// و t.me ادغام شده

    assert is_valid_proxy_url("https://t.me/proxy?server=1.2.3.4&port=443&secret=dd1234567890")
    assert not is_valid_proxy_url("https://t.me/proxy?server=1.2.3.4&port=443")  # بدون secret
    assert not is_valid_proxy_url("https://t.me/proxy?server=1.2.3.4&port=70000&secret=dd1234567890")  # پورت نامعتبر

    # تست خط طولانی پروکسی (>250 کاراکتر) در extract_post_elements
    long_proxy_line = " | ".join(
        f"https://t.me/proxy?server=10.0.0.{i}&port=443&secret=dd000000000000000{i}"
        for i in range(1, 8)
    )
    txt, cfgs, prxs = extract_post_elements(f"متن پست تست\n{long_proxy_line}")
    assert "10.0.0.1" not in txt
    assert len(prxs) == 3  # 7 proxies -> 3 rows (3, 3, 1)

    # تست تعداد دلخواه پروکسی (5, 10, 15, 20)
    candidates = [
        (f"https://t.me/proxy?server=5.5.5.{i}&port=443&secret=dd0000000000000{i:02d}", float(1000 + i))
        for i in range(1, 26)
    ]
    for cnt in (5, 10, 15, 20):
        await db.set_proxy_count(cnt)
        assert await db.get_proxy_count() == cnt
        sel = select_newest_proxies(candidates, used_proxies=set(), count=cnt)
        total_links = sum(row.count("<a ") for row in sel)
        assert total_links == cnt, f"Expected {cnt}, got {total_links}"

    # تست محدودیت 1024 کاراکتر تلگرام با مدیا و 20 پروکسی
    sel20 = select_newest_proxies(candidates, used_proxies=set(), count=20)
    cap, overflow = fit_caption_for_telegram(
        text="متن کوتاه",
        proxies=sel20,
        footer="کانال ما",
        configs=["vless://uuid@1.2.3.4:443#node"],
        has_media=True,
    )
    assert len(cap) <= 1024
    assert overflow is not None and overflow.count("<a ") == 20

    # تست رفتار کمبود پروکسی (skip vs available vs reuse)
    few = candidates[:2]
    assert len(select_newest_proxies(few, used_proxies=set(), count=5, shortage_mode="skip")) == 0
    assert len(select_newest_proxies(few, used_proxies=set(), count=5, shortage_mode="available")) == 1
    used_set = {few[0][0]}
    reused = select_newest_proxies(few, used_proxies=used_set, count=2, shortage_mode="reuse")
    assert sum(r.count("<a ") for r in reused) == 2
    print("✓ Tests 1 & 2 passed!")


async def test_3_and_9_latest_sync_and_queue():
    print("3 & 9. Testing Latest Config Sync, Replacement & Queue...")
    await db.init_db()
    # شبیه‌سازی دو پست از یک منبع: پست اول جایگزین می‌شود با پست دوم
    h1 = compute_content_hash("پست ۱", ["vless://u1@s1.com:443#n1"])
    q1 = await db.upsert_queue_post(
        source_channel="ch_src",
        post_id="ch_src/100",
        content_hash=h1,
        raw_text="پست ۱",
        clean_text="پست ۱",
        configs=["vless://u1@s1.com:443#n1"],
        proxies=[],
        status="ready",
        replace_existing_for_source=True,
    )
    assert q1 > 0

    h2 = compute_content_hash("پست ۲ جدیدتر", ["vless://u2@s2.com:443#n2"])
    q2 = await db.upsert_queue_post(
        source_channel="ch_src",
        post_id="ch_src/101",
        content_hash=h2,
        raw_text="پست ۲ جدیدتر",
        clean_text="پست ۲ جدیدتر",
        configs=["vless://u2@s2.com:443#n2"],
        proxies=[],
        status="ready",
        replace_existing_for_source=True,
    )
    assert q2 > 0
    queue_items = await db.get_queue_posts(limit=10)
    ready_for_src = [x for x in queue_items if x["source_channel"] == "ch_src" and x["status"] == "ready"]
    assert len(ready_for_src) == 1
    assert ready_for_src[0]["post_id"] == "ch_src/101"

    # شبیه‌سازی انتشار و جلوگیری از انتشار تکراری
    await db.update_queue_post_status(q2, "published")
    assert await db.is_content_hash_published(h2) is True
    print("✓ Tests 3 & 9 passed!")


async def test_4_custom_name_and_caption():
    print("4. Testing Custom Post Name & Config Renaming...")
    vless = "vless://11111111-1111-1111-1111-111111111111@example.com:443?security=tls#OldChannel"
    vmess_obj = {"v": "2", "ps": "OldVmess", "add": "1.2.3.4", "port": "443", "id": "abcd", "net": "ws"}
    vmess = "vmess://" + base64.b64encode(json.dumps(vmess_obj).encode()).decode()

    new_txt, new_cfgs = apply_custom_post_name(
        "کانفیگ اختصاصی OldChannel آماده است",
        [vless, vmess],
        new_name="MyBrand",
        old_names=["OldChannel"],
    )
    assert "MyBrand" in new_txt and "OldChannel" not in new_txt
    assert new_cfgs[0].startswith("vless://11111111-1111-1111-1111-111111111111@example.com:443?security=tls#MyBrand")
    decoded_vmess = json.loads(base64.b64decode(new_cfgs[1][8:] + "==").decode())
    assert decoded_vmess["ps"] == "MyBrand"
    assert decoded_vmess["add"] == "1.2.3.4" and decoded_vmess["id"] == "abcd"
    print("✓ Test 4 passed!")


async def test_5_blacklist():
    print("5. Testing Blacklist System...")
    await db.add_blacklist_word("تبلیغ_ممنوع")
    words = await db.get_blacklist_words()
    assert "تبلیغ_ممنوع" in words
    blocked, matched = check_blacklist("این متن دارای تبلیغ_ممنوع است", [], words)
    assert blocked is True and matched == "تبلیغ_ممنوع"

    ver = await db.get_blacklist_version()
    await db.upsert_queue_post(
        source_channel="ch_bl",
        post_id="ch_bl/50",
        content_hash="h_bl",
        raw_text="تبلیغ_ممنوع",
        clean_text="تبلیغ_ممنوع",
        configs=[],
        proxies=[],
        status="rejected",
        reject_reason="کلمه ممنوعه: تبلیغ_ممنوع",
        blacklist_version=ver,
        replace_existing_for_source=False,
    )
    assert await db.is_post_rejected_for_current_rules("ch_bl/50", ver) is True
    await db.remove_blacklist_word("تبلیغ_ممنوع")
    new_ver = await db.get_blacklist_version()
    assert new_ver > ver
    assert await db.is_post_rejected_for_current_rules("ch_bl/50", new_ver) is False
    print("✓ Test 5 passed!")


async def test_6_and_7_scheduler_and_toggles_persistence():
    print("6 & 7. Testing Scheduler, Feature Toggles & Restart Persistence...")
    await db.set_scheduler_state("running")
    await db.set_auto_interval(30)
    await db.set_feature_flag("add_proxies_enabled", False)
    await db.set_feature_flag("blacklist_enabled", True)
    await db.set_feature_flag("config_test_enabled", False)

    # شبیه‌سازی restart با init_db مجدد
    await db.init_db()
    assert await db.get_scheduler_state() == "running"
    assert await db.get_auto_interval() == 30
    assert await db.get_feature_flag("add_proxies_enabled") is False
    assert await db.get_feature_flag("blacklist_enabled") is True
    assert await db.get_feature_flag("config_test_enabled") is False

    await db.set_scheduler_state("paused")
    assert await db.get_scheduler_state() == "paused"
    await db.set_scheduler_state("stopped")
    assert await db.get_scheduler_state() == "stopped"
    print("✓ Tests 6 & 7 passed!")


async def test_8_config_validation_and_connectivity():
    print("8. Testing Config Validation, Duplicate Detection & Real TCP Test...")
    # راه‌اندازی سرور TCP لوکال موقت برای تست اتصال واقعی
    server = await asyncio.start_server(lambda r, w: w.close(), "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]

    reachable_vless = f"vless://11111111-1111-1111-1111-111111111111@127.0.0.1:{port}?security=none#OK"
    dup_vless = f"vless://11111111-1111-1111-1111-111111111111@127.0.0.1:{port}?security=none#RenamedDup"
    broken_vless = "vless://@127.0.0.1:443"
    unreachable_vless = "vless://11111111-1111-1111-1111-111111111111@127.0.0.1:59999?security=none#Dead"

    assert validate_config_structure(broken_vless)[0] is False
    deduped = deduplicate_configs([reachable_vless, dup_vless])
    assert len(deduped) == 1

    valid_cfgs, report = await filter_and_test_configs(
        [reachable_vless, dup_vless, broken_vless, unreachable_vless],
        run_connectivity_test=True,
    )
    server.close()
    await server.wait_closed()

    assert len(valid_cfgs) == 1
    assert valid_cfgs[0] == reachable_vless
    print("✓ Test 8 passed!")


async def test_10_reports_and_keyboards():
    print("10. Testing Reports & New Keyboards...")
    await db.log_activity("proxy_fetch", "test", count=10)
    await db.log_activity("proxy_error", "timeout", source="example_proxy_channel_1")
    rep = await db.get_report_summary()
    assert rep["proxies_added"] >= 10
    assert len(rep["recent_errors"]) >= 1

    assert auto_menu_kb(True, 30, "running", 10).inline_keyboard
    assert interval_settings_kb().inline_keyboard
    assert feature_toggles_kb(await db.get_all_feature_flags()).inline_keyboard
    assert proxy_settings_kb(10, "available").inline_keyboard
    assert name_settings_kb(["old"]).inline_keyboard
    assert blacklist_kb(["bad"]).inline_keyboard
    assert queue_kb().inline_keyboard
    assert reports_kb().inline_keyboard
    print("✓ Test 10 passed!")


async def main():
    try:
        await db.init_db()
        await test_1_and_2_proxy_debug_and_count()
        await test_3_and_9_latest_sync_and_queue()
        await test_4_custom_name_and_caption()
        await test_5_blacklist()
        await test_6_and_7_scheduler_and_toggles_persistence()
        await test_8_config_validation_and_connectivity()
        await test_10_reports_and_keyboards()
        print("\n🎉 ALL NEW FEATURE TESTS PASSED SUCCESSFULLY!")
    finally:
        await db.close_db()


if __name__ == "__main__":
    asyncio.run(main())
