import os
import tempfile
import unittest
from unittest.mock import patch

from core.router import Router
from core.store import Store
from services.automations import Automations
from services.flight_monitor import FlightMonitor
from services.light_monitor import LightMonitor
from services.menu_manager import MenuManager


class FakeApp:
    def __init__(self):
        self.states = {}
        self.services_called = []
        self.logs = []
        self.event_listeners = {}

    def log(self, msg):
        self.logs.append(msg)

    def get_state(self, entity, attribute=None):
        return self.states.get((entity, attribute))

    def listen_state(self, cb, entity, **kwargs):
        pass

    def listen_event(self, cb, event):
        self.event_listeners[event] = cb

    def run_in(self, cb, delay, **kwargs):
        return ("timer", delay)

    def cancel_timer(self, handle):
        pass

    def call_service(self, service, **kwargs):
        self.services_called.append((service, kwargs))


class FakeTelegram:
    def __init__(self, store):
        self.store = store
        self.main_message_id = 100
        self.chat_id = 12345
        self.bot_token = "fake_token"
        self.rendered = []
        self.notifications = []

    def update_chat_id(self, chat_id):
        if chat_id:
            self.chat_id = chat_id

    def reset_message_id(self):
        self.main_message_id = None

    def render_message(self, **kwargs):
        self.rendered.append(kwargs)

    def send_notification(self, text, inline_keyboard=None, parse_mode="html",
                          rich_html=None, rich_blocks=None):
        self.notifications.append((text, inline_keyboard, parse_mode, rich_html))
        return len(self.notifications)

    def delete_notification(self, message_id):
        return True


