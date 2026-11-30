import os
import threading
from datetime import date, datetime, timedelta
from html import escape

from config import FLIGHT_CONFIG
from flight_finder import flight_finder
from services.flight_deals import FlightDealsFetcher, build_route_keywords
from services.llm_client import LLMClient
from ui import rich_views


class FlightMonitor:
    """
    Сервис поиска авиабилетов (Aviasales / Travelpayouts + прямые ссылки на Trip.com)
    с почасовым умным мониторингом падения цен, агрегатором скидок/новостей
    и опциональным ИИ-анализом (Gemini / OpenAI-совместимые API).
    """

    _MIN_PRICE = 10000
    _MAX_PRICE = 500000
    _MIN_STAY = 1
    _MAX_STAY = 180
    _VALID_CHECK_MODES = ("daily", "hourly_smart", "hourly_always")
    _MAX_SEEN_DEALS = 250

    def __init__(self, app, telegram_api, store=None, on_update=None,
                 llm_client=None, deals_fetcher=None):
        self.app = app
        self.telegram = telegram_api
        self.store = store or telegram_api.store
        self.on_update = on_update
        self.llm = llm_client or LLMClient(app)
        self.deals_fetcher = deals_fetcher or FlightDealsFetcher(app)
        self.is_searching = False
        self.is_checking_deals = False
        self._lock = threading.Lock()
        self._deals_lock = threading.Lock()

        saved = self.store.get("flight_monitor", {})
        if not isinstance(saved, dict):
            saved = {}

        # Пользовательский кэш названий аэропортов, найденных через поиск по БД Aviasales
        saved_custom = saved.get("custom_airports")
        self.custom_airports = dict(saved_custom) if isinstance(saved_custom, dict) else {}

        # Результаты последнего поиска аэропортов по базе Aviasales
        self.place_search_query = saved.get("place_search_query") or ""
        self.place_search_results = (
            list(saved["place_search_results"])
            if isinstance(saved.get("place_search_results"), list)
            else []
        )

        default_origins = list(FLIGHT_CONFIG.get("origins", ["GOJ", "MOW"]))
        saved_origins = saved.get("origins")
        if isinstance(saved_origins, list) and saved_origins:
            self.origins = [str(o).upper().strip() for o in saved_origins if o]
        else:
            self.origins = default_origins

        cfg_dests = FLIGHT_CONFIG.get("destinations") or (
            [FLIGHT_CONFIG["destination"]] if FLIGHT_CONFIG.get("destination") else ["SGN", "DAD"]
        )
        saved_dests = saved.get("destinations")
        if isinstance(saved_dests, list) and saved_dests:
            self.destinations = [str(d).upper().strip() for d in saved_dests if d]
        elif saved.get("destination"):
            self.destinations = [str(saved["destination"]).upper().strip()]
        else:
            self.destinations = [str(d).upper().strip() for d in cfg_dests if d]

        self.depart_from = self._normalize_date(
            saved.get("depart_from") or FLIGHT_CONFIG.get("depart_from", "2027-01-25"),
            fallback="2027-01-25",
        )
        self.depart_to = self._normalize_date(
            saved.get("depart_to") or FLIGHT_CONFIG.get("depart_to", "2027-02-05"),
            fallback="2027-02-05",
        )
        if self.depart_to < self.depart_from:
            self.depart_to = self.depart_from

        d_init = date.fromisoformat(self.depart_from)
        self.cal_year = int(saved.get("cal_year") or d_init.year)
        self.cal_month = max(1, min(12, int(saved.get("cal_month") or d_init.month)))
        self.cal_pick_step = (
            saved.get("cal_pick_step")
            if saved.get("cal_pick_step") in ("from", "to")
            else "from"
        )

        self.stay_min_days = max(
            self._MIN_STAY,
            int(saved.get("stay_min_days") or FLIGHT_CONFIG.get("stay_min_days", 27)),
        )
        self.stay_max_days = max(
            self.stay_min_days,
            int(saved.get("stay_max_days") or FLIGHT_CONFIG.get("stay_max_days", 33)),
        )
        self.one_way = bool(saved.get("one_way", FLIGHT_CONFIG.get("one_way", False)))

        self.enabled = bool(saved.get("enabled", FLIGHT_CONFIG.get("enabled", True)))
        self.check_time = self._normalize_time(
            saved.get("check_time") or FLIGHT_CONFIG.get("check_time", "10:00")
        )
        self.max_price = int(saved.get("max_price") or FLIGHT_CONFIG.get("max_price", 60000))
        self.max_transfers = int(
            saved.get("max_transfers")
            if saved.get("max_transfers") is not None
            else FLIGHT_CONFIG.get("max_transfers", 2)
        )
        self.max_duration_hours = int(
            saved.get("max_duration_hours")
            or FLIGHT_CONFIG.get("max_duration_hours", 36)
        )
        self.last_check = saved.get("last_check")
        self.last_results = saved.get("last_results", [])
        self.last_total = int(saved.get("last_total", len(self.last_results)))
        self.last_counts_by_dest = (
            dict(saved["last_counts_by_dest"])
            if isinstance(saved.get("last_counts_by_dest"), dict)
            else {}
        )
        self.last_error = saved.get("last_error")
        self.last_daily_sent_date = saved.get("last_daily_sent_date")

        raw_mode = saved.get("check_mode") or FLIGHT_CONFIG.get("check_mode", "daily")
        self.check_mode = raw_mode if raw_mode in self._VALID_CHECK_MODES else "daily"
        self.check_interval_hours = max(
            1,
            min(12, int(saved.get("check_interval_hours") or FLIGHT_CONFIG.get("check_interval_hours", 1))),
        )
        self.last_hourly_check_ts = saved.get("last_hourly_check_ts")
        saved_hist = saved.get("best_price_history")
        self.best_price_history = dict(saved_hist) if isinstance(saved_hist, dict) else {}
        self.last_ai_verdict = saved.get("last_ai_verdict") or ""

        self.deals_enabled = bool(saved.get("deals_enabled", FLIGHT_CONFIG.get("deals_enabled", True)))
        self.deals_only_my_routes = bool(
            saved.get("deals_only_my_routes", FLIGHT_CONFIG.get("deals_only_my_routes", True))
        )
        self.deals_last_check = saved.get("deals_last_check")
        self.deals_last_check_ts = saved.get("deals_last_check_ts")
        self.deals_last_digest = saved.get("deals_last_digest") or ""
        saved_deals = saved.get("deals_items")
        self.deals_items = list(saved_deals) if isinstance(saved_deals, list) else []
        saved_seen = saved.get("deals_seen_ids")
        self.deals_seen_ids = list(saved_seen)[-self._MAX_SEEN_DEALS:] if isinstance(saved_seen, list) else []
        self.deals_error = saved.get("deals_error")

    @property
    def destination(self):
        return self.destinations[0] if self.destinations else "SGN"

    # ───────────── Персистентность и валидация ─────────────

    @staticmethod
    def _normalize_time(value):
        try:
            parts = str(value).strip().split(":")
            h = max(0, min(23, int(parts[0])))
            m = max(0, min(59, int(parts[1])))
            return f"{h:02d}:{m:02d}"
        except Exception:
            return "10:00"

    @staticmethod
    def _normalize_date(value, fallback="2027-01-25"):
        try:
            if isinstance(value, datetime):
                return value.date().isoformat()
            if isinstance(value, date):
                return value.isoformat()
            return date.fromisoformat(str(value).strip()).isoformat()
        except Exception:
            return fallback

    def _save_state(self):
        self.store.set("flight_monitor", {
            "origins": self.origins,
            "destinations": self.destinations,
            "destination": self.destination,
            "custom_airports": self.custom_airports,
            "place_search_query": self.place_search_query,
            "place_search_results": self.place_search_results,
            "depart_from": self.depart_from,
            "depart_to": self.depart_to,
            "cal_year": self.cal_year,
            "cal_month": self.cal_month,
            "cal_pick_step": self.cal_pick_step,
            "stay_min_days": self.stay_min_days,
            "stay_max_days": self.stay_max_days,
            "one_way": self.one_way,
            "enabled": self.enabled,
            "check_time": self.check_time,
            "max_price": self.max_price,
            "max_transfers": self.max_transfers,
            "max_duration_hours": self.max_duration_hours,
            "last_check": self.last_check,
            "last_results": self.last_results,
            "last_total": self.last_total,
            "last_counts_by_dest": self.last_counts_by_dest,
            "last_error": self.last_error,
            "last_daily_sent_date": self.last_daily_sent_date,
            "check_mode": self.check_mode,
            "check_interval_hours": self.check_interval_hours,
            "last_hourly_check_ts": self.last_hourly_check_ts,
            "best_price_history": self.best_price_history,
            "last_ai_verdict": self.last_ai_verdict,
            "deals_enabled": self.deals_enabled,
            "deals_only_my_routes": self.deals_only_my_routes,
            "deals_last_check": self.deals_last_check,
            "deals_last_check_ts": self.deals_last_check_ts,
            "deals_last_digest": self.deals_last_digest,
            "deals_items": self.deals_items,
            "deals_seen_ids": self.deals_seen_ids[-self._MAX_SEEN_DEALS:],
            "deals_error": self.deals_error,
        })

    def get_token(self):
        return (
            FLIGHT_CONFIG.get("tp_token")
            or os.getenv("TP_TOKEN")
            or getattr(flight_finder, "TOKEN", None)
            or ""
        ).strip()

    def origin_options(self):
        opts = dict(getattr(flight_finder, "ORIGIN_AIRPORTS", {}))
        cfg_opts = FLIGHT_CONFIG.get("origin_options")
        if isinstance(cfg_opts, dict):
            opts.update(cfg_opts)
        for code in self.origins:
            opts.setdefault(code, self.custom_airports.get(code, code))
        return opts

    def destination_options(self):
        opts = dict(getattr(flight_finder, "DESTINATION_AIRPORTS", {}))
        cfg_opts = FLIGHT_CONFIG.get("destination_options")
        if isinstance(cfg_opts, dict):
            opts.update(cfg_opts)
        for code in self.destinations:
            opts.setdefault(code, self.custom_airports.get(code, code))
        return opts

    def city_name(self, code):
        code = str(code).upper().strip()
        return (
            self.custom_airports.get(code)
            or self.origin_options().get(code)
            or self.destination_options().get(code)
            or code
        )

    def search_airports(self, query):
        """
        Ищет аэропорты и города в базе Aviasales по названию страны, города или коду IATA.
        Сохраняет найденные названия в custom_airports и возвращает список результатов.
        """
        q = str(query or "").strip()
        if not q:
            return []
        found = flight_finder.search_places(q, locale="ru", limit=12)
        for item in found:
            code = item.get("code")
            name = item.get("name")
            if code and name:
                self.custom_airports[code] = name
        self.place_search_query = q
        self.place_search_results = found
        self._save_state()
        self.app.log(f"[FLIGHTS] Airport DB search '{q}': found {len(found)} items")
        return found

    def clear_airport_search(self):
        self.place_search_query = ""
        self.place_search_results = []
        self._save_state()

    def append_search_char(self, ch):
        """Добавляет символ из встроенной в сообщение клавиатуры и запускает поиск от 2 букв."""
        c = str(ch or "")
        if not c:
            return
        new_q = (self.place_search_query or "") + c
        self.place_search_query = new_q
        if len(new_q.strip()) >= 2:
            self.search_airports(new_q.strip())
        else:
            self._save_state()

    def backspace_search_char(self):
        """Удаляет последний символ из поисковой строки встроенной клавиатуры."""
        cur = self.place_search_query or ""
        if not cur:
            return
        new_q = cur[:-1]
        self.place_search_query = new_q
        if len(new_q.strip()) >= 2:
            self.search_airports(new_q.strip())
        else:
            self.place_search_results = []
            self._save_state()

    def status_summary(self):
        """Сводка состояния для отрисовки меню и табличного отчёта в Telegram."""
        dest_labels = [f"{self.city_name(c)} ({c})" for c in self.destinations]
        return {
            "enabled": self.enabled,
            "check_time": self.check_time,
            "max_price": self.max_price,
            "default_max_price": int(FLIGHT_CONFIG.get("max_price", 60000)),
            "origins": list(self.origins),
            "origins_labels": [f"{self.city_name(c)} ({c})" for c in self.origins],
            "destinations": list(self.destinations),
            "destinations_labels": dest_labels,
            "destination": self.destination,
            "destination_label": ", ".join(dest_labels),
            "origin_options": self.origin_options(),
            "destination_options": self.destination_options(),
            "origin_groups": dict(getattr(flight_finder, "ORIGIN_GROUPS", {})),
            "destination_groups": dict(getattr(flight_finder, "DESTINATION_GROUPS", {})),
            "place_search_query": self.place_search_query,
            "place_search_results": list(self.place_search_results),
            "depart_from": self.depart_from,
            "depart_to": self.depart_to,
            "cal_year": self.cal_year,
            "cal_month": self.cal_month,
            "cal_pick_step": self.cal_pick_step,
            "stay_min_days": self.stay_min_days,
            "stay_max_days": self.stay_max_days,
            "one_way": self.one_way,
            "max_transfers": self.max_transfers,
            "max_duration_hours": self.max_duration_hours,
            "has_token": bool(self.get_token()),
            "is_searching": self.is_searching,
            "last_check": self.last_check,
            "last_results": list(self.last_results),
            "last_total": self.last_total,
            "last_counts_by_dest": dict(self.last_counts_by_dest),
            "last_error": self.last_error,
            "check_mode": self.check_mode,
            "check_interval_hours": self.check_interval_hours,
            "best_price_history": dict(self.best_price_history),
            "last_ai_verdict": self.last_ai_verdict,
            "llm_configured": self.llm.is_configured(),
            "llm_provider_label": self.llm.provider_label(),
            "deals_enabled": self.deals_enabled,
            "deals_only_my_routes": self.deals_only_my_routes,
            "deals_last_check": self.deals_last_check,
            "deals_last_digest": self.deals_last_digest,
            "deals_items": list(self.deals_items),
            "deals_matched_count": sum(1 for d in self.deals_items if d.get("matches_route")),
            "deals_error": self.deals_error,
            "is_checking_deals": self.is_checking_deals,
        }

    # ───────────── Настройка маршрута (Откуда / Куда — мультивыбор) ─────────────

    def toggle_origin(self, code):
        """Включает или выключает аэропорт вылета (оставляя минимум один выбранный)."""
        code = str(code).upper().strip()
        if not code:
            return
        if code in self.origins:
            if len(self.origins) > 1:
                self.origins = [o for o in self.origins if o != code]
        else:
            self.origins.append(code)
        self._save_state()
        self.app.log(f"[FLIGHTS] Origins updated: {self.origins}")

    def set_origins(self, codes):
        cleaned = [str(c).upper().strip() for c in codes if c and str(c).strip()]
        if cleaned:
            self.origins = cleaned
            self._save_state()
            self.app.log(f"[FLIGHTS] Origins set to: {self.origins}")

    def toggle_destination(self, code):
        """Включает или выключает аэропорт назначения (оставляя минимум один выбранный)."""
        code = str(code).upper().strip()
        if not code:
            return
        if code in self.destinations:
            if len(self.destinations) > 1:
                self.destinations = [d for d in self.destinations if d != code]
        else:
            self.destinations.append(code)
        self._save_state()
        self.app.log(f"[FLIGHTS] Destinations updated: {self.destinations}")

    def set_destinations(self, codes):
        cleaned = [str(c).upper().strip() for c in codes if c and str(c).strip()]
        if cleaned:
            self.destinations = cleaned
            self._save_state()
            self.app.log(f"[FLIGHTS] Destinations set to: {self.destinations}")

    def set_destination(self, code):
        code = str(code).upper().strip()
        if not code:
            return
        self.destinations = [code]
        self._save_state()
        self.app.log(f"[FLIGHTS] Destination set to: {self.destinations}")

    # ───────────── Настройка дат (интерактивный календарь), длительности и пересадок ─────────────

    def shift_calendar_month(self, delta_months):
        """Листает отображаемый месяц календаря вперёд или назад."""
        total_months = (self.cal_year * 12 + (self.cal_month - 1)) + int(delta_months)
        self.cal_year = max(2025, min(2035, total_months // 12))
        self.cal_month = (total_months % 12) + 1
        self._save_state()

    def set_calendar_month(self, year, month):
        """Переключает календарь на указанный год и месяц."""
        self.cal_year = max(2025, min(2035, int(year)))
        self.cal_month = max(1, min(12, int(month)))
        self._save_state()

    def set_calendar_pick_step(self, step):
        if step in ("from", "to"):
            self.cal_pick_step = step
            self._save_state()

    def pick_calendar_date(self, iso_date_str):
        """
        Обрабатывает нажатие на день в календаре:
        - 1-е нажатие (step='from') выбирает дату начала (и сразу ставит конец = началу для точной даты),
          переключая режим на выбор конца диапазона ('to').
        - 2-е нажатие (step='to') задаёт конец окна вылета (если нажата дата раньше начала — меняет их местами)
          и возвращает режим на 'from'.
        """
        try:
            picked = date.fromisoformat(str(iso_date_str).strip())
        except Exception:
            return
        self.cal_year = picked.year
        self.cal_month = picked.month

        if self.cal_pick_step == "from":
            self.depart_from = picked.isoformat()
            self.depart_to = picked.isoformat()
            self.cal_pick_step = "to"
        else:
            d_from = date.fromisoformat(self.depart_from)
            if picked < d_from:
                self.depart_from = picked.isoformat()
                self.depart_to = d_from.isoformat()
            else:
                self.depart_to = picked.isoformat()
            self.cal_pick_step = "from"

        self._save_state()
        self.app.log(
            f"[FLIGHTS] Calendar date picked ({iso_date_str}): "
            f"{self.depart_from} .. {self.depart_to} (next step: {self.cal_pick_step})"
        )

    def select_whole_calendar_month(self):
        """Выбирает весь текущий месяц календаря как окно вылета."""
        import calendar
        _, last_day = calendar.monthrange(self.cal_year, self.cal_month)
        self.depart_from = date(self.cal_year, self.cal_month, 1).isoformat()
        self.depart_to = date(self.cal_year, self.cal_month, last_day).isoformat()
        self.cal_pick_step = "from"
        self._save_state()
        self.app.log(f"[FLIGHTS] Selected whole month: {self.depart_from} .. {self.depart_to}")

    def shift_depart_from(self, delta_days):
        d_from = date.fromisoformat(self.depart_from) + timedelta(days=int(delta_days))
        d_to = date.fromisoformat(self.depart_to)
        if d_from > d_to:
            d_to = d_from
        self.depart_from = d_from.isoformat()
        self.depart_to = d_to.isoformat()
        self.cal_year = d_from.year
        self.cal_month = d_from.month
        self._save_state()
        self.app.log(f"[FLIGHTS] Departure window updated: {self.depart_from} .. {self.depart_to}")

    def shift_depart_to(self, delta_days):
        d_from = date.fromisoformat(self.depart_from)
        d_to = date.fromisoformat(self.depart_to) + timedelta(days=int(delta_days))
        if d_to < d_from:
            d_to = d_from
        self.depart_to = d_to.isoformat()
        self._save_state()
        self.app.log(f"[FLIGHTS] Departure window updated: {self.depart_from} .. {self.depart_to}")

    def shift_window(self, delta_days):
        """Сдвигает всё окно вылета (начало и конец) на delta_days дней."""
        delta = timedelta(days=int(delta_days))
        d_from = date.fromisoformat(self.depart_from) + delta
        d_to = date.fromisoformat(self.depart_to) + delta
        self.depart_from = d_from.isoformat()
        self.depart_to = d_to.isoformat()
        self._save_state()
        self.app.log(f"[FLIGHTS] Window shifted: {self.depart_from} .. {self.depart_to}")

    def set_window_span(self, span_days):
        """Задаёт ширину окна вылета от depart_from (например, 7, 14, 30 дней)."""
        d_from = date.fromisoformat(self.depart_from)
        d_to = d_from + timedelta(days=max(0, int(span_days)))
        self.depart_to = d_to.isoformat()
        self._save_state()
        self.app.log(f"[FLIGHTS] Window span set ({span_days}d): {self.depart_from} .. {self.depart_to}")

    def set_stay_range(self, min_days, max_days):
        mn = max(self._MIN_STAY, min(self._MAX_STAY, int(min_days)))
        mx = max(mn, min(self._MAX_STAY, int(max_days)))
        self.stay_min_days = mn
        self.stay_max_days = mx
        self._save_state()
        self.app.log(f"[FLIGHTS] Stay duration set: {self.stay_min_days}..{self.stay_max_days} days")

    def shift_stay_range(self, delta_days):
        delta = int(delta_days)
        span = max(0, self.stay_max_days - self.stay_min_days)
        new_min = max(self._MIN_STAY, min(self._MAX_STAY - span, self.stay_min_days + delta))
        new_max = min(self._MAX_STAY, new_min + span)
        self.set_stay_range(new_min, new_max)

    def set_max_transfers(self, transfers):
        self.max_transfers = max(0, min(4, int(transfers)))
        self._save_state()
        self.app.log(f"[FLIGHTS] Max transfers set to {self.max_transfers}")

    def set_max_duration(self, hours):
        self.max_duration_hours = max(6, min(72, int(hours)))
        self._save_state()
        self.app.log(f"[FLIGHTS] Max duration set to {self.max_duration_hours}h")

    def set_one_way(self, is_one_way):
        self.one_way = bool(is_one_way)
        self._save_state()
        self.app.log(f"[FLIGHTS] Trip mode set to {'one-way' if self.one_way else 'round-trip'}")

    def toggle_one_way(self):
        self.set_one_way(not self.one_way)

    # ───────────── Настройка расписания и бюджета ─────────────

    def toggle_enabled(self):
        self.enabled = not self.enabled
        self._save_state()
        self.app.log(f"[FLIGHTS] Auto check {'enabled' if self.enabled else 'disabled'} ({self.check_mode}, {self.check_time})")

    def set_check_mode(self, mode):
        mode = str(mode or "").strip()
        if mode not in self._VALID_CHECK_MODES:
            return
        self.check_mode = mode
        if mode != "daily":
            self.enabled = True
        self._save_state()
        self.app.log(f"[FLIGHTS] Check mode set to {self.check_mode} (every {self.check_interval_hours}h)")

    def set_check_interval_hours(self, hours):
        self.check_interval_hours = max(1, min(12, int(hours)))
        self._save_state()
        self.app.log(f"[FLIGHTS] Check interval set to {self.check_interval_hours}h")

    def toggle_deals_enabled(self):
        self.deals_enabled = not self.deals_enabled
        self._save_state()
        self.app.log(f"[DEALS] Deals monitoring {'enabled' if self.deals_enabled else 'disabled'}")

    def toggle_deals_only_my_routes(self):
        self.deals_only_my_routes = not self.deals_only_my_routes
        self._save_state()
        self.app.log(f"[DEALS] Only my routes filter: {self.deals_only_my_routes}")

    def set_check_time(self, hh_mm):
        normalized = self._normalize_time(hh_mm)
        self.check_time = normalized
        now_hm = datetime.now().strftime("%H:%M")
        if normalized > now_hm and self.last_daily_sent_date == datetime.now().strftime("%Y-%m-%d"):
            self.last_daily_sent_date = None
        self._save_state()
        self.app.log(f"[FLIGHTS] Daily check time set to {self.check_time}")

    def adjust_check_time(self, delta_minutes):
        h, m = (int(x) for x in self.check_time.split(":"))
        total = (h * 60 + m + int(delta_minutes)) % (24 * 60)
        new_h, new_m = divmod(total, 60)
        self.set_check_time(f"{new_h:02d}:{new_m:02d}")

    def adjust_max_price(self, delta_rub):
        self.max_price = max(
            self._MIN_PRICE,
            min(self._MAX_PRICE, self.max_price + int(delta_rub))
        )
        self._save_state()
        self.app.log(f"[FLIGHTS] Max price set to {self.max_price}")

    def reset_settings(self):
        self.origins = list(FLIGHT_CONFIG.get("origins", ["GOJ", "MOW"]))
        cfg_dests = FLIGHT_CONFIG.get("destinations") or (
            [FLIGHT_CONFIG["destination"]] if FLIGHT_CONFIG.get("destination") else ["SGN", "DAD"]
        )
        self.destinations = [str(d).upper().strip() for d in cfg_dests if d]
        self.place_search_query = ""
        self.place_search_results = []
        self.depart_from = self._normalize_date(FLIGHT_CONFIG.get("depart_from", "2027-01-25"))
        self.depart_to = self._normalize_date(FLIGHT_CONFIG.get("depart_to", "2027-02-05"))
        d_init = date.fromisoformat(self.depart_from)
        self.cal_year = d_init.year
        self.cal_month = d_init.month
        self.cal_pick_step = "from"
        self.stay_min_days = int(FLIGHT_CONFIG.get("stay_min_days", 27))
        self.stay_max_days = int(FLIGHT_CONFIG.get("stay_max_days", 33))
        self.one_way = bool(FLIGHT_CONFIG.get("one_way", False))
        self.enabled = bool(FLIGHT_CONFIG.get("enabled", True))
        self.check_time = self._normalize_time(FLIGHT_CONFIG.get("check_time", "10:00"))
        raw_mode = FLIGHT_CONFIG.get("check_mode", "daily")
        self.check_mode = raw_mode if raw_mode in self._VALID_CHECK_MODES else "daily"
        self.check_interval_hours = max(1, min(12, int(FLIGHT_CONFIG.get("check_interval_hours", 1))))
        self.deals_enabled = bool(FLIGHT_CONFIG.get("deals_enabled", True))
        self.deals_only_my_routes = bool(FLIGHT_CONFIG.get("deals_only_my_routes", True))
        self.max_price = int(FLIGHT_CONFIG.get("max_price", 60000))
        self.max_transfers = int(FLIGHT_CONFIG.get("max_transfers", 2))
        self.max_duration_hours = int(FLIGHT_CONFIG.get("max_duration_hours", 36))
        self._save_state()
        self.app.log("[FLIGHTS] Settings reset to defaults from FLIGHT_CONFIG")

    # ───────────── Поиск, почасовой мониторинг и скидки ─────────────

    @staticmethod
    def _elapsed_seconds(iso_ts, now):
        if not iso_ts:
            return None
        try:
            prev = datetime.fromisoformat(str(iso_ts))
            return (now - prev).total_seconds()
        except Exception:
            return None

    def _route_context(self):
        kw_info = build_route_keywords(self.origins, self.destinations, self.custom_airports)
        try:
            d_from = date.fromisoformat(self.depart_from)
            d_to = date.fromisoformat(self.depart_to)
            ret_from = "" if self.one_way else (d_from + timedelta(days=self.stay_min_days)).isoformat()
            ret_to = "" if self.one_way else (d_to + timedelta(days=self.stay_max_days)).isoformat()
        except Exception:
            ret_from, ret_to = "", ""
        return {
            "origins": list(self.origins),
            "destinations": list(self.destinations),
            "destinations_labels": [f"{self.city_name(c)} ({c})" for c in self.destinations],
            "depart_from": self.depart_from,
            "depart_to": self.depart_to,
            "return_from": ret_from,
            "return_to": ret_to,
            "stay_min_days": self.stay_min_days,
            "stay_max_days": self.stay_max_days,
            "one_way": self.one_way,
            "max_price": self.max_price,
            "max_transfers": self.max_transfers,
            "max_duration_hours": self.max_duration_hours,
            "keywords": kw_info["keywords"],
        }

    def _send_rich_notification(self, text, rich_html):
        try:
            return self.telegram.send_notification(
                text,
                parse_mode="html",
                rich_html=rich_html,
            )
        except TypeError:
            return self.telegram.send_notification(text, parse_mode="html")

    def tick(self, kwargs=None):
        """
        Вызывается раз в минуту из AppDaemon:
          1. Ежедневный дайджест в check_time
          2. Почасовая проверка билетов (в режимах hourly_smart / hourly_always)
          3. Ежечасный мониторинг скидок и новостей о распродажах (если deals_enabled)
        """
        now = datetime.now()
        today_str = now.strftime("%Y-%m-%d")
        now_hm = now.strftime("%H:%M")

        if self.enabled and not self.is_searching:
            if now_hm == self.check_time and self.last_daily_sent_date != today_str:
                self.last_daily_sent_date = today_str
                self.last_hourly_check_ts = now.isoformat(timespec="seconds")
                self._save_state()
                self.app.log(f"[FLIGHTS] Starting scheduled daily flight check at {now_hm}")
                self.run_search(send_report=True, async_run=True)
            elif self.check_mode in ("hourly_smart", "hourly_always"):
                elapsed = self._elapsed_seconds(self.last_hourly_check_ts, now)
                interval_sec = self.check_interval_hours * 3600
                if elapsed is None or elapsed >= interval_sec:
                    self.last_hourly_check_ts = now.isoformat(timespec="seconds")
                    self._save_state()
                    is_smart = self.check_mode == "hourly_smart"
                    self.app.log(
                        f"[FLIGHTS] Starting periodic flight check ({self.check_mode}, every {self.check_interval_hours}h)"
                    )
                    self.run_search(
                        send_report=(not is_smart),
                        smart_alert=is_smart,
                        async_run=True,
                    )

        if self.deals_enabled and not self.is_checking_deals:
            deals_elapsed = self._elapsed_seconds(self.deals_last_check_ts, now)
            if deals_elapsed is None or deals_elapsed >= 3600:
                self.deals_last_check_ts = now.isoformat(timespec="seconds")
                self._save_state()
                self.app.log("[DEALS] Starting hourly discount & news check")
                self.run_deals_check(send_alert=True, async_run=True)

    def run_search(self, send_report=True, smart_alert=False, async_run=False):
        """Запускает поиск билетов (синхронно или в фоновом потоке)."""
        if self.is_searching:
            return None
        if async_run:
            thread = threading.Thread(
                target=self._execute_search,
                kwargs={"send_report": send_report, "smart_alert": smart_alert},
                daemon=True,
            )
            thread.start()
            return None
        return self._execute_search(send_report=send_report, smart_alert=smart_alert)

    def _select_balanced_results(self, rows, top_n):
        """
        Отбирает лучшие рейсы так, чтобы каждое выбранное направление (например, SGN и DAD)
        было представлено в таблице, а не вытеснялось целиком более дешёвым городом.
        """
        if len(self.destinations) <= 1:
            return rows[:top_n]

        per_dest = max(3, top_n)
        by_dest = {d: [] for d in self.destinations}
        for r in rows:
            d = r.get("destination", self.destination)
            if d not in by_dest:
                by_dest[d] = []
            if len(by_dest[d]) < per_dest:
                by_dest[d].append(r)

        combined = []
        for d in self.destinations:
            combined.extend(by_dest.get(d, []))
        combined.sort(key=lambda x: (x["price"], x.get("hours_to", 0) + x.get("hours_back", 0)))
        return combined

    def _update_price_history_and_detect_drops(self, rows, prev_total):
        """
        Обновляет историю минимальных цен по маршрутам и возвращает список причин
        для умного алерта (новый минимум, заметное падение цены или появление билетов).
        """
        now_iso = datetime.now().isoformat(timespec="seconds")
        route_best = {}
        for r in rows:
            orig = r.get("origin", "")
            dest = r.get("destination", self.destination)
            mode = "ow" if r.get("one_way") else "rt"
            key = f"{orig}->{dest}:{mode}"
            price = int(r.get("price", 0))
            if price <= 0:
                continue
            if key not in route_best or price < route_best[key]:
                route_best[key] = price

        highlights = []
        for key, cur_price in route_best.items():
            route_label = key.rsplit(":", 1)[0].replace("->", " → ")
            prev = self.best_price_history.get(key) or {}
            prev_min = prev.get("min_price")
            prev_last = prev.get("last_price")
            cur_fmt = f"{cur_price:,}".replace(",", " ")

            if prev_min is not None and cur_price < prev_min:
                diff = prev_min - cur_price
                diff_fmt = f"{diff:,}".replace(",", " ")
                pct = round(diff * 100 / prev_min)
                highlights.append(
                    f"🔥 Новый минимум {route_label}: {cur_fmt} ₽ (−{diff_fmt} ₽ / −{pct}%)"
                )
            elif prev_last is not None and cur_price <= prev_last - max(1500, int(prev_last * 0.03)):
                diff = prev_last - cur_price
                diff_fmt = f"{diff:,}".replace(",", " ")
                highlights.append(
                    f"📉 Подешевел {route_label}: {cur_fmt} ₽ (−{diff_fmt} ₽)"
                )

            new_min = min(prev_min, cur_price) if prev_min is not None else cur_price
            self.best_price_history[key] = {
                "min_price": new_min,
                "last_price": cur_price,
                "updated_at": now_iso,
            }

        if not highlights and prev_total == 0 and rows:
            best = rows[0]
            p_fmt = f"{int(best['price']):,}".replace(",", " ")
            highlights.append(
                f"✨ Появились подходящие билеты ({best['origin']} → {best.get('destination', self.destination)} от {p_fmt} ₽)"
            )

        return highlights

    def _execute_search(self, send_report=True, smart_alert=False):
        with self._lock:
            if self.is_searching:
                return None
            self.is_searching = True

        if self.on_update:
            try:
                self.on_update()
            except Exception:
                pass

        try:
            token = self.get_token()
            now_str = datetime.now().strftime("%d.%m.%Y %H:%M")
            if not token:
                self.last_check = now_str
                self.last_error = "Не задан токен Travelpayouts (tp_token в config.py)"
                self._save_state()
                self.app.log(f"[FLIGHTS] Search skipped: {self.last_error}")
                if send_report:
                    self.telegram.send_notification(
                        "⚠️ <b>Поиск авиабилетов</b>\n\n"
                        "Не задан токен Travelpayouts API.\n"
                        "Укажите <code>tp_token</code> в <code>FLIGHT_CONFIG</code> (<code>config.py</code>) "
                        "или переменную окружения <code>TP_TOKEN</code>."
                    )
                return []

            prev_total = self.last_total
            prev_history_snapshot = {k: dict(v) for k, v in self.best_price_history.items()}

            top_n = int(FLIGHT_CONFIG.get("top_n", 5))
            rows = flight_finder.collect(
                token=token,
                origins=list(self.origins),
                destinations=list(self.destinations),
                depart_from=self.depart_from,
                depart_to=self.depart_to,
                stay_min_days=self.stay_min_days,
                stay_max_days=self.stay_max_days,
                max_price=self.max_price,
                max_transfers=self.max_transfers,
                max_duration_hours=float(self.max_duration_hours),
                currency=FLIGHT_CONFIG.get("currency", "rub"),
                one_way=self.one_way,
                delay=0.15,
                raise_on_all_failed=True,
            )

            currency = FLIGHT_CONFIG.get("currency", "rub")
            counts_by_dest = {d: 0 for d in self.destinations}
            for r in rows:
                d = r.get("destination", self.destination)
                counts_by_dest[d] = counts_by_dest.get(d, 0) + 1
                if not r.get("trip_link"):
                    r["trip_link"] = flight_finder.build_trip_link(
                        r.get("origin", ""),
                        d,
                        r.get("depart", ""),
                        r.get("return", ""),
                        currency=currency,
                    )

            csv_path = os.path.join(
                os.path.dirname(os.path.dirname(__file__)),
                "flight_finder",
                "flights_found.csv",
            )
            try:
                flight_finder.save_csv(rows, csv_file=csv_path)
            except Exception as e:
                self.app.log(f"[FLIGHTS] CSV save warning: {e}")

            drop_highlights = self._update_price_history_and_detect_drops(rows, prev_total)
            balanced = self._select_balanced_results(rows, top_n)
            verdict = ""
            if balanced:
                try:
                    verdict = self.llm.evaluate_flights(
                        balanced,
                        prev_history_snapshot,
                        self._route_context(),
                        top_deals=[d for d in self.deals_items if d.get("matches_route")][:3],
                    )
                except Exception as e:
                    self.app.log(f"[FLIGHTS] Verdict warning: {e}")

            self.last_check = now_str
            self.last_total = len(rows)
            self.last_counts_by_dest = counts_by_dest
            self.last_results = balanced
            self.last_ai_verdict = verdict
            self.last_error = None
            self._save_state()

            self.app.log(
                f"[FLIGHTS] Search complete: found {len(rows)} flights ({counts_by_dest})"
                + (f", alerts={len(drop_highlights)}" if drop_highlights else "")
            )

            if send_report:
                summary = self.status_summary()
                report_text = self.format_report_message(summary)
                report_rich_html = rich_views.render_flights_report_html(summary)
                self._send_rich_notification(report_text, report_rich_html)
            elif smart_alert and drop_highlights:
                summary = self.status_summary()
                alert_text = (
                    "📉 <b>Умный алерт по авиабилетам</b>\n\n"
                    + "\n".join(escape(h) for h in drop_highlights)
                    + "\n\n"
                    + self.format_report_message(summary)
                )
                alert_rich_html = rich_views.render_flight_price_drop_html(summary, drop_highlights)
                self._send_rich_notification(alert_text, alert_rich_html)

            return rows
        except Exception as e:
            self.last_check = datetime.now().strftime("%d.%m.%Y %H:%M")
            self.last_error = str(e)
            self._save_state()
            self.app.log(f"[FLIGHTS] Search failed: {e}")
            if send_report:
                self.telegram.send_notification(
                    f"⚠️ <b>Ошибка поиска авиабилетов:</b>\n<code>{escape(str(e))}</code>",
                    parse_mode="html",
                )
            return []
        finally:
            self.is_searching = False
            if self.on_update:
                try:
                    self.on_update()
                except Exception:
                    pass

    # ───────────── Мониторинг скидок и новостей о распродажах ─────────────

    def run_deals_check(self, send_alert=False, force_report=False, async_run=False):
        """Запускает сбор и (ИИ-)анализ скидок/новостей о распродажах."""
        if self.is_checking_deals:
            return None
        if async_run:
            thread = threading.Thread(
                target=self._execute_deals_check,
                kwargs={"send_alert": send_alert, "force_report": force_report},
                daemon=True,
            )
            thread.start()
            return None
        return self._execute_deals_check(send_alert=send_alert, force_report=force_report)

    def _execute_deals_check(self, send_alert=False, force_report=False):
        with self._deals_lock:
            if self.is_checking_deals:
                return None
            self.is_checking_deals = True

        if self.on_update:
            try:
                self.on_update()
            except Exception:
                pass

        try:
            token = self.get_token()
            currency = FLIGHT_CONFIG.get("currency", "rub")
            raw_deals = self.deals_fetcher.fetch_all(
                token=token,
                origins=list(self.origins),
                destinations=list(self.destinations),
                currency=currency,
                only_my_routes=self.deals_only_my_routes,
                custom_airports=self.custom_airports,
                depart_from=self.depart_from,
                depart_to=self.depart_to,
                stay_max_days=self.stay_max_days,
                one_way=self.one_way,
            )
            analyzed = self.llm.analyze_deals(
                raw_deals,
                self._route_context(),
                only_my_routes=self.deals_only_my_routes,
            )
            ranked = analyzed.get("items") or []
            digest = analyzed.get("digest") or ""
            provider_label = analyzed.get("provider") or self.llm.provider_label()

            seen_set = set(self.deals_seen_ids)
            is_cold_start = len(seen_set) == 0
            fresh_deals = [d for d in ranked if d.get("id") not in seen_set]

            for d in ranked:
                did = d.get("id")
                if did and did not in seen_set:
                    seen_set.add(did)
                    self.deals_seen_ids.append(did)
            self.deals_seen_ids = self.deals_seen_ids[-self._MAX_SEEN_DEALS:]

            now = datetime.now()
            self.deals_last_check = now.strftime("%d.%m.%Y %H:%M")
            self.deals_last_check_ts = now.isoformat(timespec="seconds")
            self.deals_last_digest = digest
            self.deals_items = ranked[:12]
            self.deals_error = None
            self._save_state()

            self.app.log(
                f"[DEALS] Check complete: total={len(ranked)}, fresh={len(fresh_deals)}, "
                f"matched={sum(1 for d in ranked if d.get('matches_route'))}, llm={analyzed.get('used_llm')}"
            )

            to_send = []
            if force_report:
                pool = [
                    d for d in self.deals_items
                    if (not self.deals_only_my_routes or d.get("matches_route"))
                ]
                to_send = pool[:8]
            elif send_alert and fresh_deals:
                candidates = [
                    d for d in fresh_deals
                    if (
                        (d.get("matches_route") and int(d.get("score", 0)) >= 6)
                        or (not self.deals_only_my_routes and int(d.get("score", 0)) >= 8)
                    )
                ]
                # При самом первом фоновом запуске шлём не больше 3 топовых (и предпочтительно по маршруту)
                if is_cold_start:
                    matched_only = [d for d in candidates if d.get("matches_route")]
                    to_send = (matched_only or candidates)[:3]
                else:
                    to_send = candidates[:5]

            if to_send or force_report:
                route_label = f"{', '.join(self.origins)} → {', '.join(self.destinations)}"
                plain_lines = [f"🔥 <b>Скидки и акции на авиабилеты</b> ({escape(route_label)})"]
                if digest:
                    plain_lines.append(escape(digest))
                for d in to_send:
                    p_str = f" — {int(d['price']):,} ₽".replace(",", " ") if d.get("price") else ""
                    promo = f" [промокод: {d['promo_code']}]" if d.get("promo_code") else ""
                    plain_lines.append(
                        f"• <b>{escape(str(d.get('source', '')))}</b>: "
                        f"{escape(str(d.get('summary') or d.get('title', '')))}{p_str}{escape(promo)}"
                    )
                alert_rich = rich_views.render_deals_alert_html(
                    to_send,
                    digest=digest,
                    provider_label=provider_label,
                    route_label=route_label,
                )
                self._send_rich_notification("\n".join(plain_lines), alert_rich)

            return self.deals_items
        except Exception as e:
            self.deals_last_check = datetime.now().strftime("%d.%m.%Y %H:%M")
            self.deals_error = str(e)
            self._save_state()
            self.app.log(f"[DEALS] Check failed: {e}")
            return []
        finally:
            self.is_checking_deals = False
            if self.on_update:
                try:
                    self.on_update()
                except Exception:
                    pass

    def format_report_message(self, summary=None):
        """Форматирует табличный отчёт (fallback для обычного HTML с моноширинной таблицей и ссылками)."""
        s = summary or self.status_summary()
        origins_str = ", ".join(s["origins"])
        dests_str = ", ".join(s["destinations"])
        is_one_way = bool(s.get("one_way", False))
        trip_info = "только туда" if is_one_way else f"{s['stay_min_days']}–{s['stay_max_days']} дн."
        header = (
            f"✈️ <b>Авиабилеты: {escape(origins_str)} → {escape(dests_str)}</b>\n"
            f"📅 Вылет: {escape(s['depart_from'])} — {escape(s['depart_to'])} "
            f"({trip_info}) | "
            f"💰 до {s['max_price']:,} ₽".replace(",", " ")
        )

        if not self.last_results:
            return (
                f"{header}\n\n"
                "😔 Под заданные условия билетов не найдено.\n"
                "Попробуйте увеличить бюджет, число пересадок или время в пути в меню «✈️ Билеты»."
            )

        table_lines = [
            f"{'#':<2} {'Цена':>7} | {'Рейс':<7} | {'Туда':<10} | {'Обр.':<10} | {'Дн':>2} | {'Пер':<3}",
            "-" * 54,
        ]
        link_lines = []

        for idx, r in enumerate(self.last_results, start=1):
            price_fmt = f"{int(r['price']):,}".replace(",", " ")
            r_dest = r.get("destination", self.destination)
            route = f"{r['origin']}→{r_dest}"
            dep_short = str(r.get("depart", ""))[:10]
            r_ow = bool(r.get("one_way")) or not r.get("return")
            ret_short = "—" if r_ow else str(r.get("return", ""))[:10]
            stay_cell = "—" if r_ow else f"{r['stay_days']}"
            transfers = f"{r['transfers_to']}" if r_ow else f"{r['transfers_to']}/{r['transfers_back']}"
            table_lines.append(
                f"{idx:<2} {price_fmt:>7} | {route:<7} | {dep_short:<10} | {ret_short:<10} | "
                f"{stay_cell:>2} | {transfers:<3}"
            )

            links = []
            if r.get("link"):
                links.append(f'<a href="{escape(r["link"])}">Aviasales</a>')
            if r.get("trip_link"):
                links.append(f'<a href="{escape(r["trip_link"])}">Trip.com</a>')
            if links:
                link_lines.append(
                    f"{idx}. <b>{price_fmt} ₽</b> ({escape(route)}, {escape(str(r.get('airline', '—')))}): "
                    + " · ".join(links)
                )

        pre_block = "<pre>" + escape("\n".join(table_lines)) + "</pre>"
        parts = [
            header,
            f"Найдено вариантов: <b>{self.last_total}</b> (показаны топ-{len(self.last_results)}):",
            pre_block,
        ]
        if link_lines:
            parts.append("🔗 <b>Ссылки для покупки:</b>\n" + "\n".join(link_lines))
        return "\n\n".join(parts)
