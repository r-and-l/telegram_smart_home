"""
Проверка логики уведомлений и таймеров без AppDaemon и Telegram.

Запуск: python -m unittest discover -s tests
"""

import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.store import Store  # noqa: E402
from core import devices  # noqa: E402


class FakeApp:
    """Минимальная замена appdaemon.hassapi.Hass для тестов."""

    def __init__(self):
        self.states = {}
        self.logs = []
        self.service_calls = []
        self.timers = {}
        self._handle = 0
        self.now = datetime(2026, 1, 1, 12, 0, 0)
        self.last_ac_modes = {}

    def log(self, message, *args, **kwargs):
        self.logs.append(str(message))

    def get_state(self, entity, attribute=None, **kwargs):
        if attribute in (None, "state"):
            return self.states.get(entity)
        return self.states.get(f"{entity}.{attribute}")

    def set_state_value(self, entity, value):
        self.states[entity] = value
        # HA обновляет last_changed при каждой смене состояния
        self.states[f"{entity}.last_changed"] = datetime.now(timezone.utc).isoformat()

    def set_last_changed(self, entity, minutes_ago):
        """Сдвигает last_changed в прошлое: имитация уже горящего света."""
        moment = datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)
        self.states[f"{entity}.last_changed"] = moment.isoformat()

    def call_service(self, service, **kwargs):
        self.service_calls.append((service, kwargs))
        if service in ("homeassistant/turn_off", "switch/turn_off"):
            self.states[kwargs["entity_id"]] = "off"
        return None

    def listen_state(self, *args, **kwargs):
        return object()

    def listen_event(self, *args, **kwargs):
        return object()

    def run_in(self, callback, delay, **kwargs):
        self._handle += 1
        self.timers[self._handle] = (callback, delay, kwargs)
        return self._handle

    def run_every(self, *args, **kwargs):
        return object()

    def cancel_timer(self, handle):
        self.timers.pop(handle, None)

    def datetime(self):
        return self.now

    def fire_timer(self, handle):
        callback, _delay, kwargs = self.timers.pop(handle)
        callback(kwargs)


class FakeTelegram:
    """Фиксирует отправленные/удалённые сообщения; delete можно заставить падать."""

    def __init__(self, store):
        self.store = store
        self.main_message_id = 1
        self.sent = {}
        self.deleted = []
        self.edited = []
        self.next_id = 100
        self.delete_ok = True
        self.last_render = None

    def update_chat_id(self, chat_id):
        self.chat_id = chat_id

    def reset_message_id(self):
        self.main_message_id = None

    def send_notification(self, text, inline_keyboard=None, parse_mode="html"):
        self.next_id += 1
        self.sent[self.next_id] = text
        return self.next_id

    def edit_notification(self, message_id, text, inline_keyboard=None, parse_mode="html"):
        self.edited.append((message_id, text))
        self.sent[message_id] = text
        return True

    def delete_notification(self, message_id):
        if not self.delete_ok:
            return False
        self.deleted.append(message_id)
        self.sent.pop(message_id, None)
        return True

    def render_message(self, **kwargs):
        self.last_render = kwargs


