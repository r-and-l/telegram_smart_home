from config import CATEGORIES
from core import devices
from ui import rich_views
from ui.keyboards import MAIN_KEYBOARD_INLINE
from ui.views import build_rich_paragraph, build_rich_section_heading


class Automations:
    def __init__(self, app, telegram_api, menu_manager):
        self.app = app
        self.telegram = telegram_api
        self.menu_manager = menu_manager

    def activate_night_mode(self):
        """Активирует ночной режим - выключает свет и закрывает шторы"""
        for _name, entity in devices.controllable("lights"):
            self.app.call_service("homeassistant/turn_off", entity_id=entity)

        for _name, entity in devices.controllable("blinds"):
            self.app.call_service("cover/close_cover", entity_id=entity)

        self.menu_manager.current_menu = None
        banner = "🌙 <b>Ночной режим активирован</b> — ✅ Свет выключен · ✅ Шторы закрыты"
        build_rich = getattr(self.menu_manager, "build_main_menu_rich_html", None)
        if callable(build_rich):
            rich_html = build_rich(banner_html=banner)
        else:
            rich_html = rich_views.render_main_menu(
                CATEGORIES,
                app=self.app,
                banner_html=banner,
            )

        self.telegram.render_message(
            text="🌙 <b>Ночной режим активирован</b>\n\n✅ Свет выключен\n✅ Шторы закрыты",
            inline_keyboard=MAIN_KEYBOARD_INLINE,
            parse_mode="html",
            rich_blocks=[
                build_rich_section_heading("🌙 Ночной режим активирован"),
                build_rich_paragraph("✅ Свет выключен\n✅ Шторы закрыты"),
            ],
            rich_html=rich_html,
        )