class TestFlightMonitor(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".json")
        self.tmp.close()
        self.app = FakeApp()
        self.store = Store(self.app, path=self.tmp.name)
        self.tg = FakeTelegram(self.store)

    def tearDown(self):
        if os.path.exists(self.tmp.name):
            os.remove(self.tmp.name)

    def test_schedule_and_budget_controls_persist(self):
        fm = FlightMonitor(self.app, self.tg, store=self.store)
        self.assertTrue(fm.enabled)
        self.assertEqual(fm.check_time, "10:00")

        fm.adjust_check_time(75)  # +1h 15m -> 11:15
        self.assertEqual(fm.check_time, "11:15")

        fm.adjust_max_price(-5000)
        self.assertEqual(fm.max_price, 55000)

        fm.toggle_enabled()
        self.assertFalse(fm.enabled)

        # Проверяем сохранение в Store
        fm2 = FlightMonitor(self.app, self.tg, store=self.store)
        self.assertEqual(fm2.check_time, "11:15")
        self.assertEqual(fm2.max_price, 55000)
        self.assertFalse(fm2.enabled)

    @patch("flight_finder.flight_finder.collect")
    @patch("flight_finder.flight_finder.save_csv")
    def test_search_sends_daily_report(self, _mock_csv, mock_collect):
        mock_collect.return_value = [
            {
                "origin": "MOW",
                "destination": "SGN",
                "price": 48500,
                "airline": "SU",
                "depart": "2027-01-28 19:00",
                "return": "2027-02-25 11:30",
                "stay_days": 28,
                "transfers_to": 0,
                "transfers_back": 0,
                "hours_to": 10.5,
                "hours_back": 11.0,
                "link": "https://www.aviasales.ru/search/MOW2801SGN25021",
            }
        ]
        fm = FlightMonitor(self.app, self.tg, store=self.store)
        with patch.object(fm, "get_token", return_value="test_tp_token"):
            rows = fm.run_search(send_report=True, async_run=False)

        self.assertEqual(len(rows), 1)
        self.assertEqual(fm.last_total, 1)
        self.assertEqual(len(self.tg.notifications), 1)
        notif_text = self.tg.notifications[0][0]
        notif_rich = self.tg.notifications[0][3]
        self.assertIn("48 500", notif_text)
        self.assertIn("<pre>", notif_text)
        self.assertIn("Trip.com", notif_text)
        self.assertIn("<table bordered striped compact>", notif_rich)
        self.assertIn("Trip.com", notif_rich)
        self.assertIn("https://www.aviasales.ru/search/MOW2801SGN25021", notif_rich)

    def test_router_opens_flights_menu_and_updates_time(self):
        lm = LightMonitor(self.app, self.tg, store=self.store)
        fm = FlightMonitor(self.app, self.tg, store=self.store)
        mm = MenuManager(self.app, self.tg, light_monitor=lm, flight_monitor=fm)
        auto = Automations(self.app, self.tg, mm)
        router = Router(self.app, mm, lm, auto, self.tg, flight_monitor=fm)

        router.inline_callback("telegram_callback", {"command": "/menu:flights", "chat_id": 12345}, {})
        self.assertEqual(mm.current_menu, "flights")
        self.assertIn("✈️ Авиабилеты", self.tg.rendered[-1]["rich_html"])

        router.inline_callback("telegram_callback", {"command": "/flights:set_time:08:00", "chat_id": 12345}, {})
        self.assertEqual(fm.check_time, "08:00")
        self.assertIn("08:00", self.tg.rendered[-1]["rich_html"])

    def test_route_and_date_customization_via_callbacks(self):
        lm = LightMonitor(self.app, self.tg, store=self.store)
        fm = FlightMonitor(self.app, self.tg, store=self.store)
        mm = MenuManager(self.app, self.tg, light_monitor=lm, flight_monitor=fm)
        auto = Automations(self.app, self.tg, mm)
        router = Router(self.app, mm, lm, auto, self.tg, flight_monitor=fm)

        # Переход в подменю городов вылета и добавление LED
        router.inline_callback("telegram_callback", {"command": "/menu:flights_origins", "chat_id": 12345}, {})
        self.assertEqual(mm.current_menu, "flights_origins")
        router.inline_callback("telegram_callback", {"command": "/flights:origin:LED", "chat_id": 12345}, {})
        self.assertIn("LED", fm.origins)

        # Переход в подменю назначения и мультивыбор (SGN, DAD + добавление BKK)
        router.inline_callback("telegram_callback", {"command": "/menu:flights_dest", "chat_id": 12345}, {})
        router.inline_callback("telegram_callback", {"command": "/flights:dest:BKK", "chat_id": 12345}, {})
        self.assertIn("SGN", fm.destinations)
        self.assertIn("DAD", fm.destinations)
        self.assertIn("BKK", fm.destinations)
        self.assertIn("Бангкок (BKK)", self.tg.rendered[-1]["rich_html"])

        # Переход в подменю дат и сдвиг дат + выбор длительности
        router.inline_callback("telegram_callback", {"command": "/menu:flights_dates", "chat_id": 12345}, {})
        router.inline_callback("telegram_callback", {"command": "/flights:from:7", "chat_id": 12345}, {})
        self.assertEqual(fm.depart_from, "2027-02-01")
        router.inline_callback("telegram_callback", {"command": "/flights:span:14", "chat_id": 12345}, {})
        self.assertEqual(fm.depart_to, "2027-02-15")
        router.inline_callback("telegram_callback", {"command": "/flights:stay:12:16", "chat_id": 12345}, {})
        self.assertEqual((fm.stay_min_days, fm.stay_max_days), (12, 16))

        # Проверяем сохранение в Store
        fm_reloaded = FlightMonitor(self.app, self.tg, store=self.store)
        self.assertIn("LED", fm_reloaded.origins)
        self.assertEqual(fm_reloaded.destinations, ["SGN", "DAD", "BKK"])
        self.assertEqual(fm_reloaded.depart_from, "2027-02-01")
        self.assertEqual(fm_reloaded.depart_to, "2027-02-15")
        self.assertEqual((fm_reloaded.stay_min_days, fm_reloaded.stay_max_days), (12, 16))

    @patch("flight_finder.flight_finder.search_places")
    def test_airport_database_search_via_text_and_buttons(self, mock_search_places):
        mock_search_places.return_value = [
            {"code": "SGN", "name": "Хошимин", "country": "Вьетнам", "label": "Хошимин, Вьетнам"},
            {"code": "DAD", "name": "Дананг", "country": "Вьетнам", "label": "Дананг, Вьетнам"},
            {"code": "PQC", "name": "Фукуок", "country": "Вьетнам", "label": "Фукуок, Вьетнам"},
        ]
        lm = LightMonitor(self.app, self.tg, store=self.store)
        fm = FlightMonitor(self.app, self.tg, store=self.store)
        mm = MenuManager(self.app, self.tg, light_monitor=lm, flight_monitor=fm)
        auto = Automations(self.app, self.tg, mm)
        router = Router(self.app, mm, lm, auto, self.tg, flight_monitor=fm)

        # Открываем меню «Куда» и пишем в чат «вьетнам»
        router.inline_callback("telegram_callback", {"command": "/menu:flights_dest", "chat_id": 12345}, {})
        router.telegram_text("telegram_text", {"text": "вьетнам", "chat_id": 12345, "id": 999}, {})

        mock_search_places.assert_called_with("вьетнам", locale="ru", limit=12)
        self.assertIn("Фукуок, Вьетнам (PQC)", self.tg.rendered[-1]["rich_html"])

        # Выбираем найденный аэропорт Фукуок (PQC)
        router.inline_callback("telegram_callback", {"command": "/flights:dest:PQC", "chat_id": 12345}, {})
        self.assertIn("PQC", fm.destinations)
        self.assertEqual(fm.city_name("PQC"), "Фукуок")

    @patch("flight_finder.flight_finder.collect")
    @patch("flight_finder.flight_finder.save_csv")
    def test_balanced_results_include_all_selected_destinations(self, _mock_csv, mock_collect):
        # 6 дешёвых билетов в SGN и 2 чуть дороже в DAD — оба города должны попасть в таблицу
        sgn_flights = [
            {
                "origin": "MOW",
                "destination": "SGN",
                "price": 48000 + i * 500,
                "airline": "MU",
                "depart": "2027-01-28 19:00",
                "return": "2027-02-25 11:30",
                "stay_days": 28,
                "transfers_to": 1,
                "transfers_back": 1,
                "hours_to": 15.0,
                "hours_back": 16.0,
                "link": "https://www.aviasales.ru/search/1",
            }
            for i in range(6)
        ]
        dad_flights = [
            {
                "origin": "MOW",
                "destination": "DAD",
                "price": 57000 + i * 500,
                "airline": "CZ",
                "depart": "2027-01-29 20:00",
                "return": "2027-02-26 14:00",
                "stay_days": 28,
                "transfers_to": 2,
                "transfers_back": 2,
                "hours_to": 22.0,
                "hours_back": 23.0,
                "link": "https://www.aviasales.ru/search/2",
            }
            for i in range(2)
        ]
        mock_collect.return_value = sgn_flights + dad_flights

        fm = FlightMonitor(self.app, self.tg, store=self.store)
        fm.set_destinations(["SGN", "DAD"])
        with patch.object(fm, "get_token", return_value="test_tp_token"):
            fm.run_search(send_report=False, async_run=False)

        dests_in_table = {r["destination"] for r in fm.last_results}
        self.assertIn("SGN", dests_in_table)
        self.assertIn("DAD", dests_in_table)
        self.assertEqual(fm.last_counts_by_dest, {"SGN": 6, "DAD": 2})

    @patch("flight_finder.flight_finder.search_places")
    def test_in_message_details_accordions_and_keyboard_search(self, mock_search_places):
        from ui.rich_views import render_flights_menu
        mock_search_places.return_value = [
            {"code": "PQC", "name": "Фукуок", "country_name": "Вьетнам", "label": "Фукуок, Вьетнам"},
        ]
        fm = FlightMonitor(self.app, self.tg, store=self.store)

        # 1) Проверяем, что меню назначения рендерит раскрывающиеся <details><summary> аккордеоны стран
        dest_html = render_flights_menu(fm.status_summary(), sub_menu="dest")
        self.assertIn("<details open>", dest_html)
        self.assertIn("<summary><b>🇻🇳 Вьетнам</b>", dest_html)
        self.assertIn("/flights:kch:dest:В", dest_html)

        # 2) Вводим 2 буквы через встроенную в сообщение клавиатуру
        fm.append_search_char("Ф")
        self.assertEqual(fm.place_search_query, "Ф")
        mock_search_places.assert_not_called()

        fm.append_search_char("У")
        self.assertEqual(fm.place_search_query, "ФУ")
        mock_search_places.assert_called_once_with("ФУ", locale="ru", limit=12)
        self.assertEqual(len(fm.place_search_results), 1)

        # 3) Проверяем рендер результатов поиска внутри открытого <details open>
        dest_html_after = render_flights_menu(fm.status_summary(), sub_menu="dest")
        self.assertIn("Найдено в БД Aviasales по запросу «ФУ»", dest_html_after)
        self.assertIn("/flights:dest:PQC", dest_html_after)

        # 4) Backspace до 1 символа очищает результаты
        fm.backspace_search_char()
        self.assertEqual(fm.place_search_query, "Ф")
        self.assertEqual(fm.place_search_results, [])

    @patch("flight_finder.flight_finder.fetch")
    def test_one_way_search_and_trip_link(self, mock_fetch):
        from flight_finder import flight_finder
        from ui.rich_views import render_flights_menu

        mock_fetch.return_value = [
            {
                "departure_at": "2027-01-28T10:00:00Z",
                "price": 24500,
                "airline": "3U",
                "transfers": 1,
                "duration_to": 900,
                "link": "/search/MOW2801DAD1",
            }
        ]
        fm = FlightMonitor(self.app, self.tg, store=self.store)
        fm.set_origins(["MOW"])
        fm.set_destinations(["DAD"])
        fm.set_one_way(True)
        self.assertTrue(fm.one_way)

        with patch.object(fm, "get_token", return_value="test_tp_token"):
            rows = fm.run_search(send_report=False, async_run=False)

        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]["one_way"])
        self.assertEqual(rows[0]["return"], "")
        self.assertEqual(rows[0]["stay_days"], 0)
        self.assertIn("triptype=ow", rows[0]["trip_link"])
        self.assertNotIn("rdate=", rows[0]["trip_link"])

        menu_html = render_flights_menu(fm.status_summary())
        self.assertIn("только туда", menu_html)
        self.assertIn("triptype=ow", menu_html)

    def test_interactive_calendar_date_and_range_selection(self):
        from ui.rich_views import render_flights_menu

        fm = FlightMonitor(self.app, self.tg, store=self.store)
        fm.set_calendar_month(2027, 2)

        # Проверяем рендер сетки календаря Февраль 2027
        dates_html = render_flights_menu(fm.status_summary(), sub_menu="dates")
        self.assertIn("Февраль 2027", dates_html)
        self.assertIn("/flights:cal_day:2027-02-10", dates_html)
        self.assertIn("/flights:cal_nav:-1", dates_html)
        self.assertIn("/flights:cal_nav:1", dates_html)

        # 1-й клик по дате: выбирает точную дату (начало == конец) и ждёт вторую дату
        fm.pick_calendar_date("2027-02-10")
        self.assertEqual(fm.depart_from, "2027-02-10")
        self.assertEqual(fm.depart_to, "2027-02-10")
        self.assertEqual(fm.cal_pick_step, "to")

        # 2-й клик по дате: задаёт конец диапазона и сбрасывает шаг обратно на 'from'
        fm.pick_calendar_date("2027-02-20")
        self.assertEqual(fm.depart_from, "2027-02-10")
        self.assertEqual(fm.depart_to, "2027-02-20")
        self.assertEqual(fm.cal_pick_step, "from")

        # Выбор всего месяца одной кнопкой
        fm.select_whole_calendar_month()
        self.assertEqual(fm.depart_from, "2027-02-01")
        self.assertEqual(fm.depart_to, "2027-02-28")

    def test_standard_urlopen_and_ha_fallback(self):
        import urllib.request
        from core.telegram_api import TelegramAPI

        api = TelegramAPI(self.app, store=self.store)
        api.bot_token = "test_token"
        api.chat_id = 123
        api.main_message_id = 436

        with patch.object(urllib.request, "urlopen", side_effect=OSError("timeout")):
            api.render_message(text="<b>Fallback</b>", inline_keyboard=[[("OK", "/ok")]], rich_html="<h3>Rich</h3>")
            self.assertTrue(
                any(call[0] == "telegram_bot/edit_message" for call in self.app.services_called)
            )

    def test_max_duration_16h_button_and_filter(self):
        from flight_finder import flight_finder
        from ui.rich_views import render_flights_menu

        lm = LightMonitor(self.app, self.tg, store=self.store)
        fm = FlightMonitor(self.app, self.tg, store=self.store)
        mm = MenuManager(self.app, self.tg, light_monitor=lm, flight_monitor=fm)
        auto = Automations(self.app, self.tg, mm)
        router = Router(self.app, mm, lm, auto, self.tg, flight_monitor=fm)

        router.inline_callback("telegram_callback", {"command": "/flights:duration:16", "chat_id": 12345}, {})
        self.assertEqual(fm.max_duration_hours, 16)
        html_out = render_flights_menu(fm.status_summary())
        self.assertIn('/flights:duration:16', html_out)
        self.assertIn('≤ 16 ч', html_out)

        sample = [
            {
                "departure_at": "2027-01-28T10:00:00Z",
                "return_at": "2027-02-25T10:00:00Z",
                "price": 50000,
                "airline": "SU",
                "transfers": 0,
                "return_transfers": 0,
                "duration_to": 900,    # 15h -> fits <= 16h
                "duration_back": 960,  # 16h -> fits <= 16h
                "link": "/search/fast",
            },
            {
                "departure_at": "2027-01-29T10:00:00Z",
                "return_at": "2027-02-26T10:00:00Z",
                "price": 42000,
                "airline": "MU",
                "transfers": 1,
                "return_transfers": 1,
                "duration_to": 1020,   # 17h -> exceeds 16h
                "duration_back": 900,
                "link": "/search/slow",
            },
        ]
        fm.set_origins(["MOW"])
        fm.set_destinations(["SGN"])
        with patch("flight_finder.flight_finder.fetch", return_value=sample):
            with patch.object(fm, "get_token", return_value="tok"):
                rows = fm.run_search(send_report=False, async_run=False)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["airline"], "SU")
        self.assertLessEqual(rows[0]["hours_to"], 16.0)
        self.assertLessEqual(rows[0]["hours_back"], 16.0)

    def test_dns_sinkhole_error_propagates_and_local_places_fallback(self):
        import socket
        from flight_finder import flight_finder
        from ui.rich_views import render_flights_menu

        fm = FlightMonitor(self.app, self.tg, store=self.store)
        fm.set_origins(["MOW"])
        fm.set_destinations(["SGN", "DAD"])

        fake_sinkhole = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("0.0.0.0", 443))]
        with patch("flight_finder.flight_finder._http_get_json", side_effect=ConnectionRefusedError("refused")):
            with patch("flight_finder.flight_finder.socket.getaddrinfo", return_value=fake_sinkhole):
                with patch.object(fm, "get_token", return_value="tok"):
                    rows = fm.run_search(send_report=False, async_run=False)

        self.assertEqual(rows, [])
        self.assertIsNotNone(fm.last_error)
        self.assertIn("DNS заблокировал", fm.last_error)
        self.assertIn("0.0.0.0", fm.last_error)
        html_out = render_flights_menu(fm.status_summary())
        self.assertIn("<blockquote>⚠️ <b>Ошибка:</b>", html_out)

        # Fallback-поиск аэропортов по встроенной БД при недоступности autocomplete API
        with patch("flight_finder.flight_finder.requests", None):
            with patch("urllib.request.urlopen", side_effect=OSError("refused")):
                local_places = flight_finder.search_places("вьетнам")
        codes = [p["code"] for p in local_places]
        self.assertIn("SGN", codes)
        self.assertIn("DAD", codes)

    def test_text_chat_ignored_outside_airport_submenus(self):
        lm = LightMonitor(self.app, self.tg, store=self.store)
        fm = FlightMonitor(self.app, self.tg, store=self.store)
        mm = MenuManager(self.app, self.tg, light_monitor=lm, flight_monitor=fm)
        auto = Automations(self.app, self.tg, mm)
        router = Router(self.app, mm, lm, auto, self.tg, flight_monitor=fm)

        router.inline_callback("telegram_callback", {"command": "/menu:flights", "chat_id": 12345}, {})
        with patch("flight_finder.flight_finder.search_places") as mock_places:
            router.telegram_text("telegram_text", {"text": "обычное сообщение в чат", "chat_id": 12345, "id": 77}, {})
            mock_places.assert_not_called()
        self.assertEqual(fm.place_search_query, "")

    def test_total_duration_includes_layovers_from_link_and_filters_16h(self):
        from flight_finder import flight_finder

        # Реальная структура ответа Travelpayouts v3: duration_to=705 (11.8ч в воздухе),
        # но в link (?t=...) реальное время с пересадкой: 1280 мин (21.3ч) туда и 1165 мин (19.4ч) обратно
        ticket_with_layover = {
            "departure_at": "2027-02-14T21:55:00+03:00",
            "return_at": "2027-03-16T02:30:00+07:00",
            "price": 50056,
            "airline": "3U",
            "transfers": 1,
            "return_transfers": 1,
            "duration": 2445,
            "duration_to": 705,
            "duration_back": 815,
            "link": "/search/MOW1402SGN16031?t=S718034197001803510900001280SVOTFUSGN18051642001805219700001165SGNPEKSVO_hash_50056",
        }
        h_to, h_back = flight_finder.extract_leg_durations_hours(ticket_with_layover, one_way=False)
        self.assertAlmostEqual(h_to, 1280 / 60.0, places=2)
        self.assertAlmostEqual(h_back, 1165 / 60.0, places=2)

        # Один и тот же билет отфильтровывается при лимите <=16ч и проходит при <=24ч с реальными часами 21.3/19.4
        with patch("flight_finder.flight_finder.fetch", return_value=[ticket_with_layover]):
            rows_16 = flight_finder.collect(
                token="tok", origins=["MOW"], destinations=["SGN"],
                depart_from="2027-02-12", depart_to="2027-02-15",
                stay_min_days=27, stay_max_days=33,
                max_price=100000, max_transfers=1, max_duration_hours=16, delay=0,
            )
            rows_24 = flight_finder.collect(
                token="tok", origins=["MOW"], destinations=["SGN"],
                depart_from="2027-02-12", depart_to="2027-02-15",
                stay_min_days=27, stay_max_days=33,
                max_price=100000, max_transfers=1, max_duration_hours=24, delay=0,
            )
        self.assertEqual(rows_16, [])
        self.assertEqual(len(rows_24), 1)
        self.assertEqual(rows_24[0]["hours_to"], 21.3)
        self.assertEqual(rows_24[0]["hours_back"], 19.4)

        # One-way с пересадкой без ?t= использует общее поле duration
        ow_ticket = {"duration": 1280, "duration_to": 705, "transfers": 1, "link": "/search/plain"}
        ow_to, ow_back = flight_finder.extract_leg_durations_hours(ow_ticket, one_way=True)
        self.assertAlmostEqual(ow_to, 1280 / 60.0, places=2)
        self.assertEqual(ow_back, 0.0)

        # Round-trip без ?t=, где пересадка только на пути туда
        rt_no_t = {"duration": 1900, "duration_to": 700, "duration_back": 700, "transfers": 1, "return_transfers": 0}
        rt_to, rt_back = flight_finder.extract_leg_durations_hours(rt_no_t, one_way=False)
        self.assertAlmostEqual(rt_to, 1200 / 60.0, places=2)
        self.assertAlmostEqual(rt_back, 700 / 60.0, places=2)

    @patch("flight_finder.flight_finder.save_csv")
    def test_hourly_smart_mode_price_drop_and_no_spam(self, _mock_csv):
        from datetime import datetime, timedelta
        from ui.rich_views import render_flights_menu

        lm = LightMonitor(self.app, self.tg, store=self.store)
        fm = FlightMonitor(self.app, self.tg, store=self.store)
        mm = MenuManager(self.app, self.tg, light_monitor=lm, flight_monitor=fm)
        auto = Automations(self.app, self.tg, mm)
        router = Router(self.app, mm, lm, auto, self.tg, flight_monitor=fm)

        router.inline_callback("telegram_callback", {"command": "/flights:mode:hourly_smart", "chat_id": 12345}, {})
        router.inline_callback("telegram_callback", {"command": "/flights:interval:2", "chat_id": 12345}, {})
        self.assertEqual(fm.check_mode, "hourly_smart")
        self.assertEqual(fm.check_interval_hours, 2)
        html_menu = render_flights_menu(fm.status_summary())
        self.assertIn("Каждые 2 ч (умно)", html_menu)
        self.assertIn("/flights:mode:hourly_smart", html_menu)

        def make_row(price):
            return [{
                "origin": "MOW", "destination": "SGN", "one_way": False,
                "price": price, "airline": "SU",
                "depart": "2027-02-14 21:55", "return": "2027-03-14 10:00",
                "stay_days": 28, "transfers_to": 0, "transfers_back": 0,
                "hours_to": 10.5, "hours_back": 11.0,
                "link": "https://www.aviasales.ru/search/1",
                "trip_link": "https://ru.trip.com/flights/1",
            }]

        with patch.object(fm, "get_token", return_value="tok"):
            # 1-я умная проверка: раньше было 0 билетов -> алерт о появлении
            with patch("flight_finder.flight_finder.collect", return_value=make_row(52000)):
                fm.run_search(send_report=False, smart_alert=True, async_run=False)
            self.assertEqual(len(self.tg.notifications), 1)

            # 2-я умная проверка: цена не изменилась -> тишина (без спама)
            with patch("flight_finder.flight_finder.collect", return_value=make_row(52000)):
                fm.run_search(send_report=False, smart_alert=True, async_run=False)
            self.assertEqual(len(self.tg.notifications), 1)

            # 3-я умная проверка: новый минимум (46 500 ₽) -> Rich HTML алерт о падении цены
            with patch("flight_finder.flight_finder.collect", return_value=make_row(46500)):
                fm.run_search(send_report=False, smart_alert=True, async_run=False)
            self.assertEqual(len(self.tg.notifications), 2)
            drop_rich = self.tg.notifications[-1][3]
            self.assertIn("Умный алерт", drop_rich)
            self.assertIn("Новый минимум", drop_rich)
            self.assertIn("46 500", drop_rich)

        # Проверяем расписание tick(): запускает поиск когда прошёл интервал, и не раньше
        fm.deals_enabled = False
        fm.last_hourly_check_ts = (datetime.now() - timedelta(hours=3)).isoformat(timespec="seconds")
        with patch.object(fm, "run_search") as mock_run:
            fm.tick()
            mock_run.assert_called_once_with(send_report=False, smart_alert=True, async_run=True)
            mock_run.reset_mock()
            fm.tick()
            mock_run.assert_not_called()

    def test_deals_fetcher_dedup_alerts_and_submenu_ui(self):
        import json as _json
        from services.flight_deals import FlightDealsFetcher
        from ui.rich_views import render_flights_menu

        sample_tp = _json.dumps({
            "data": [{
                "airline_title": "Aeroflot",
                "origin": "MOW", "origin_name": "Москва",
                "destination": "SGN", "destination_name": "Хошимин",
                "departure_at": "2027-02-14T20:00:00+03:00",
                "title": "Спецпредложение Москва — Хошимин",
                "link": "/search/MOW1402SGN1",
                "price": 24900,
            }]
        })
        sample_rss = (
            '<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel>'
            '<item><title>Горящая распродажа во Вьетнам с промокодом VIET2027 за 19900 руб</title>'
            '<link>https://vandrouki.ru/vietnam-sale/</link>'
            '<description>Прямые рейсы в Нячанг и Хошимин</description>'
            '<pubDate>Mon, 30 Nov 2026 18:00:00 +0000</pubDate></item>'
            '<item><title>Прямые рейсы из Петербурга в Ижевск за 2000 руб</title>'
            '<link>https://vandrouki.ru/izhevsk/</link>'
            '<description>Дешёвые билеты в Ижевск</description>'
            '<pubDate>Mon, 30 Nov 2026 16:00:00 +0000</pubDate></item>'
            '</channel></rss>'
        )
        sample_tg = (
            '<div data-post="samokatus/1001"><div class="tgme_widget_message_text">'
            'Распродажа в Таиланд и Вьетнам от 21 000 ₽ '
            '<a href="https://samokatus.ru/asia-sale/">подробнее</a>'
            '</div></div>'
        )

        def fake_get(url, timeout=10):
            if "get_special_offers" in url:
                return sample_tp
            if "vandrouki.ru/feed" in url:
                return sample_rss
            if "t.me/s/" in url:
                return sample_tg
            raise OSError("skip other feed")

        fetcher = FlightDealsFetcher(self.app, cfg={
            "rss_feeds": [("Vandrouki", "https://vandrouki.ru/feed/")],
            "telegram_channels": ["samokatus"],
        })
        fm = FlightMonitor(self.app, self.tg, store=self.store, deals_fetcher=fetcher)
        self.assertTrue(fm.deals_only_my_routes)  # По умолчанию только своё направление
        fm.set_origins(["MOW"])
        fm.set_destinations(["SGN", "CXR"])

        with patch("services.flight_deals._http_get_text", side_effect=fake_get):
            with patch.object(fm, "get_token", return_value="tok"):
                deals = fm.run_deals_check(send_alert=True, async_run=False)

        # Ижевск должен быть полностью отфильтрован, остаются только 3 акции по Вьетнаму
        self.assertEqual(len(deals), 3)
        self.assertFalse(any("Ижевск" in d.get("title", "") for d in deals))
        self.assertTrue(any(d.get("promo_code") == "VIET2027" for d in deals))
        self.assertTrue(all(d.get("matches_route") for d in deals))
        self.assertEqual(len(self.tg.notifications), 1)
        alert_rich = self.tg.notifications[0][3]
        self.assertIn("Скидки и акции", alert_rich)
        self.assertIn("VIET2027", alert_rich)

        # Повторная проверка тех же постов НЕ шлёт повторный алерт (дедупликация seen_ids)
        with patch("services.flight_deals._http_get_text", side_effect=fake_get):
            with patch.object(fm, "get_token", return_value="tok"):
                fm.run_deals_check(send_alert=True, async_run=False)
        self.assertEqual(len(self.tg.notifications), 1)

        # Проверяем подменю скидок и роутинг кнопок
        lm = LightMonitor(self.app, self.tg, store=self.store)
        mm = MenuManager(self.app, self.tg, light_monitor=lm, flight_monitor=fm)
        auto = Automations(self.app, self.tg, mm)
        router = Router(self.app, mm, lm, auto, self.tg, flight_monitor=fm)

        router.inline_callback("telegram_callback", {"command": "/menu:flights_deals", "chat_id": 12345}, {})
        self.assertEqual(mm.current_menu, "flights_deals")
        deals_html = render_flights_menu(fm.status_summary(), sub_menu="deals")
        self.assertIn("🔥 Скидки по направлению:", deals_html)
        self.assertIn("<table bordered striped compact>", deals_html)
        self.assertIn("VIET2027", deals_html)

        with patch.object(fm, "run_deals_check"):
            router.inline_callback("telegram_callback", {"command": "/flights:deals_filter", "chat_id": 12345}, {})
        self.assertFalse(fm.deals_only_my_routes)
        router.inline_callback("telegram_callback", {"command": "/flights:deals_toggle", "chat_id": 12345}, {})
        self.assertFalse(fm.deals_enabled)

    def test_llm_client_gemini_openai_and_graceful_fallback(self):
        import json as _json
        import urllib.request
        from unittest.mock import MagicMock
        from services.llm_client import LLMClient

        sample_deals = [
            {"id": "d1", "source": "Vandrouki", "title": "Вьетнам 19900₽", "text": "Акция", "price": 19900},
            {"id": "d2", "source": "@spam", "title": "Купите eSIM", "text": "реклама erid:123", "price": None},
        ]
        ctx = {"origins": ["MOW"], "destinations": ["SGN"], "max_price": 60000, "keywords": ["вьетнам", "sgn"]}

        # 1. Gemini provider mock (auto-detects both AIza... and AQ.... keys)
        gem = LLMClient(self.app, cfg={"enabled": True, "provider": "auto", "api_key": "AQ.FakeKey123"})
        self.assertTrue(gem.is_configured())
        self.assertIn("Gemini", gem.provider_label())
        self.assertIn("gemini-3.5-flash-lite", gem.provider_label())
        gem_payload = {
            "candidates": [{
                "content": {
                    "parts": [{
                        "text": _json.dumps({
                            "digest": "Отличная распродажа во Вьетнам за 19 900 ₽.",
                            "items": [
                                {"id": "d1", "score": 9, "matches_route": True, "summary": "Москва → Вьетнам за 19 900 ₽", "promo_code": "FLYVN"},
                                {"id": "d2", "score": 1, "matches_route": False, "summary": "Реклама", "promo_code": ""},
                            ],
                        }, ensure_ascii=False)
                    }]
                }
            }]
        }
        mock_resp = MagicMock()
        mock_resp.__enter__.return_value.read.return_value = _json.dumps(gem_payload).encode("utf-8")
        with patch.object(urllib.request, "urlopen", return_value=mock_resp):
            res = gem.analyze_deals(sample_deals, ctx)
        self.assertTrue(res["used_llm"])
        self.assertEqual(len(res["items"]), 1)
        self.assertEqual(res["items"][0]["id"], "d1")
        self.assertEqual(res["items"][0]["promo_code"], "FLYVN")

        # 2. OpenAI-compatible provider (DeepSeek) + fallback on error
        ds = LLMClient(self.app, cfg={"enabled": True, "provider": "deepseek", "api_key": "sk-fake"})
        ds_payload = {
            "choices": [{"message": {"content": _json.dumps({"verdict": "Стоит брать — цена ниже средней."})}}]
        }
        mock_ds = MagicMock()
        mock_ds.__enter__.return_value.read.return_value = _json.dumps(ds_payload).encode("utf-8")
        flights = [{"origin": "MOW", "destination": "SGN", "price": 45000, "hours_to": 14.0, "one_way": False}]
        with patch.object(urllib.request, "urlopen", return_value=mock_ds):
            verdict = ds.evaluate_flights(flights, {}, ctx)
        self.assertIn("Стоит брать", verdict)

        # При сетевой ошибке LLM без падения возвращается эвристика
        brazil_deals = sample_deals + [
            {"id": "d3", "source": "Vandrouki", "title": "Бразилия + Марокко", "text": "Тур по Америке", "price": None},
        ]
        with patch.object(urllib.request, "urlopen", side_effect=OSError("network down")):
            fb = ds.analyze_deals(brazil_deals, {"origins": ["MOW"], "destinations": ["SGN"], "max_price": 60000, "keywords": ["вьетнам", "ази", "sgn"]})
            fb_verdict = ds.evaluate_flights(flights, {"MOW->SGN:rt": {"min_price": 50000}}, ctx)
        self.assertFalse(fb["used_llm"])
        by_id = {d["id"]: d for d in fb["items"]}
        self.assertNotIn("d2", by_id)  # реклама отсеяна эвристикой
        self.assertTrue(by_id["d1"]["matches_route"])
        self.assertFalse(by_id["d3"]["matches_route"])  # «Бразилия» не должна совпадать с «ази»
        self.assertIn("Новый минимум", fb_verdict)

    def test_exact_pair_drilldown_and_split_one_way_combo(self):
        from flight_finder import flight_finder
        from ui.rich_views import render_flights_menu

        def fake_fetch(origin, dep_q, ret_q="", token=None, destination="SGN",
                       currency="rub", one_way=False, raise_on_error=False,
                       direct=False, limit=1000, page=1):
            if not one_way:
                # Месячный кэш возвращает только более дешёвый 2-пересадочный MU, затеняющий 1-пересадочный 3U
                if dep_q == "2027-02" and ret_q == "2027-03":
                    return [{
                        "departure_at": "2027-02-15T20:00:00+03:00",
                        "return_at": "2027-03-15T10:00:00+07:00",
                        "price": 61464,
                        "airline": "MU",
                        "transfers": 2,
                        "return_transfers": 1,
                        "duration": 2110,
                        "duration_to": 845,
                        "duration_back": 850,
                        "link": "/search/MOW1502SGN15031",
                    }]
                # Точный запрос по паре дат раскрывает 1-пересадочный 3U за 64 689 ₽
                if dep_q == "2027-02-15" and ret_q == "2027-03-15":
                    return [{
                        "departure_at": "2027-02-15T21:55:00+03:00",
                        "return_at": "2027-03-15T02:30:00+07:00",
                        "price": 64689,
                        "airline": "3U",
                        "transfers": 1,
                        "return_transfers": 1,
                        "duration": 2180,
                        "duration_to": 705,
                        "duration_back": 800,
                        "link": "/search/MOW1502SGN15031?t=3U18026421001802733300001280SVOTFUSGN18050000001805054000000900SGNTFUSVO_x_64689",
                    }]
                return []
            # One-way кэш даёт составной маршрут 14.02 -> 12.03 (26 дн.): 3U 29 239 ₽ + CA 25 054 ₽ = 54 293 ₽
            if origin == "MOW" and destination == "SGN" and dep_q == "2027-02":
                return [{
                    "departure_at": "2027-02-14T21:55:00+03:00",
                    "price": 29239,
                    "airline": "3U",
                    "transfers": 1,
                    "duration": 1280,
                    "duration_to": 705,
                    "link": "/search/MOW1402SGN1",
                }]
            if origin == "SGN" and destination == "MOW" and dep_q == "2027-03":
                return [{
                    "departure_at": "2027-03-12T02:30:00+07:00",
                    "price": 25054,
                    "airline": "CA",
                    "transfers": 1,
                    "duration": 995,
                    "duration_to": 810,
                    "link": "/search/SGN1203MOW1",
                }]
            return []

        with patch("flight_finder.flight_finder.fetch", side_effect=fake_fetch):
            rows = flight_finder.collect(
                token="tok", origins=["MOW"], destinations=["SGN"],
                depart_from="2027-02-14", depart_to="2027-02-15",
                stay_min_days=26, stay_max_days=30,
                max_price=65000, max_transfers=1, max_duration_hours=24, delay=0,
            )

        self.assertEqual(len(rows), 2)
        # 1-й по цене — сборный 2xOW (54 293 ₽, 14.02 -> 12.03, 26 дн.)
        self.assertEqual(rows[0]["price"], 54293)
        self.assertTrue(rows[0]["split_ticket"])
        self.assertEqual(rows[0]["airline"], "3U+CA")
        self.assertEqual(rows[0]["stay_days"], 26)
        self.assertIn("/search/MOW1402SGN12031", rows[0]["link"])
        # 2-й — раскрытый точным запросом 1-пересадочный RT (64 689 ₽, 15.02 -> 15.03, 28 дн.)
        self.assertEqual(rows[1]["price"], 64689)
        self.assertFalse(rows[1]["split_ticket"])
        self.assertEqual(rows[1]["airline"], "3U")

        fm = FlightMonitor(self.app, self.tg, store=self.store)
        fm.last_results = rows
        fm.last_total = len(rows)
        html_out = render_flights_menu(fm.status_summary())
        self.assertIn("🧩 3U+CA", html_out)
        self.assertIn("54 293 ₽", html_out)

    def test_deals_date_and_route_filtering(self):
        import json as _json
        from datetime import date as _date
        from services.flight_deals import FlightDealsFetcher, deal_matches_dates

        # Прямые проверки deal_matches_dates для поездки 12–15 февр 2027 (обратно до 20 мар 2027)
        d_from, d_to, stay_max = "2027-02-12", "2027-02-15", 33
        ref_today = _date(2026, 12, 1)

        self.assertFalse(deal_matches_dates(
            {"kind": "special_offer", "published_at": "2026-12-02", "title": "Москва → Хошимин"},
            d_from, d_to, stay_max, today=ref_today,
        ))
        self.assertFalse(deal_matches_dates(
            {"kind": "special_offer", "published_at": "2027-08-20", "title": "Москва → Дананг"},
            d_from, d_to, stay_max, today=ref_today,
        ))
        self.assertTrue(deal_matches_dates(
            {"kind": "special_offer", "published_at": "2027-02-14", "title": "Москва → Хошимин"},
            d_from, d_to, stay_max, today=ref_today,
        ))
        self.assertFalse(deal_matches_dates(
            {"kind": "telegram", "title": "Москва → Нячанг за 18 500 ₽ (сегодня в ночь)", "text": "Вылет сегодня"},
            d_from, d_to, stay_max, today=ref_today,
        ))
        self.assertFalse(deal_matches_dates(
            {"kind": "rss", "title": "Прямые рейсы во Вьетнам", "text": "Вылеты 2 и 4 декабря за 14 900 руб"},
            d_from, d_to, stay_max, today=ref_today,
        ))
        self.assertTrue(deal_matches_dates(
            {"kind": "rss", "title": "Распродажа во Вьетнам", "text": "Перелёты с января по март 2027 от 29 000 руб"},
            d_from, d_to, stay_max, today=ref_today,
        ))
        self.assertIsNone(deal_matches_dates(
            {"kind": "rss", "title": "Промокод VIET2027 во Вьетнам", "text": "Скидка 10% на билеты"},
            d_from, d_to, stay_max, today=ref_today,
        ))

        # Сквозной фильтр fetch_all: вылеты в декабре и «сегодня в ночь» отсеиваются, февраль 2027 остаётся
        sample_tp = _json.dumps({
            "data": [
                {"origin": "MOW", "destination": "SGN", "destination_name": "Хошимин",
                 "departure_at": "2026-12-02T19:00:00+03:00", "price": 30181, "link": "/dec"},
                {"origin": "MOW", "destination": "SGN", "destination_name": "Хошимин",
                 "departure_at": "2027-02-14T19:00:00+03:00", "price": 28900, "link": "/feb"},
            ]
        })
        sample_rss = (
            '<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel>'
            '<item><title>Прямые рейсы Аэрофлота во Вьетнам</title>'
            '<link>https://vandrouki.ru/dec-vn/</link>'
            '<description>Вылеты 2 и 4 декабря за 14900 руб</description></item>'
            '<item><title>Распродажа во Вьетнам на февраль 2027</title>'
            '<link>https://vandrouki.ru/feb-vn/</link>'
            '<description>Билеты в Хошимин и Нячанг в феврале и марте 2027 от 35000 руб</description></item>'
            '</channel></rss>'
        )

        def fake_get(url, timeout=10):
            if "get_special_offers" in url:
                return sample_tp
            if "vandrouki.ru/feed" in url:
                return sample_rss
            raise OSError("skip")

        fetcher = FlightDealsFetcher(self.app, cfg={
            "rss_feeds": [("Vandrouki", "https://vandrouki.ru/feed/")],
            "telegram_channels": [],
        })
        with patch("services.flight_deals._http_get_text", side_effect=fake_get):
            items = fetcher.fetch_all(
                token="tok", origins=["MOW"], destinations=["SGN"],
                only_my_routes=True, depart_from=d_from, depart_to=d_to, stay_max_days=stay_max,
            )
        links = [x["link"] for x in items]
        self.assertEqual(len(items), 2)
        self.assertTrue(any("/feb" in ln for ln in links))
        self.assertTrue(any("feb-vn" in ln for ln in links))
        self.assertFalse(any("/dec" in ln or "dec-vn" in ln for ln in links))


if __name__ == "__main__":
    unittest.main()