class LightMonitorTestCase(unittest.TestCase):
    def setUp(self):
        from services.light_monitor import LightMonitor

        self.LightMonitor = LightMonitor
        fd, self.state_path = tempfile.mkstemp(suffix=".json")
        os.close(fd)
        os.remove(self.state_path)

        self.app = FakeApp()
        self.lights = [d["entity"] for d in devices.lights()]
        self.assertGreaterEqual(len(self.lights), 2, "нужно минимум 2 светильника в config.py")
        for entity in self.lights:
            self.app.set_state_value(entity, "off")

        self.store = Store(self.app, path=self.state_path)
        self.telegram = FakeTelegram(self.store)

    def tearDown(self):
        if os.path.exists(self.state_path):
            os.remove(self.state_path)

    def make_monitor(self):
        return self.LightMonitor(self.app, self.telegram, store=self.store)

    def turn_on(self, monitor, entity, on_for_minutes=0):
        self.app.set_state_value(entity, "on")
        self.app.set_last_changed(entity, on_for_minutes)
        monitor.light_state_changed(entity, "state", "off", "on", {})

    def turn_off(self, monitor, entity):
        self.app.set_state_value(entity, "off")
        monitor.light_state_changed(entity, "state", "on", "off", {})

    def fire_all_timers(self):
        for handle in list(self.app.timers.keys()):
            self.app.fire_timer(handle)

    # ───────────── Индивидуальные уведомления ─────────────

    def test_manual_off_removes_notification(self):
        monitor = self.make_monitor()
        entity = self.lights[0]

        self.turn_on(monitor, entity)
        self.fire_all_timers()
        self.assertEqual(len(monitor.notifications), 1)

        # Выключение "вручную": состояние изменилось не через Telegram
        self.turn_off(monitor, entity)
        self.assertEqual(monitor.notifications, {})
        self.assertEqual(len(self.telegram.deleted), 1)

    def test_notification_survives_reload_and_is_cleaned(self):
        """Уведомление, отправленное до перезагрузки модулей, удаляется после неё."""
        monitor = self.make_monitor()
        entity = self.lights[0]

        self.turn_on(monitor, entity)
        self.fire_all_timers()
        message_id = list(monitor.notifications.keys())[0]

        # Рестарт: новый Store из того же файла, новый LightMonitor
        self.app.timers.clear()
        fresh_store = Store(self.app, path=self.state_path)
        self.store = fresh_store
        self.assertIn(message_id, fresh_store.get("notifications", {}))

        # Свет погасили выключателем, пока бот был перезагружен
        self.app.set_state_value(entity, "off")
        monitor2 = self.LightMonitor(self.app, self.telegram, store=fresh_store)

        self.assertEqual(monitor2.notifications, {})
        self.assertIn(int(message_id), self.telegram.deleted)

    def test_reconcile_retries_failed_delete(self):
        monitor = self.make_monitor()
        entity = self.lights[0]

        self.turn_on(monitor, entity)
        self.fire_all_timers()
        message_id = int(list(monitor.notifications.keys())[0])

        self.telegram.delete_ok = False
        self.turn_off(monitor, entity)
        self.assertEqual(self.telegram.deleted, [])
        self.assertEqual(len(monitor.notifications), 1)

        self.telegram.delete_ok = True
        monitor.reconcile()
        self.assertEqual(monitor.notifications, {})
        self.assertIn(message_id, self.telegram.deleted)

    def test_reconcile_starts_timer_for_light_on_without_notification(self):
        monitor = self.make_monitor()
        entity = self.lights[0]

        self.app.set_state_value(entity, "on")  # событие listen_state пропущено
        self.app.timers.clear()
        monitor.reconcile()
        self.assertIn(entity, monitor.active_timers)

    def test_timer_counts_from_switch_on_not_from_app_start(self):
        """Рестарт AppDaemon не должен обнулять прогресс: иначе долгий таймер не срабатывает."""
        monitor = self.make_monitor()
        entity = self.lights[0]
        total_minutes = monitor.timer_minutes(entity)

        # Свет уже горит, но приложение только что стартовало
        self.app.set_state_value(entity, "on")
        self.app.set_last_changed(entity, total_minutes - 5)
        self.app.timers.clear()
        monitor.reconcile()

        handle = monitor.active_timers[entity]
        delay = self.app.timers[handle][1]
        self.assertLess(delay, total_minutes * 60)
        self.assertAlmostEqual(delay, 5 * 60, delta=60)

    def test_timer_fires_immediately_if_limit_already_passed(self):
        monitor = self.make_monitor()
        entity = self.lights[0]

        # Ровно случай из логов: свет горит 127 минут, лимит 120
        self.app.set_state_value(entity, "on")
        self.app.set_last_changed(entity, (monitor.timer_minutes(entity) or 120) + 7)
        self.app.timers.clear()
        monitor.reconcile()

        handle = monitor.active_timers[entity]
        self.assertLessEqual(self.app.timers[handle][1], 60)

        self.app.fire_timer(handle)
        self.assertEqual(len(monitor.notifications), 1)

    def test_notification_reports_real_burn_time(self):
        monitor = self.make_monitor()
        entity = self.lights[0]

        self.turn_on(monitor, entity, on_for_minutes=127)
        self.fire_all_timers()

        message_id = int(list(monitor.notifications.keys())[0])
        self.assertIn("127 минут", self.telegram.sent[message_id])

    # ───────────── Групповые уведомления ─────────────

    def test_group_notification_narrows_on_partial_off(self):
        monitor = self.make_monitor()
        first, second = self.lights[0], self.lights[1]

        self.turn_on(monitor, first)
        self.turn_on(monitor, second)
        self.fire_all_timers()

        self.assertEqual(len(monitor.notifications), 1)
        message_id = int(list(monitor.notifications.keys())[0])
        self.assertEqual(sorted(monitor.notifications[str(message_id)]), sorted([first, second]))

        # Один свет выключен вручную — сообщение остаётся, но переписывается
        self.turn_off(monitor, first)
        self.assertEqual(monitor.notifications[str(message_id)], [second])
        self.assertNotIn(message_id, self.telegram.deleted)
        self.assertTrue(self.telegram.edited)
        self.assertIn(devices.name_of(second), self.telegram.sent[message_id])

        # Второй тоже выключен — сообщение удалено
        self.turn_off(monitor, second)
        self.assertEqual(monitor.notifications, {})
        self.assertIn(message_id, self.telegram.deleted)

    def test_group_notification_replaces_individual_one(self):
        monitor = self.make_monitor()
        first, second = self.lights[0], self.lights[1]

        self.turn_on(monitor, first)
        self.fire_all_timers()  # индивидуальное уведомление по first
        individual_id = int(list(monitor.notifications.keys())[0])

        self.turn_on(monitor, second)
        self.app.now += timedelta(minutes=1)
        self.fire_all_timers()  # срабатывает second, попадает в окно группировки

        self.assertEqual(len(monitor.notifications), 1)
        self.assertIn(individual_id, self.telegram.deleted)

    def test_stale_pending_does_not_create_phantom_group(self):
        monitor = self.make_monitor()
        first, second = self.lights[0], self.lights[1]

        self.turn_on(monitor, first)
        self.fire_all_timers()
        self.turn_off(monitor, first)
        self.assertNotIn(first, monitor.pending_group_notifications)

        self.turn_on(monitor, second)
        self.fire_all_timers()
        message_id = list(monitor.notifications.keys())[0]
        self.assertEqual(monitor.notifications[message_id], [second])
        self.assertNotIn(devices.name_of(first), self.telegram.sent[int(message_id)])

    def test_group_callback_data_fits_telegram_limit(self):
        """callback_data ограничен 64 байтами — список сущностей туда не влезает."""
        monitor = self.make_monitor()
        for entity in self.lights:
            self.turn_on(monitor, entity)
        self.fire_all_timers()

        message_id = list(monitor.notifications.keys())[0]
        entities = monitor.notifications[message_id]
        self.assertGreater(len(entities), 1)

        _text, keyboard = monitor._notification_content(entities)
        for row in keyboard:
            for _label, data in row:
                self.assertLessEqual(len(data.encode("utf-8")), 64, data)

        token = keyboard[0][0][1].split(":")[-1]
        self.assertEqual(sorted(monitor.group_entities(token)), sorted(entities))

    def test_group_tokens_pruned_with_notifications(self):
        monitor = self.make_monitor()
        first, second = self.lights[0], self.lights[1]
        self.turn_on(monitor, first)
        self.turn_on(monitor, second)
        self.fire_all_timers()
        self.assertTrue(monitor.groups)

        self.turn_off(monitor, first)
        self.turn_off(monitor, second)
        self.assertEqual(monitor.notifications, {})
        self.assertEqual(monitor.groups, {})

    def test_many_lights_always_merge_into_single_notification(self):
        """Даже если срабатывают все светильники с разницей в полчаса — в чате всегда ровно одно сообщение."""
        monitor = self.make_monitor()
        for entity in self.lights:
            self.turn_on(monitor, entity)
            self.app.now += timedelta(minutes=30)
            self.fire_all_timers()
            self.assertEqual(len(monitor.notifications), 1)
            self.assertEqual(len(self.telegram.sent), 1)

        only_msg_id = next(iter(monitor.notifications))
        self.assertEqual(monitor.notifications[only_msg_id], self.lights)

        # Выключаем руками все по очереди — сообщение должно исчезнуть
        for entity in self.lights:
            self.turn_off(monitor, entity)
        self.assertEqual(monitor.notifications, {})
        self.assertEqual(self.telegram.sent, {})

    def test_overdue_lights_coalesce_without_cascade(self):
        """Если при старте/сверке уже несколько комнат перегорели лимит — шлётся сразу одно общее сообщение без каскада."""
        monitor = self.make_monitor()
        for entity in self.lights[:4]:
            self.app.set_state_value(entity, "on")
            self.app.set_last_changed(entity, 500)
        self.app.timers.clear()
        monitor.reconcile()

        self.fire_all_timers()
        self.assertEqual(len(monitor.notifications), 1)
        self.assertEqual(len(self.telegram.sent), 1)
        self.assertEqual(self.telegram.deleted, [])
        only_msg_id = next(iter(monitor.notifications))
        self.assertEqual(monitor.notifications[only_msg_id], self.lights[:4])

    # ───────────── Таймеры из Telegram ─────────────

    def test_set_timer_persists_and_applies(self):
        monitor = self.make_monitor()
        entity = self.lights[0]

        self.turn_on(monitor, entity)
        monitor.set_timer_minutes(entity, 7)
        self.assertEqual(monitor.timer_minutes(entity), 7)

        handle = monitor.active_timers[entity]
        self.assertAlmostEqual(self.app.timers[handle][1], 7 * 60, delta=1)

        reloaded = Store(self.app, path=self.state_path)
        self.assertEqual(reloaded.get("timers", {})[entity], 7)

    def test_set_timer_clamped_to_limits(self):
        from config import TIMER_CONFIG

        monitor = self.make_monitor()
        entity = self.lights[0]

        self.assertEqual(monitor.set_timer_minutes(entity, 100000), TIMER_CONFIG["max_minutes"])
        self.assertEqual(monitor.set_timer_minutes(entity, -50), 0)

    def test_disable_timer_removes_notification(self):
        monitor = self.make_monitor()
        entity = self.lights[0]

        self.turn_on(monitor, entity)
        self.fire_all_timers()
        self.assertEqual(len(monitor.notifications), 1)

        monitor.set_timer_minutes(entity, 0)
        self.assertEqual(monitor.notifications, {})
        self.assertNotIn(entity, monitor.active_timers)

    def test_adjust_and_reset_timer(self):
        monitor = self.make_monitor()
        entity = self.lights[0]
        default = monitor.default_timer_minutes(entity)

        monitor.adjust_timer_minutes(entity, 5)
        self.assertEqual(monitor.timer_minutes(entity), default + 5)

        monitor.reset_timer_minutes(entity)
        self.assertEqual(monitor.timer_minutes(entity), default)
        self.assertNotIn(entity, monitor.timer_overrides)

    def test_timers_overview_shape(self):
        monitor = self.make_monitor()
        overview = monitor.timers_overview()
        self.assertEqual(len(overview), len(self.lights))
        for name, entity, minutes, is_on, is_custom in overview:
            self.assertIsInstance(name, str)
            self.assertIn(entity, self.lights)
            self.assertIn(is_on, (True, False))
            self.assertIn(is_custom, (True, False))


