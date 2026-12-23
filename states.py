from aiogram.fsm.state import State, StatesGroup


class PostStates(StatesGroup):
    waiting_media = State()
    waiting_text = State()
    waiting_config = State()
    waiting_proxy = State()
    preview = State()


class SettingsStates(StatesGroup):
    waiting_footer = State()
    waiting_channel = State()


class AutoSettingsStates(StatesGroup):
    waiting_add_post_channel = State()
    waiting_add_proxy_channel = State()
    waiting_add_config_channel = State()
    waiting_interval = State()
    waiting_proxy_count = State()
    waiting_custom_name = State()
    waiting_old_name = State()
    waiting_blacklist_word = State()


class AutoPostStates(StatesGroup):
    waiting_config = State()
    waiting_text = State()
    waiting_proxy = State()

