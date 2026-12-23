# -*- coding: utf-8 -*-
import asyncio
import sys
from datetime import datetime, timezone
from typing import Any

sys.stdout.reconfigure(encoding="utf-8")

from aiogram import Bot, Dispatcher
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    CallbackQuery,
    Chat,
    Message,
    PhotoSize,
    Update,
    User,
)

from config import ADMIN_IDS
from database import close_db, init_db, get_setting, set_setting
from handlers import common, post_builder

admin_id = next(iter(ADMIN_IDS)) if ADMIN_IDS else 111111111
non_admin_id = 999999999

class MockBot(Bot):
    id: int = 123456789

    def __init__(self, **kwargs):
        super().__init__(token="123456789:AAExampleTokenHere", **kwargs)
        self.sent_actions: list[dict[str, Any]] = []

    async def __call__(self, method: Any, *args: Any, **kwargs: Any) -> Any:
        m_name = type(method).__name__
        data = {k: v for k, v in method.__dict__.items() if not k.startswith("_")}
        data["method_name"] = m_name
        self.sent_actions.append(data)
        
        chat_id = data.get("chat_id", admin_id)
        chat = Chat(id=int(chat_id) if str(chat_id).lstrip("-").isdigit() else 1, type="channel" if str(chat_id).startswith("-100") else "private")
        
        caption_val = data.get("caption", "")
        if m_name == "SendMediaGroup" and data.get("media"):
            caption_val = getattr(data["media"][0], "caption", "") or ""
            msg = Message(
                message_id=len(self.sent_actions),
                date=datetime.now(timezone.utc),
                chat=chat,
                caption=caption_val,
            )
            return [msg]

        return Message(
            message_id=len(self.sent_actions),
            date=datetime.now(timezone.utc),
            chat=chat,
            text=data.get("text", ""),
            caption=caption_val,
        )

    def get_last_message_text(self) -> str:
        for action in reversed(self.sent_actions):
            if action.get("method_name") in ("SendMessage", "SendPhoto", "SendVideo", "SendAnimation", "SendDocument"):
                return action.get("text") or action.get("caption") or ""
            if action.get("method_name") == "SendMediaGroup" and action.get("media"):
                return getattr(action["media"][0], "caption", "") or ""
        return ""