class RouterAndViewsTestCase(unittest.TestCase):
    def setUp(self):
        fd, self.state_path = tempfile.mkstemp(suffix=".json")
        os.close(fd)
        os.remove(self.state_path)
        self.app = FakeApp()
        for entity in devices.all_monitored_entities():
            self.app.set_state_value(entity, "off")
        self.store = Store(self.app, path=self.state_path)
        self.telegram = FakeTelegram(self.store)

        from services.light_monitor import LightMonitor
        from services.menu_manager import MenuManager
        from services.automations import Automations
        from core.router import Router

        self.monitor = LightMonitor(self.app, self.telegram, store=self.store)
        self.menu = MenuManager(self.app, self.telegram, light_monitor=self.monitor)
        self.automations = Automations(self.app, self.telegram, self.menu)
        self.router = Router(self.app, self.menu, self.monitor, self.automations, self.telegram)

    def tearDown(self):
        if os.path.exists(self.state_path):
            os.remove(self.state_path)

    def callback(self, command):
        self.router.inline_callback("telegram_callback", {"command": command, "chat_id": 42}, {})

    def test_all_menus_render(self):
        for key in ("lights", "climate", "blinds", "weather", "timers"):
            self.callback(f"/menu:{key}")
            self.assertEqual(self.menu.current_menu, key)
            self.assertIn("rich_blocks", self.telegram.last_render)
            self.assertTrue(self.telegram.last_render["text"])

    def test_timer_flow_via_callbacks(self):
        entity = devices.lights()[0]["entity"]

        self.callback(f"/timer:open:{entity}")
        self.assertEqual(self.menu.current_menu, f"timer_edit:{entity}")

        self.callback(f"/timer:set:{entity}:45")
        self.assertEqual(self.monitor.timer_minutes(entity), 45)

        self.callback(f"/timer:adjust:{entity}:-30")
        self.assertEqual(self.monitor.timer_minutes(entity), 15)

        self.callback(f"/timer:set:{entity}:0")
        self.assertIsNone(self.monitor.timer_minutes(entity))

        self.callback(f"/timer:reset:{entity}")
        self.assertEqual(self.monitor.timer_minutes(entity),
                         self.monitor.default_timer_minutes(entity))

    def test_timer_flow_via_tokens(self):
        """Timer callbacks work with short tokens (Telegram 64-byte limit)."""
        entity = devices.lights()[0]["entity"]
        token = devices.entity_token(entity)
        self.assertNotEqual(token, entity)

        self.callback(f"/timer:open:{token}")
        self.assertEqual(self.menu.current_menu, f"timer_edit:{entity}")

        self.callback(f"/timer:set:{token}:45")
        self.assertEqual(self.monitor.timer_minutes(entity), 45)

        self.callback(f"/timer:adjust:{token}:-30")
        self.assertEqual(self.monitor.timer_minutes(entity), 15)

        self.callback(f"/timer:reset:{token}")
        self.assertEqual(self.monitor.timer_minutes(entity),
                         self.monitor.default_timer_minutes(entity))

    def test_timer_keyboard_fits_telegram_limit(self):
        """All timer keyboard buttons must fit in Telegram's 64-byte callback_data limit."""
        from ui.views import build_timer_edit_keyboard, build_timers_keyboard
        overview = self.monitor.timers_overview()

        for row in build_timers_keyboard(overview):
            for item in row:
                if isinstance(item, (list, tuple)) and len(item) == 2:
                    self.assertLessEqual(len(item[1].encode("utf-8")), 64, item[1])

        for _name, entity, minutes, _is_on, _is_custom in overview:
            default = self.monitor.default_timer_minutes(entity)
            for row in build_timer_edit_keyboard(entity, minutes, default):
                for item in row:
                    if isinstance(item, (list, tuple)) and len(item) == 2:
                        self.assertLessEqual(len(item[1].encode("utf-8")), 64, item[1])

    def test_prefix_routing_prefers_specific_menu(self):
        ac_entity = next(
            d["entity"] for d in devices.by_type("climate")
            if isinstance(d.get("entity"), str) and d["entity"].startswith("climate.")
        )
        self.callback(f"/menu:ac_modes:{ac_entity}")
        self.assertEqual(self.menu.current_menu, f"ac_modes:{ac_entity}")

        self.callback(f"/menu:ac:{ac_entity}")
        self.assertEqual(self.menu.current_menu, f"ac:{ac_entity}")

    def test_malformed_ac_command_does_not_raise(self):
        self.callback("/ac:temp:climate.broken")
        self.callback("/ac:fan:")
        self.callback("/unknown:command")

    def test_turn_off_via_notification_button(self):
        entity = devices.lights()[0]["entity"]
        self.app.set_state_value(entity, "on")
        self.monitor.light_state_changed(entity, "state", "off", "on", {})
        for handle in list(self.app.timers.keys()):
            self.app.fire_timer(handle)
        self.assertEqual(len(self.monitor.notifications), 1)

        self.callback(f"/turn_off:{entity}")
        self.assertEqual(self.monitor.notifications, {})
        self.assertIn(("homeassistant/turn_off", {"entity_id": entity}), self.app.service_calls)

    def test_turn_off_group_via_token(self):
        lights = [d["entity"] for d in devices.lights()][:2]
        for entity in lights:
            self.app.set_state_value(entity, "on")
            self.monitor.light_state_changed(entity, "state", "off", "on", {})
        for handle in list(self.app.timers.keys()):
            self.app.fire_timer(handle)

        token = next(iter(self.monitor.groups))
        self.callback(f"/turn_off_group:{token}")

        for entity in lights:
            self.assertEqual(self.app.get_state(entity), "off")
        self.assertEqual(self.monitor.notifications, {})

    def test_unknown_group_token_is_ignored(self):
        self.callback("/turn_off_group:999")
        self.assertEqual(self.app.service_calls, [])

    def test_night_mode_turns_off_lights_and_closes_blinds(self):
        self.callback("/night_mode")
        turned_off = [c for c in self.app.service_calls if c[0] == "homeassistant/turn_off"]
        closed = [c for c in self.app.service_calls if c[0] == "cover/close_cover"]
        self.assertEqual(len(turned_off), len(devices.controllable("lights")))
        self.assertEqual(len(closed), len(devices.controllable("blinds")))


class ConfigExampleTestCase(unittest.TestCase):
    """config.example.py не импортируется приложением, поэтому проверяем его отдельно."""

    def load_example(self):
        import importlib.util

        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "config.example.py")
        spec = importlib.util.spec_from_file_location("config_example", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_example_has_everything_the_code_reads(self):
        example = self.load_example()
        for name in ("DEVICES", "CATEGORIES", "BREATHER_ENTITY",
                     "LIGHT_MONITOR_CONFIG", "TIMER_CONFIG", "TELEGRAM_CONFIG"):
            self.assertTrue(hasattr(example, name), f"в примере нет {name}")

        self.assertIn("group_notification_window", example.LIGHT_MONITOR_CONFIG)
        self.assertIn("reconcile_interval", example.LIGHT_MONITOR_CONFIG)
        for key in ("min_minutes", "max_minutes", "steps"):
            self.assertIn(key, example.TIMER_CONFIG)

    def test_example_devices_are_well_formed(self):
        example = self.load_example()
        for device in example.DEVICES:
            for field in ("name", "entity", "type", "room"):
                self.assertIn(field, device, device)
            self.assertIn(device["type"], example.CATEGORIES, device["name"])

        # Каждая категория представлена хотя бы одним устройством
        used_types = {d["type"] for d in example.DEVICES}
        self.assertEqual(used_types, set(example.CATEGORIES))

        # И хотя бы один светильник с таймером — иначе пример не показывает главную функцию
        lights = [d for d in example.DEVICES if d["type"] == "lights"]
        self.assertTrue(any(d.get("timer_minutes") for d in lights))


class RichUIDesignTestCase(unittest.TestCase):
    def _project_root(self):
        return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    def test_ui_customization_files_exist(self):
        root = self._project_root()
        skill_path = os.path.join(root, ".agents", "skills", "telegram-rich-ui", "SKILL.md")
        rule_path = os.path.join(root, "ui", "AGENTS.md")
        agent_path = os.path.join(root, ".agents", "agents", "telegram-ui-designer.md")

        for path in (skill_path, rule_path, agent_path):
            self.assertTrue(os.path.isfile(path), f"Missing customization file: {path}")

        with open(skill_path, "r", encoding="utf-8") as f:
            skill_text = f.read()
        self.assertTrue(skill_text.startswith("---"))
        self.assertIn("name: telegram-rich-ui", skill_text)
        self.assertIn("description:", skill_text)

        with open(agent_path, "r", encoding="utf-8") as f:
            agent_text = f.read()
        self.assertTrue(agent_text.startswith("---"))
        self.assertIn("name: telegram-ui-designer", agent_text)

        with open(rule_path, "r", encoding="utf-8") as f:
            rule_text = f.read()
        self.assertFalse(rule_text.lstrip().startswith("---"))
        self.assertIn("telegram-rich-ui", rule_text)

    def test_main_menu_live_dashboard_and_night_mode_banner(self):
        import tempfile
        from unittest.mock import MagicMock
        from core.store import Store
        from services.automations import Automations
        from services.menu_manager import MenuManager

        with tempfile.TemporaryDirectory() as tmpdir:
            app = FakeApp()
            store = Store(app, path=os.path.join(tmpdir, "state.json"))
            lights = devices.controllable("lights")
            if lights:
                first_entity = lights[0][1]
                app.set_state_value(first_entity, "on")
                app.set_last_changed(first_entity, 12)

            flight_monitor = MagicMock()
            flight_monitor.status_summary.return_value = {
                "enabled": True,
                "origins": ["MOW"],
                "destinations": ["SGN"],
                "check_time": "09:00",
                "last_results": [{"price": 45200, "origin": "MOW", "destination": "SGN"}],
            }
            light_monitor = MagicMock()
            light_monitor.active_timers = {"light.x": "h1"}
            light_monitor.notifications = {}

            tg = FakeTelegram(store)
            captured = []
            orig_render = tg.render_message

            def spy_render(**kwargs):
                captured.append(kwargs)
                return orig_render(**kwargs)

            tg.render_message = spy_render
            menu = MenuManager(app, tg, light_monitor=light_monitor, flight_monitor=flight_monitor)
            menu.show_main_menu()

            rich_html = captured[-1]["rich_html"]
            self.assertIn("<h3>🏠 Умный дом · Панель управления</h3>", rich_html)
            self.assertIn('<table bordered compact>', rich_html)
            self.assertIn("💡 Свет", rich_html)
            self.assertIn("✈️ Билеты", rich_html)
            self.assertIn("45200", rich_html)
            self.assertIn('<tg-button-row align="center">', rich_html)
            self.assertIn('style="primary"', rich_html)
            self.assertIn('style="danger"', rich_html)

            automations = Automations(app, tg, menu)
            automations.activate_night_mode()
            night_html = captured[-1]["rich_html"]
            self.assertIn("<blockquote>", night_html)
            self.assertIn("Ночной режим активирован", night_html)

    def test_device_menu_summary_two_col_grid_and_escaping(self):
        from ui import rich_views

        app = FakeApp()
        lights = devices.controllable("lights")
        first_name, first_entity = lights[0]
        app.set_state_value(first_entity, "on")
        app.set_last_changed(first_entity, 15)

        html_out = rich_views.render_device_menu(
            app,
            "💡 *Освещение*",
            "lights",
            [(f"{first_name} <script>&", first_entity)] + lights[1:3],
        )
        self.assertIn("<h3>💡 Освещение</h3>", html_out)
        self.assertIn('<table bordered compact>', html_out)
        self.assertIn("Работают сейчас", html_out)
        self.assertIn("&lt;script&gt;&amp;", html_out)
        self.assertNotIn("<script>", html_out)
        self.assertIn("· 15м", html_out)
        self.assertIn('style="success"', html_out)
        self.assertIn('style="danger"', html_out)
        self.assertIn('<tg-button-row align="center">', html_out)

    def test_climate_weather_ac_and_timers_rich_tables(self):
        from ui import rich_views

        app = FakeApp()
        app.set_state_value("climate.ac", "cool")
        app.set_state_value("sensor.room1_t", "22.5")
        app.set_state_value("sensor.room1_h", "45")
        app.set_state_value("sensor.room2_t", "29.0")
        app.set_state_value("sensor.room2_h", "20")
        app.set_state_value("sensor.room3_t", "17.0")
        app.set_state_value("sensor.room3_h", "75")

        climate_html = rich_views.render_climate_menu(
            app,
            "🌡️ *Климат*",
            [("Кондиционер", "climate.ac")],
            [
                {"name": "Т в Гостиной", "entity": {"temperature": "sensor.room1_t", "humidity": "sensor.room1_h"}},
                {"name": "Т в Кухне", "entity": {"temperature": "sensor.room2_t", "humidity": "sensor.room2_h"}},
                {"name": "Т в Подвале", "entity": {"temperature": "sensor.room3_t", "humidity": "sensor.room3_h"}},
            ],
        )
        self.assertIn('<table bordered striped compact>', climate_html)
        self.assertIn("<th>Помещение</th><th>🌡 Темп</th><th>💧 Влажность</th><th>Статус</th>", climate_html)
        self.assertIn("✅ Комфорт", climate_html)
        self.assertIn("🔥 Жарко", climate_html)
        self.assertIn("🌵 Сухо", climate_html)
        self.assertIn("🥶 Прохладно", climate_html)
        self.assertIn("💦 Сыро", climate_html)

        app.set_state_value("weather.home", "sunny")
        weather_html = rich_views.render_weather_menu(
            app,
            "🌤️ *Погода*",
            [("На улице", "weather.home"), ("Восход", "sensor.sun_rising")],
        )
        self.assertIn("<blockquote><b>Сейчас:</b>", weather_html)
        self.assertIn('<table bordered striped compact>', weather_html)

        ac_html = rich_views.render_ac_menu(
            "Кондиционер", "cool", 24, 21, "auto", "climate.ac",
            breather_state="on", breather_mode="level3",
        )
        self.assertIn('<table bordered compact>', ac_html)
        self.assertIn("🎯 21°C", ac_html)
        self.assertIn("💨 Скорость вентилятора", ac_html)

        overview = [
            ("Кухня", devices.controllable("lights")[0][1], 15, True, False),
            ("Спальня", devices.controllable("lights")[1][1], 0, False, True),
        ]
        timers_html = rich_views.render_timers_menu(overview)
        self.assertIn("<blockquote>", timers_html)
        self.assertIn('<table bordered striped compact>', timers_html)
        self.assertIn('<tg-button-row align="center">', timers_html)

        timer_edit_html = rich_views.render_timer_edit_menu(
            "Кухня", overview[0][1], 15, 30, True
        )
        self.assertIn('<table bordered compact>', timer_edit_html)
        self.assertIn("Текущий лимит", timer_edit_html)

    def test_light_notification_rich_html_and_wiring(self):
        import tempfile
        from unittest.mock import patch
        from core.store import Store
        from core.telegram_api import TelegramAPI
        from services.light_monitor import LightMonitor
        from ui import rich_views

        single_html = rich_views.render_light_notification_html(
            [("Кухня", 42)], "/turn_off:light.kitchen", is_group=False
        )
        self.assertIn("<h3>💡 Напоминание о свете</h3>", single_html)
        self.assertIn('<table bordered compact>', single_html)
        self.assertIn("42 мин", single_html)
        self.assertIn('style="danger"', single_html)

        group_html = rich_views.render_light_notification_html(
            [("Кухня", 42), ("Спальня", 18)], "/turn_off_group:0", is_group=True
        )
        self.assertIn("<h3>💡 Долго горит свет (2 комн.)</h3>", group_html)
        self.assertIn('<table bordered striped compact>', group_html)
        self.assertIn("💤 Выключить всё", group_html)

        class RichSpyTelegram:
            def __init__(self):
                self.store = None
                self.sent_calls = []
                self.edited_calls = []
                self._next_id = 100

            def send_notification(self, text, inline_keyboard=None, parse_mode="html", rich_html=None):
                self._next_id += 1
                self.sent_calls.append({"id": self._next_id, "text": text, "rich_html": rich_html})
                return self._next_id

            def edit_notification(self, message_id, text, inline_keyboard=None, parse_mode="html", rich_html=None):
                self.edited_calls.append({"id": message_id, "text": text, "rich_html": rich_html})
                return True

            def delete_notification(self, message_id):
                return True

        with tempfile.TemporaryDirectory() as tmpdir:
            app = FakeApp()
            store = Store(app, path=os.path.join(tmpdir, "state.json"))
            spy_tg = RichSpyTelegram()
            spy_tg.store = store
            monitor = LightMonitor(app, spy_tg, store=store)

            lights = [d["entity"] for d in devices.lights()]
            app.set_state_value(lights[0], "on")
            app.set_last_changed(lights[0], 600)
            monitor.light_state_changed(lights[0], "state", "off", "on", {})
            for handle, (cb, _delay, kwargs) in list(app.timers.items()):
                app.timers.pop(handle, None)
                cb(kwargs)

            self.assertEqual(len(spy_tg.sent_calls), 1)
            self.assertIn("<h3>💡 Напоминание о свете</h3>", spy_tg.sent_calls[0]["rich_html"])

            if len(lights) >= 2:
                app.set_state_value(lights[1], "on")
                app.set_last_changed(lights[1], 600)
                monitor.light_state_changed(lights[1], "state", "off", "on", {})
                for handle, (cb, _delay, kwargs) in list(app.timers.items()):
                    app.timers.pop(handle, None)
                    cb(kwargs)
                self.assertIn("Долго горит свет (2 комн.)", spy_tg.sent_calls[-1]["rich_html"])

                app.set_state_value(lights[0], "off")
                monitor.light_state_changed(lights[0], "state", "on", "off", {})
                self.assertTrue(spy_tg.edited_calls)
                self.assertIn("<h3>💡 Напоминание о свете</h3>", spy_tg.edited_calls[-1]["rich_html"])

            # Real TelegramAPI.edit_notification delegates rich_html to _edit_rich_message
            api = TelegramAPI(app, store=store)
            api.bot_token = "tok"
            api.chat_id = "123"
            with patch.object(api, "_edit_rich_message", return_value=True) as mock_edit:
                ok = api.edit_notification(55, "plain", rich_html="<h3>Alert</h3>")
            self.assertTrue(ok)
            mock_edit.assert_called_once()
            self.assertEqual(mock_edit.call_args.kwargs["rich_html"], "<h3>Alert</h3>")

    def test_all_redesigned_callbacks_fit_64_bytes(self):
        import re
        from html import unescape
        from config import CATEGORIES
        from ui import rich_views

        app = FakeApp()
        lights = devices.controllable("lights")
        ac_ent = next(
            (d for d in devices.by_type("climate")
             if isinstance(d.get("entity"), str) and d["entity"].startswith("climate.")),
            None,
        )
        screens = [
            rich_views.render_main_menu(CATEGORIES, ac_device=ac_ent, app=app),
            rich_views.render_device_menu(app, "Свет", "lights", lights),
            rich_views.render_climate_menu(app, "Климат", devices.controllable("climate"), []),
            rich_views.render_weather_menu(app, "Погода", []),
            rich_views.render_ac_menu("AC", "cool", 23, 21, "auto", "climate.ac"),
            rich_views.render_timers_menu([(n, e, 15, True, False) for n, e in lights[:3]]),
            rich_views.render_timer_edit_menu("Light", lights[0][1], 15, 30, True),
            rich_views.render_light_notification_html([("Light", 20)], f"/turn_off:{lights[0][1]}"),
        ]
        for html_doc in screens:
            for raw_cb in re.findall(r'data="([^"]+)"', html_doc):
                cb = unescape(raw_cb)
                self.assertLessEqual(len(cb.encode("utf-8")), 64, cb)

    def test_delete_notification_retries_and_does_not_fake_true_via_ha(self):
        import tempfile
        import urllib.request
        from unittest.mock import patch
        from core.store import Store
        from core.telegram_api import TelegramAPI
        from services.light_monitor import LightMonitor

        with tempfile.TemporaryDirectory() as tmpdir:
            app = FakeApp()
            store = Store(app, path=os.path.join(tmpdir, "state.json"))
            api = TelegramAPI(app, store=store)
            api.bot_token = "tok"
            api.chat_id = -100123

            # Сетевой сбой при прямом deleteMessage -> 2 попытки, НЕ падает в HA с ложным True
            with patch("core.telegram_api.time.sleep"):
                with patch.object(urllib.request, "urlopen", side_effect=OSError("SSL EOF")) as mock_open:
                    ok = api.delete_notification(839)
            self.assertFalse(ok)
            self.assertEqual(mock_open.call_count, 2)
            self.assertFalse(any(s == "telegram_bot/delete_message" for s, _ in app.service_calls))

            # В режиме без bot_token проверяется ошибка в ответе HA call_service
            api_ha = TelegramAPI(app, store=store)
            api_ha.bot_token = None
            api_ha.chat_id = -100123
            with patch.object(app, "call_service", return_value={"success": False, "error": "Timed out"}):
                self.assertFalse(api_ha.delete_notification(840))

            # Осиротевшее уведомление при временной ошибке удаления ставится в очередь reconcile
            tg = FakeTelegram(store)
            tg.delete_ok = False
            monitor = LightMonitor(app, tg, store=store)
            monitor._delete_untracked_callback_message(999)
            self.assertEqual(monitor.notifications.get("999"), [])
            tg.delete_ok = True
            monitor.reconcile()
            self.assertNotIn("999", monitor.notifications)


if __name__ == "__main__":
    unittest.main()