async def run_flow_tests():
    await init_db()
    dp = Dispatcher(storage=MemoryStorage())
    dp.include_router(post_builder.router)
    dp.include_router(common.router)
    dp.include_router(common.guard_router)

    bot = MockBot()

    print("\n--- Test 1: Non-Admin Access Control ---")
    attacker = User(id=non_admin_id, is_bot=False, first_name="Stranger")
    chat = Chat(id=non_admin_id, type="private")
    
    # 1. Non-admin sends /start
    msg1 = Message(message_id=1, date=datetime.now(timezone.utc), chat=chat, from_user=attacker, text="/start")
    await dp.feed_update(bot=bot, update=Update(update_id=1, message=msg1))
    reply = bot.get_last_message_text()
    print("Non-admin /start reply:", reply)
    assert "⛔️" in reply, "Non-admin was not blocked on /start"

    # 2. Non-admin sends '➕ ساخت پست'
    msg2 = Message(message_id=2, date=datetime.now(timezone.utc), chat=chat, from_user=attacker, text="➕ ساخت پست")
    await dp.feed_update(bot=bot, update=Update(update_id=2, message=msg2))
    reply = bot.get_last_message_text()
    print("Non-admin '➕ ساخت پست' reply:", reply)
    assert "⛔️" in reply, "Security vulnerability: Non-admin entered wizard!"
    print("✓ Non-admin successfully blocked from post builder!")

    print("\n--- Test 2: Admin Commands ---")
    admin = User(id=admin_id, is_bot=False, first_name="Admin")
    admin_chat = Chat(id=admin_id, type="private")
    
    # Admin /start
    msg_start = Message(message_id=3, date=datetime.now(timezone.utc), chat=admin_chat, from_user=admin, text="/start")
    await dp.feed_update(bot=bot, update=Update(update_id=3, message=msg_start))
    assert "خوش آمدید" in bot.get_last_message_text()

    # Admin /setchannel
    msg_chan = Message(message_id=4, date=datetime.now(timezone.utc), chat=admin_chat, from_user=admin, text="/setchannel @my_cool_channel")
    await dp.feed_update(bot=bot, update=Update(update_id=4, message=msg_chan))
    chan_setting = await get_setting("channel_id")
    assert chan_setting == "@my_cool_channel"

    # Admin /status
    msg_status = Message(message_id=5, date=datetime.now(timezone.utc), chat=admin_chat, from_user=admin, text="/status")
    await dp.feed_update(bot=bot, update=Update(update_id=5, message=msg_status))
    assert "@my_cool_channel" in bot.get_last_message_text()
    print("✓ Admin commands passed!")

    print("\n--- Test 3: Admin Post Builder Flow (With Photo & Config & Proxy) ---")
    cb_dummy_msg = Message(message_id=99, date=datetime.now(timezone.utc), chat=admin_chat, from_user=admin, text="dummy")
    
    # 1. Start wizard
    msg_build = Message(message_id=6, date=datetime.now(timezone.utc), chat=admin_chat, from_user=admin, text="➕ ساخت پست")
    await dp.feed_update(bot=bot, update=Update(update_id=6, message=msg_build))
    assert "رسانه‌" in bot.get_last_message_text()

    # 2. Send Photo
    photo = [PhotoSize(file_id="photo_123", file_unique_id="u123", width=100, height=100)]
    msg_photo = Message(message_id=7, date=datetime.now(timezone.utc), chat=admin_chat, from_user=admin, photo=photo)
    await dp.feed_update(bot=bot, update=Update(update_id=7, message=msg_photo))
    assert "عکس دریافت شد" in bot.get_last_message_text()

    # 3. Confirm Media
    cb_media = CallbackQuery(id="cb1", from_user=admin, chat_instance="1", message=cb_dummy_msg, data="media_confirm")
    await dp.feed_update(bot=bot, update=Update(update_id=8, callback_query=cb_media))
    assert "متن اصلی" in bot.get_last_message_text()

    # 4. Admin sends invalid input (e.g. photo instead of text)
    msg_inv_text = Message(message_id=9, date=datetime.now(timezone.utc), chat=admin_chat, from_user=admin, photo=photo)
    await dp.feed_update(bot=bot, update=Update(update_id=9, message=msg_inv_text))
    assert "لطفاً متن اصلی را به‌صورت پیام متنی" in bot.get_last_message_text()
    print("✓ Invalid input handling in waiting_text passed!")

    # 5. Send Text
    msg_text = Message(message_id=10, date=datetime.now(timezone.utc), chat=admin_chat, from_user=admin, text="پست تست با تصویر!")
    await dp.feed_update(bot=bot, update=Update(update_id=10, message=msg_text))
    assert "پست تست با تصویر!" in bot.get_last_message_text()

    # 6. Confirm Text -> Goes to Config step
    cb_text = CallbackQuery(id="cb2", from_user=admin, chat_instance="1", message=cb_dummy_msg, data="text_confirm")
    await dp.feed_update(bot=bot, update=Update(update_id=11, callback_query=cb_text))
    assert "کانفیگ" in bot.get_last_message_text()

    # 7. Send Configs
    sample_config = "vless://abcd-1234@server.com:443?security=tls#FreeWorld\nvmess://xyz-9876@server2.com:443#VIP"
    msg_config = Message(message_id=12, date=datetime.now(timezone.utc), chat=admin_chat, from_user=admin, text=sample_config)
    await dp.feed_update(bot=bot, update=Update(update_id=12, message=msg_config))
    assert "<blockquote" in bot.get_last_message_text() and "<code>vless://" in bot.get_last_message_text()
    assert "<blockquote" in bot.get_last_message_text() and "<code>vmess://" in bot.get_last_message_text()

    # 8. Confirm Config -> Goes to Proxy step
    cb_config = CallbackQuery(id="cb_c1", from_user=admin, chat_instance="1", message=cb_dummy_msg, data="config_confirm")
    await dp.feed_update(bot=bot, update=Update(update_id=13, callback_query=cb_config))
    assert "پروکسی" in bot.get_last_message_text()

    # 9. Send Proxies
    msg_proxy = Message(message_id=14, date=datetime.now(timezone.utc), chat=admin_chat, from_user=admin, text="tg://proxy?server=1.1.1.1\nvless://uuid@host:443")
    await dp.feed_update(bot=bot, update=Update(update_id=14, message=msg_proxy))
    assert "پروکسی" in bot.get_last_message_text()
    assert "━━━━━━━━━━━━━━" not in bot.get_last_message_text()

    # 10. Confirm Proxies -> Preview
    cb_proxy = CallbackQuery(id="cb3", from_user=admin, chat_instance="1", message=cb_dummy_msg, data="proxy_confirm")
    await dp.feed_update(bot=bot, update=Update(update_id=15, callback_query=cb_proxy))
    assert any("پیش‌نمایش نهایی" in (a.get("text") or "") for a in bot.sent_actions)

    # 11. Publish
    cb_publish = CallbackQuery(id="cb4", from_user=admin, chat_instance="1", message=cb_dummy_msg, data="publish")
    await dp.feed_update(bot=bot, update=Update(update_id=16, callback_query=cb_publish))
    
    # Check that SendPhoto was called to channel with caption containing config in blockquote/code
    photo_calls = [a for a in bot.sent_actions if a.get("method_name") == "SendPhoto"]
    assert len(photo_calls) >= 1
    assert photo_calls[-1]["chat_id"] == "@my_cool_channel"
    assert "<blockquote" in photo_calls[-1]["caption"] and "<code>vless://" in photo_calls[-1]["caption"]
    assert "✅ پست با موفقیت در کانال منتشر شد." in bot.get_last_message_text()
    print("✓ Full photo + config + proxy post publish flow passed!")

    print("\n--- Test 4: Text-Only Post Flow (No Media, No Config, No Proxy) ---")
    # Start wizard
    await dp.feed_update(bot=bot, update=Update(update_id=17, message=msg_build))
    # Click 'بدون رسانه'
    cb_no_media = CallbackQuery(id="cb5", from_user=admin, chat_instance="1", message=cb_dummy_msg, data="media_none")
    await dp.feed_update(bot=bot, update=Update(update_id=18, callback_query=cb_no_media))
    assert "متن اصلی" in bot.get_last_message_text()

    # Send Text
    msg_text2 = Message(message_id=19, date=datetime.now(timezone.utc), chat=admin_chat, from_user=admin, text="اطلاعیه مهم بدون عکس")
    await dp.feed_update(bot=bot, update=Update(update_id=19, message=msg_text2))
    
    # Confirm Text -> waiting_config
    await dp.feed_update(bot=bot, update=Update(update_id=20, callback_query=cb_text))
    
    # Click 'بدون کانفیگ'
    cb_no_config = CallbackQuery(id="cb_nc", from_user=admin, chat_instance="1", message=cb_dummy_msg, data="config_none")
    await dp.feed_update(bot=bot, update=Update(update_id=21, callback_query=cb_no_config))
    assert "بدون کانفیگ" in bot.get_last_message_text()

    # Confirm config (empty) -> waiting_proxy
    await dp.feed_update(bot=bot, update=Update(update_id=22, callback_query=cb_config))

    # Click 'بدون پروکسی'
    cb_no_proxy = CallbackQuery(id="cb6", from_user=admin, chat_instance="1", message=cb_dummy_msg, data="proxy_none")
    await dp.feed_update(bot=bot, update=Update(update_id=23, callback_query=cb_no_proxy))
    assert "بدون پروکسی" in bot.get_last_message_text()
    
    # Confirm Proxy -> Preview
    await dp.feed_update(bot=bot, update=Update(update_id=24, callback_query=cb_proxy))
    
    # Publish Text-Only
    await dp.feed_update(bot=bot, update=Update(update_id=25, callback_query=cb_publish))
    send_msg_calls = [a for a in bot.sent_actions if a.get("method_name") == "SendMessage" and a.get("chat_id") == "@my_cool_channel"]
    assert len(send_msg_calls) >= 1
    assert "اطلاعیه مهم بدون عکس" in send_msg_calls[-1].get("text", "")
    print("✓ Text-only post flow passed!")

    print("\n--- Test 5: Empty Post Prevention ---")
    await set_setting("footer", "")
    await dp.feed_update(bot=bot, update=Update(update_id=26, message=msg_build))
    # No media
    await dp.feed_update(bot=bot, update=Update(update_id=27, callback_query=cb_no_media))
    # No text
    cb_no_text = CallbackQuery(id="cb7", from_user=admin, chat_instance="1", message=cb_dummy_msg, data="text_none")
    await dp.feed_update(bot=bot, update=Update(update_id=28, callback_query=cb_no_text))
    # Confirm text (empty)
    await dp.feed_update(bot=bot, update=Update(update_id=29, callback_query=cb_text))
    # No config
    await dp.feed_update(bot=bot, update=Update(update_id=30, callback_query=cb_no_config))
    # Confirm config (empty)
    await dp.feed_update(bot=bot, update=Update(update_id=31, callback_query=cb_config))
    # No proxy
    await dp.feed_update(bot=bot, update=Update(update_id=32, callback_query=cb_no_proxy))
    # Confirm proxy -> Preview
    await dp.feed_update(bot=bot, update=Update(update_id=33, callback_query=cb_proxy))
    assert "کاملاً خالی" in bot.get_last_message_text()

    print("\n--- Test 6: Button-Based Footer Settings Flow ---")
    # Click '✏️ تنظیم کپشن ثابت (Footer)'
    msg_footer_btn = Message(message_id=34, date=datetime.now(timezone.utc), chat=admin_chat, from_user=admin, text="✏️ تنظیم کپشن ثابت (Footer)")
    await dp.feed_update(bot=bot, update=Update(update_id=34, message=msg_footer_btn))
    assert "تنظیم کپشن ثابت" in bot.get_last_message_text()
    
    # Send footer text with Quote and markdown link
    sample_footer = "<blockquote>⚡️🚀 [Config vip](https://t.me/example_support)| خرید اشتراک</blockquote>\n[1234567890]@example_channel| کانال ما"
    msg_footer_text = Message(message_id=35, date=datetime.now(timezone.utc), chat=admin_chat, from_user=admin, text=sample_footer)
    await dp.feed_update(bot=bot, update=Update(update_id=35, message=msg_footer_text))
    assert "کپشن ثابت با موفقیت ذخیره شد" in bot.get_last_message_text()
    
    saved_footer = await get_setting("footer")
    assert "Config vip" in saved_footer
    assert "@example_channel" in saved_footer
    print("✓ Button-based footer setting flow passed!")

    print("\n--- Test 7: Document/File Media Flow ---")
    from aiogram.types import Document
    doc = Document(file_id="doc_xyz_99", file_unique_id="udoc99", file_name="openvpn_config.ovpn")
    await dp.feed_update(bot=bot, update=Update(update_id=36, message=msg_build))
    msg_doc = Message(message_id=37, date=datetime.now(timezone.utc), chat=admin_chat, from_user=admin, document=doc)
    await dp.feed_update(bot=bot, update=Update(update_id=37, message=msg_doc))
    assert "openvpn_config.ovpn" in bot.get_last_message_text()
    # Confirm media
    await dp.feed_update(bot=bot, update=Update(update_id=38, callback_query=cb_media))
    # No text
    await dp.feed_update(bot=bot, update=Update(update_id=39, callback_query=cb_no_text))
    await dp.feed_update(bot=bot, update=Update(update_id=40, callback_query=cb_text))
    # No config
    await dp.feed_update(bot=bot, update=Update(update_id=41, callback_query=cb_no_config))
    await dp.feed_update(bot=bot, update=Update(update_id=42, callback_query=cb_config))
    # No proxy
    await dp.feed_update(bot=bot, update=Update(update_id=43, callback_query=cb_no_proxy))
    await dp.feed_update(bot=bot, update=Update(update_id=44, callback_query=cb_proxy))
    # Publish Document
    await dp.feed_update(bot=bot, update=Update(update_id=45, callback_query=cb_publish))
    doc_calls = [a for a in bot.sent_actions if a.get("method_name") == "SendDocument" and a.get("chat_id") == "@my_cool_channel"]
    assert len(doc_calls) >= 1
    assert doc_calls[-1]["document"] == "doc_xyz_99"
    print("✓ Document/file media post flow passed!")

    print("\n--- Test 8: Forwarded Photo Post From Main Menu (State None) ---")
    fwd_photo = [PhotoSize(file_id="fwd_photo_555", file_unique_id="ufwd555", width=200, height=200)]
    msg_fwd_photo = Message(
        message_id=46,
        date=datetime.now(timezone.utc),
        chat=admin_chat,
        from_user=admin,
        photo=fwd_photo,
        caption="عکس فورواردشده با کپشن عالی!",
        forward_date=datetime.now(timezone.utc),
    )
    await dp.feed_update(bot=bot, update=Update(update_id=46, message=msg_fwd_photo))
    assert any("پیش‌نمایش نهایی" in (a.get("text") or "") for a in bot.sent_actions)
    # Publish it
    await dp.feed_update(bot=bot, update=Update(update_id=47, callback_query=cb_publish))
    photo_calls = [a for a in bot.sent_actions if a.get("method_name") == "SendPhoto" and a.get("chat_id") == "@my_cool_channel"]
    assert len(photo_calls) >= 2
    assert "عکس فورواردشده با کپشن عالی!" in photo_calls[-1]["caption"]
    print("✓ Forwarded photo post from main menu passed!")

    print("\n--- Test 9: Forwarded Text Post with Configs & Proxies (State None) ---")
    fwd_text_content = (
        "🚀 کانفیگ پرسرعت اختصاصی امروز\n\n"
        "vless://998877@server.xyz:443?security=reality#FwdConfig\n\n"
        "https://t.me/proxy?server=2.2.2.2&port=443&secret=999"
    )
    msg_fwd_text = Message(
        message_id=48,
        date=datetime.now(timezone.utc),
        chat=admin_chat,
        from_user=admin,
        text=fwd_text_content,
        forward_date=datetime.now(timezone.utc),
    )
    await dp.feed_update(bot=bot, update=Update(update_id=48, message=msg_fwd_text))
    assert any("پیش‌نمایش نهایی" in (a.get("text") or "") for a in bot.sent_actions)
    # Publish it
    await dp.feed_update(bot=bot, update=Update(update_id=49, callback_query=cb_publish))
    text_calls = [a for a in bot.sent_actions if a.get("method_name") == "SendMessage" and a.get("chat_id") == "@my_cool_channel"]
    assert len(text_calls) >= 2
    published_text = text_calls[-1].get("text", "")
    assert "<blockquote" in published_text and "<code>vless://998877@" in published_text
    assert "https://t.me/proxy?server=2.2.2.2" in published_text
    print("✓ Forwarded text post with configs & proxies passed!")

    print("\n--- Test 10: Forwarded Album (Media Group) with Caption Preservation ---")
    gid_test = "album_gid_888"
    msg_album_1 = Message(
        message_id=50,
        date=datetime.now(timezone.utc),
        chat=admin_chat,
        from_user=admin,
        photo=[PhotoSize(file_id="album_p1", file_unique_id="ap1", width=100, height=100)],
        caption="کپشن کامل آلبوم فورواردشده!",
        media_group_id=gid_test,
        forward_date=datetime.now(timezone.utc),
    )
    msg_album_2 = Message(
        message_id=51,
        date=datetime.now(timezone.utc),
        chat=admin_chat,
        from_user=admin,
        photo=[PhotoSize(file_id="album_p2", file_unique_id="ap2", width=100, height=100)],
        media_group_id=gid_test,
        forward_date=datetime.now(timezone.utc),
    )
    await dp.feed_update(bot=bot, update=Update(update_id=50, message=msg_album_1))
    await dp.feed_update(bot=bot, update=Update(update_id=51, message=msg_album_2))
    # Wait for album task to finalize (1.2s sleep in handler)
    await asyncio.sleep(1.5)
    assert any(
        "کپشن کامل آلبوم فورواردشده!" in (
            a.get("text") or a.get("caption") or (a.get("media")[0].caption if a.get("media") else "") or ""
        )
        for a in bot.sent_actions
    )
    print("✓ Forwarded album with caption preservation passed!")

    print("\n--- Test 11: Cancel Flow and Second Forwarded Post ---")
    # Start post wizard
    await dp.feed_update(bot=bot, update=Update(update_id=52, message=msg_build))
    # User clicks Cancel
    cb_cancel = CallbackQuery(id="cb_cnc", from_user=admin, chat_instance="1", message=cb_dummy_msg, data="cancel")
    await dp.feed_update(bot=bot, update=Update(update_id=53, callback_query=cb_cancel))
    assert "لغو شد" in bot.get_last_message_text()

    # Now user directly forwards another post after cancelling (از بار دوم به بعد)
    msg_after_cancel = Message(
        message_id=54,
        date=datetime.now(timezone.utc),
        chat=admin_chat,
        from_user=admin,
        photo=fwd_photo,
        caption="پست دوم بعد از لغو کردن قبلی!",
        forward_date=datetime.now(timezone.utc),
    )
    await dp.feed_update(bot=bot, update=Update(update_id=54, message=msg_after_cancel))
    assert any("پیش‌نمایش نهایی" in (a.get("text") or "") for a in bot.sent_actions)
    # Publish second post
    await dp.feed_update(bot=bot, update=Update(update_id=55, callback_query=cb_publish))
    photo_calls = [a for a in bot.sent_actions if a.get("method_name") == "SendPhoto" and a.get("chat_id") == "@my_cool_channel"]
    assert "پست دوم بعد از لغو کردن قبلی!" in photo_calls[-1]["caption"]
    print("✓ Cancel flow and second forwarded post passed!")

    print("\n--- Test 12: Fallback Callback for Expired/Dead Buttons ---")
    cb_dead = CallbackQuery(id="cb_dead_1", from_user=admin, chat_instance="1", message=cb_dummy_msg, data="publish")
    # Now state is None because post was published. Clicking publish should not hang!
    await dp.feed_update(bot=bot, update=Update(update_id=56, callback_query=cb_dead))
    print("✓ Expired callback handled cleanly without hanging!")

    print("\n===========================================")
    print("🎉 ALL TESTS PASSED SUCCESSFULLY! EVERYTHING IS OK!")
    print("===========================================")
    await close_db()
    await bot.session.close()

if __name__ == "__main__":
    asyncio.run(run_flow_tests())

