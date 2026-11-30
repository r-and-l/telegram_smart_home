#!/usr/bin/env python3
"""
Поиск дешёвых авиабилетов через Aviasales (Travelpayouts) Data API
с генерацией прямых ссылок на Aviasales и Trip.com.

Установка:   pip install -r requirements.txt
Токен:       бесплатно на https://www.travelpayouts.com (раздел «Инструменты» -> API)
Запуск:      export TP_TOKEN="ваш_токен"
             python flight_finder.py
             python flight_finder.py --origins GOJ MOW --destinations SGN DAD --depart-from 2027-01-25 --depart-to 2027-02-05
             python flight_finder.py --interactive
Раз в N часов (cron):   0 */6 * * * TP_TOKEN=xxx python /путь/flight_finder.py

Опционально Telegram-уведомления: TG_BOT_TOKEN и TG_CHAT_ID.
"""

import argparse
import csv
import json
import os
import re
import socket
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta

try:
    import requests
except ImportError:
    requests = None

# ===================== НАСТРОЙКИ ПО УМОЛЧАНИЮ =====================
ORIGINS = ["GOJ", "MOW"]          # GOJ = Нижний Новгород, MOW = все аэропорты Москвы
DESTINATION = "SGN"               # Хошимин (для обратной совместимости)
DESTINATIONS = ["SGN", "DAD"]     # Хошимин, Дананг (поиск сразу в несколько направлений)

DEPART_FROM = date(2027, 1, 25)   # окно вылета туда
DEPART_TO = date(2027, 2, 5)
STAY_MIN_DAYS = 27                # длительность поездки (мин/макс), дней
STAY_MAX_DAYS = 33

MAX_PRICE = 60000                 # бюджет на человека, руб (туда-обратно)
MAX_TRANSFERS = 1                 # максимум пересадок
MAX_DURATION_HOURS = 24           # максимум времени в пути в одну сторону (с пересадкой)
TOP_N = 15                        # сколько лучших вариантов показать

CURRENCY = "rub"
CSV_FILE = "flights_found.csv"

ORIGIN_GROUPS = {
    "🇷🇺 Центр и СЗ": {
        "GOJ": "Нижний Новгород",
        "MOW": "Москва",
        "LED": "Санкт-Петербург",
        "KGD": "Калининград",
    },
    "🇷🇺 Поволжье и Юг": {
        "KZN": "Казань",
        "KUF": "Самара",
        "UFA": "Уфа",
        "AER": "Сочи",
        "MRV": "Мин. Воды",
        "VOG": "Волгоград",
    },
    "🇷🇺 Урал и Сибирь": {
        "SVX": "Екатеринбург",
        "OVB": "Новосибирск",
        "PEE": "Пермь",
        "CEK": "Челябинск",
        "TJM": "Тюмень",
        "KJA": "Красноярск",
        "IKT": "Иркутск",
    },
    "🌍 СНГ": {
        "MSQ": "Минск",
        "ALA": "Алматы",
        "NQZ": "Астана",
        "EVN": "Ереван",
        "TBS": "Тбилиси",
        "TAS": "Ташкент",
    },
}

DESTINATION_GROUPS = {
    "🇻🇳 Вьетнам": {
        "SGN": "Хошимин",
        "DAD": "Дананг",
        "CXR": "Нячанг",
        "PQC": "Фукуок",
        "HAN": "Ханой",
        "DLI": "Далат",
        "HPH": "Хайфон",
        "UIH": "Куинён",
    },
    "🇹🇭 Таиланд": {
        "BKK": "Бангкок",
        "HKT": "Пхукет",
        "USM": "Самуй",
        "UTP": "Паттайя",
        "KBV": "Краби",
        "CNX": "Чиангмай",
        "DMK": "Дон-Муанг",
    },
    "🇨🇳 Китай и Гонконг": {
        "SYX": "Санья (Хайнань)",
        "HAK": "Хайкоу (Хайнань)",
        "BJS": "Пекин",
        "SHA": "Шанхай",
        "CAN": "Гуанчжоу",
        "CTU": "Чэнду",
        "HKG": "Гонконг",
    },
    "🇮🇩 Индонезия, Малайзия, Сингапур": {
        "DPS": "Бали",
        "CGK": "Джакарта",
        "KUL": "Куала-Лумпур",
        "LGK": "Лангкави",
        "SIN": "Сингапур",
        "MNL": "Манила",
        "CEB": "Себу",
    },
    "🇹🇷 Турция, ОАЭ, Египет": {
        "IST": "Стамбул",
        "AYT": "Анталья",
        "DLM": "Даламан",
        "BJV": "Бодрум",
        "DXB": "Дубай",
        "AUH": "Абу-Даби",
        "SHJ": "Шарджа",
        "SSH": "Шарм-эль-Шейх",
        "HRG": "Хургада",
    },
    "🇱🇰 Шри-Ланка, Мальдивы, Индия": {
        "CMB": "Коломбо",
        "HRI": "Маттала",
        "MLE": "Мальдивы",
        "GOI": "Гоа",
        "SEZ": "Сейшелы",
        "MRU": "Маврикий",
    },
    "🇯🇵 Япония, Корея, Кавказ": {
        "TYO": "Токио",
        "OSA": "Осака",
        "SEL": "Сеул",
        "PUS": "Пусан",
        "TBS": "Тбилиси",
        "BUS": "Батуми",
        "EVN": "Ереван",
        "GYD": "Баку",
    },
}

ORIGIN_AIRPORTS = {code: name for grp in ORIGIN_GROUPS.values() for code, name in grp.items()}
DESTINATION_AIRPORTS = {code: name for grp in DESTINATION_GROUPS.values() for code, name in grp.items()}
# ==================================================================

API_URL = "https://api.travelpayouts.com/aviasales/v3/prices_for_dates"
AUTOCOMPLETE_URL = "https://autocomplete.travelpayouts.com/places2"
TOKEN = os.getenv("TP_TOKEN")

# Коды городов, где в ценовом кэше Aviasales используется код основного аэропорта
_CITY_TO_AIRPORT_CODE = {
    "NHA": "CXR",  # Нячанг -> аэропорт Камрань (CXR)
}

_DNS_SINKHOLE_IPS = {"0.0.0.0", "::", "127.0.0.1", "::1"}


def check_api_dns(host: str = "api.travelpayouts.com") -> str | None:
    """
    Проверяет, не заблокирован ли домен DNS-фильтром (ответ 0.0.0.0 / :: / loopback).
    Возвращает понятное сообщение об ошибке или None, если адрес выглядит валидным.
    """
    try:
        infos = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except Exception:
        return None
    ips = {info[4][0] for info in infos if info and len(info) > 4 and info[4]}
    if ips and ips.issubset(_DNS_SINKHOLE_IPS):
        return (
            f"DNS заблокировал {host} (возвращается {', '.join(sorted(ips))}). "
            "Добавьте api.travelpayouts.com и autocomplete.travelpayouts.com "
            "в белый список AdGuard / DNS-фильтра на роутере."
        )
    return None


def _search_places_local(query: str, limit: int = 12) -> list[dict]:
    """Локальный фолбек-поиск аэропортов по встроенному справочнику ORIGIN/DESTINATION_GROUPS."""
    q = str(query or "").strip().lower()
    if not q:
        return []
    seen_codes = set()
    results = []
    for groups in (DESTINATION_GROUPS, ORIGIN_GROUPS):
        for group_title, airports in groups.items():
            group_clean = group_title.split(" ", 1)[-1] if " " in group_title else group_title
            group_match = q in group_title.lower()
            for code, city_name in airports.items():
                if code in seen_codes:
                    continue
                if group_match or q in code.lower() or q in city_name.lower():
                    seen_codes.add(code)
                    results.append({
                        "code": code,
                        "name": city_name,
                        "country": group_clean,
                        "label": f"{city_name}, {group_clean}",
                    })
                    if len(results) >= limit:
                        return results
    return results


def search_places(query: str, locale: str = "ru", limit: int = 12) -> list[dict]:
    """
    Ищет города и аэропорты в базе Aviasales по названию страны, города или IATA-коду.
    Например, по запросу «Вьетнам» вернёт Хошимин (SGN), Дананг (DAD), Нячанг (CXR),
    Фукуок (PQC), Ханой (HAN), Далат (DLI) и т.д.
    При недоступности API использует локальный справочник аэропортов.
    """
    q = str(query or "").strip()
    if not q:
        return []
    params = [
        ("term", q),
        ("locale", locale),
        ("types[]", "city"),
        ("types[]", "airport"),
    ]
    try:
        if requests is not None:
            r = requests.get(AUTOCOMPLETE_URL, params=params, timeout=10)
            r.raise_for_status()
            items = r.json()
        else:
            qs = urllib.parse.urlencode(params)
            req = urllib.request.Request(f"{AUTOCOMPLETE_URL}?{qs}")
            with urllib.request.urlopen(req, timeout=10) as resp:
                items = json.loads(resp.read().decode("utf-8"))
    except Exception as e:
        print(f"[!] Ошибка поиска аэропортов '{q}': {e}", file=sys.stderr)
        return _search_places_local(q, limit=limit)

    if not isinstance(items, list):
        return []

    seen_codes = set()
    results = []
    for item in items:
        if not isinstance(item, dict):
            continue
        raw_code = str(item.get("code") or "").upper().strip()
        if not raw_code:
            continue
        code = _CITY_TO_AIRPORT_CODE.get(raw_code, raw_code)
        if code in seen_codes:
            continue
        seen_codes.add(code)

        name = str(item.get("name") or code).strip()
        city_name = str(item.get("city_name") or "").strip()
        country = str(item.get("country_name") or "").strip()
        place_type = item.get("type")

        if place_type == "airport" and city_name and city_name.lower() != name.lower():
            display_name = f"{city_name} · {name}"
        else:
            display_name = name

        label = f"{display_name}, {country}" if country else display_name
        results.append({
            "code": code,
            "name": display_name,
            "country": country,
            "label": label,
        })
        if len(results) >= limit:
            break

    return results


def city_label(iata: str) -> str:
    code = str(iata).upper().strip()
    name = ORIGIN_AIRPORTS.get(code) or DESTINATION_AIRPORTS.get(code)
    return f"{name} ({code})" if name else code


def build_aviasales_search_link(
    origin: str,
    destination: str,
    depart_dt_str: str,
    return_dt_str: str = "",
) -> str:
    """Формирует прямую ссылку на поиск на Aviasales по точным датам (туда-обратно или в одну сторону)."""
    orig = str(origin).upper().strip()
    dest = str(destination).upper().strip()
    dep_d = _as_date(str(depart_dt_str)[:10])
    rdate = str(return_dt_str or "")[:10]
    if not rdate:
        return f"https://www.aviasales.ru/search/{orig}{dep_d:%d%m}{dest}1"
    ret_d = _as_date(rdate)
    return f"https://www.aviasales.ru/search/{orig}{dep_d:%d%m}{dest}{ret_d:%d%m}1"


def build_trip_link(
    origin: str,
    destination: str,
    depart_dt_str: str,
    return_dt_str: str = "",
    currency: str = CURRENCY,
) -> str:
    """Формирует прямую ссылку на поиск этого же перелёта на ru.trip.com (туда-обратно или в одну сторону)."""
    dcity = str(origin).lower().strip()
    acity = str(destination).lower().strip()
    ddate = str(depart_dt_str)[:10]
    rdate = str(return_dt_str or "")[:10]
    curr = str(currency).upper().strip() or "RUB"
    if not rdate:
        return (
            f"https://ru.trip.com/flights/showfarefirst?"
            f"dcity={dcity}&acity={acity}&ddate={ddate}"
            f"&triptype=ow&class=y&quantity=1&curr={curr}&locale=ru-RU"
        )
    return (
        f"https://ru.trip.com/flights/showfarefirst?"
        f"dcity={dcity}&acity={acity}&ddate={ddate}&rdate={rdate}"
        f"&triptype=rt&class=y&quantity=1&curr={curr}&locale=ru-RU"
    )


def _http_get_json(url: str, params: dict, timeout: int = 20) -> dict:
    """Выполняет GET-запрос через requests (или urllib.request, если requests не установлен)."""
    if requests is not None:
        r = requests.get(url, params=params, timeout=timeout)
        r.raise_for_status()
        return r.json()
    query = urllib.parse.urlencode(params)
    req = urllib.request.Request(f"{url}?{query}")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def fetch(
    origin: str,
    depart_month: str,
    return_month: str = "",
    token: str | None = None,
    destination: str = DESTINATION,
    currency: str = CURRENCY,
    one_way: bool = False,
    raise_on_error: bool = False,
    direct: bool = False,
    limit: int = 1000,
    page: int = 1,
) -> list[dict]:
    """Запрос цен на месяц или точную дату вылета (и возврата для перелётов туда-обратно)."""
    active_token = token if token is not None else TOKEN
    params = {
        "origin": origin,
        "destination": destination,
        "departure_at": depart_month,   # формат YYYY-MM или YYYY-MM-DD
        "unique": "false",
        "sorting": "price",
        "currency": currency,
        "limit": int(limit),
        "one_way": "true" if one_way else "false",
        "token": active_token,
    }
    if not one_way and return_month:
        params["return_at"] = return_month
    if direct:
        params["direct"] = "true"
    if int(page) > 1:
        params["page"] = int(page)
    last_error = None
    for attempt in range(3):
        try:
            data = _http_get_json(API_URL, params=params, timeout=20)
            if not data.get("success", True):
                err_msg = f"API Travelpayouts вернул ошибку: {data.get('error') or data}"
                print(f"[!] {err_msg}", file=sys.stderr)
                if raise_on_error:
                    raise RuntimeError(err_msg)
                return []
            return data.get("data", [])
        except RuntimeError:
            raise
        except Exception as e:
            # HTTP 400 (например, интервал >30 дн для точной пары дат) — не тратим время на ретраи
            status = getattr(e, "code", None) or getattr(getattr(e, "response", None), "status_code", None)
            if status == 400:
                return []
            last_error = e
            print(f"[!] {origin}->{destination} {depart_month}->{return_month}, попытка {attempt + 1}: {e}",
                  file=sys.stderr)
            dns_err = check_api_dns()
            if dns_err:
                if raise_on_error:
                    raise RuntimeError(dns_err) from e
                return []
            if attempt < 2:
                time.sleep(2 * (attempt + 1))
    if raise_on_error and last_error is not None:
        raise RuntimeError(f"Не удалось связаться с api.travelpayouts.com: {last_error}") from last_error
    return []


def months_between(d1: date, d2: date) -> list[str]:
    """Список месяцев вида YYYY-MM между двумя датами включительно."""
    result, cur = [], date(d1.year, d1.month, 1)
    while cur <= d2:
        result.append(cur.strftime("%Y-%m"))
        cur = date(cur.year + (cur.month // 12), cur.month % 12 + 1, 1)
    return result


def parse_dt(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00")).replace(tzinfo=None)


def _as_date(val) -> date:
    if isinstance(val, datetime):
        return val.date()
    if isinstance(val, date):
        return val
    return date.fromisoformat(str(val))


_LINK_T_PARAM_RE = re.compile(r"[?&]t=([^&]+)")
_LINK_LEG_DUR_RE = re.compile(r"\d{10}\d{10}(\d{6})(?=[A-Z]{6,})")


def extract_leg_durations_hours(ticket: dict, one_way: bool = False) -> tuple[float, float]:
    """
    Возвращает реальное время в пути в часах (туда, обратно) С УЧЁТОМ пересадок.

    В Travelpayouts v3/prices_for_dates поля duration_to и duration_back содержат
    только чистое полётное время в воздухе (без ожидания на пересадках),
    тогда как поле duration равно суммарному времени в пути с пересадками,
    а в параметре t=... поля link закодированы точные длительности каждого плеча
    в минутах с пересадками.
    """
    link = str(ticket.get("link") or "")
    t_match = _LINK_T_PARAM_RE.search(link)
    leg_mins: list[int] = []
    if t_match:
        t_head = t_match.group(1).split("_", 1)[0]
        leg_mins = [int(m) for m in _LINK_LEG_DUR_RE.findall(t_head)]

    total_dur = int(ticket.get("duration") or 0)
    air_to = int(ticket.get("duration_to") or 0)
    air_back = 0 if one_way else int(ticket.get("duration_back") or 0)

    if one_way:
        if leg_mins:
            return leg_mins[0] / 60.0, 0.0
        best_min = max(total_dur, air_to)
        return best_min / 60.0, 0.0

    if len(leg_mins) >= 2:
        leg_to, leg_back = leg_mins[0], leg_mins[1]
        if (total_dur and leg_to + leg_back == total_dur) or (
            leg_to >= air_to and leg_back >= air_back
        ):
            return leg_to / 60.0, leg_back / 60.0

    if total_dur > air_to + air_back and (air_to > 0 or air_back > 0):
        extra = total_dur - (air_to + air_back)
        tr_to = int(ticket.get("transfers") or 0)
        tr_back = int(ticket.get("return_transfers") or 0)
        if tr_to > 0 and tr_back == 0:
            return (air_to + extra) / 60.0, air_back / 60.0
        if tr_back > 0 and tr_to == 0:
            return air_to / 60.0, (air_back + extra) / 60.0
        return (air_to + extra / 2.0) / 60.0, (air_back + extra / 2.0) / 60.0

    return (air_to or total_dur) / 60.0, air_back / 60.0


def collect(
    token: str | None = None,
    origins: list[str] | None = None,
    destination: str | list[str] | None = None,
    destinations: list[str] | None = None,
    depart_from: date | str = DEPART_FROM,
    depart_to: date | str = DEPART_TO,
    stay_min_days: int = STAY_MIN_DAYS,
    stay_max_days: int = STAY_MAX_DAYS,
    max_price: int = MAX_PRICE,
    max_transfers: int = MAX_TRANSFERS,
    max_duration_hours: float = MAX_DURATION_HOURS,
    currency: str = CURRENCY,
    one_way: bool = False,
    delay: float = 0.3,
    raise_on_all_failed: bool = False,
    include_split_ow: bool = True,
) -> list[dict]:
    active_origins = [o.upper().strip() for o in (origins if origins is not None else ORIGINS) if o]

    if destinations is not None:
        raw_dests = destinations
    elif isinstance(destination, (list, tuple)):
        raw_dests = list(destination)
    elif destination:
        raw_dests = [destination]
    else:
        raw_dests = list(DESTINATIONS)
    active_destinations = [str(d).upper().strip() for d in raw_dests if d and str(d).strip()]

    dep_from = _as_date(depart_from)
    dep_to = _as_date(depart_to)
    if dep_to < dep_from:
        dep_to = dep_from

    depart_months = months_between(dep_from, dep_to)
    if one_way:
        return_months = [""]
    else:
        return_months = months_between(
            dep_from + timedelta(days=stay_min_days),
            dep_to + timedelta(days=stay_max_days),
        )

    direct_only = (int(max_transfers) == 0)
    drill_delay = min(float(delay), 0.05) if delay > 0 else 0.0

    seen, results = set(), []
    best_rt_price_by_pair: dict[tuple[str, str, date, date], int] = {}
    total_calls = 0
    failed_calls = 0
    last_error = None
    dns_blocked = False

    def _process_tickets(raw_items, origin, dest_code, eclipsed_pairs):
        for t in raw_items or ():
            try:
                dep = parse_dt(t["departure_at"])
                ret = None if one_way else parse_dt(t["return_at"])
            except (KeyError, ValueError, TypeError):
                continue

            if not (dep_from <= dep.date() <= dep_to):
                continue
            if one_way:
                stay = 0
            else:
                stay = (ret.date() - dep.date()).days
                if not (stay_min_days <= stay <= stay_max_days):
                    continue

            price_val = t.get("price", 10**9)
            transfers_to = int(t.get("transfers", 0) or 0)
            transfers_back = 0 if one_way else int(t.get("return_transfers", 0) or 0)
            dur_to, dur_back = extract_leg_durations_hours(t, one_way=one_way)

            # В месячном запросе Travelpayouts возвращает только 1 самый дешёвый билет на пару дат:
            # если это билет с 2+ пересадками или долгой стыковкой, он часто скрывает вариант с ≤1 пересадкой.
            if (
                not one_way
                and stay <= 30
                and price_val <= int(max_price * 1.15)
                and (max(transfers_to, transfers_back) > max_transfers or max(dur_to, dur_back) > max_duration_hours)
            ):
                pair = (dep.date(), ret.date())
                prev_p = eclipsed_pairs.get(pair)
                if prev_p is None or price_val < prev_p:
                    eclipsed_pairs[pair] = price_val

            if price_val > max_price:
                continue
            if max(transfers_to, transfers_back) > max_transfers:
                continue
            if max(dur_to, dur_back) > max_duration_hours:
                continue

            ret_raw = "" if one_way else t.get("return_at", "")
            key = (origin, dest_code, t["departure_at"], ret_raw, price_val, t.get("airline"))
            if key in seen:
                continue
            seen.add(key)

            dep_str = dep.strftime("%Y-%m-%d %H:%M")
            ret_str = "" if one_way else ret.strftime("%Y-%m-%d %H:%M")
            if not one_way:
                p_key = (origin, dest_code, dep.date(), ret.date())
                prev_best = best_rt_price_by_pair.get(p_key)
                if prev_best is None or price_val < prev_best:
                    best_rt_price_by_pair[p_key] = price_val

            results.append({
                "origin": origin,
                "destination": dest_code,
                "one_way": bool(one_way),
                "split_ticket": False,
                "price": price_val,
                "airline": t.get("airline", ""),
                "depart": dep_str,
                "return": ret_str,
                "stay_days": stay,
                "transfers_to": transfers_to,
                "transfers_back": transfers_back,
                "hours_to": round(dur_to, 1),
                "hours_back": round(dur_back, 1),
                "link": "https://www.aviasales.ru" + t["link"] if t.get("link") else "",
                "trip_link": build_trip_link(origin, dest_code, dep_str, ret_str, currency),
            })

    for origin in active_origins:
        if dns_blocked:
            break
        for dest_code in active_destinations:
            if dns_blocked:
                break
            eclipsed_pairs: dict[tuple[date, date], int] = {}

            # Слой 1: Месячные запросы (+2-я страница, если 1-я упёрлась в лимит 100)
            for dm in depart_months:
                if dns_blocked:
                    break
                for rm in return_months:
                    total_calls += 1
                    try:
                        raw_items = fetch(
                            origin,
                            dm,
                            rm,
                            token=token,
                            destination=dest_code,
                            currency=currency,
                            one_way=one_way,
                            raise_on_error=raise_on_all_failed,
                            direct=direct_only,
                        )
                    except Exception as e:
                        failed_calls += 1
                        last_error = e
                        raw_items = []
                        if "DNS заблокировал" in str(e):
                            dns_blocked = True
                            break
                    _process_tickets(raw_items, origin, dest_code, eclipsed_pairs)

                    if not dns_blocked and len(raw_items) >= 95:
                        try:
                            page2 = fetch(
                                origin,
                                dm,
                                rm,
                                token=token,
                                destination=dest_code,
                                currency=currency,
                                one_way=one_way,
                                raise_on_error=False,
                                direct=direct_only,
                                limit=100,
                                page=2,
                            )
                            _process_tickets(page2, origin, dest_code, eclipsed_pairs)
                        except Exception:
                            pass

                    if delay > 0:
                        time.sleep(delay)  # не долбим API

            if dns_blocked or one_way:
                continue

            # Слой 2a: При узком окне вылета (<=7 дней) запрашиваем конкретные дни вылета
            # (месячный запрос часто отсекает нужные дни из-за лимита 100 на весь месяц)
            dep_span_days = (dep_to - dep_from).days + 1
            if dep_span_days <= 7:
                for offset in range(dep_span_days):
                    d_iso = (dep_from + timedelta(days=offset)).isoformat()
                    for rm in return_months:
                        try:
                            day_items = fetch(
                                origin,
                                d_iso,
                                rm,
                                token=token,
                                destination=dest_code,
                                currency=currency,
                                one_way=False,
                                raise_on_error=False,
                                direct=direct_only,
                                limit=100,
                            )
                        except Exception:
                            day_items = []
                        _process_tickets(day_items, origin, dest_code, eclipsed_pairs)
                        if drill_delay > 0:
                            time.sleep(drill_delay)

            # Слой 2b: Точный запрос пар (YYYY-MM-DD, YYYY-MM-DD) с длительностью <=30 дн
            # (раскрывает до 30 вариантов на пару дат, включая 1-пересадочные рейсы,
            # которые в месячном кэше были скрыты более дешёвым 2-пересадочным билетом)
            max_exact_stay = min(stay_max_days, 30)
            if stay_min_days <= max_exact_stay:
                ordered_pairs: list[tuple[date, date]] = []
                queued_pairs: set[tuple[date, date]] = set()
                # Сначала проверяем «затенённые» пары из слоёв 1 и 2a
                for pair, _ in sorted(eclipsed_pairs.items(), key=lambda kv: kv[1]):
                    if pair not in queued_pairs:
                        ordered_pairs.append(pair)
                        queued_pairs.add(pair)
                # Затем добиваем остальные пары из окна пользователя (в пределах бюджета 20 запросов на маршрут)
                if len(ordered_pairs) < 20 and dep_span_days <= 10:
                    for offset in range(dep_span_days):
                        d_obj = dep_from + timedelta(days=offset)
                        for s_days in range(stay_min_days, max_exact_stay + 1):
                            r_obj = d_obj + timedelta(days=s_days)
                            pair = (d_obj, r_obj)
                            if pair in queued_pairs or (origin, dest_code, d_obj, r_obj) in best_rt_price_by_pair:
                                continue
                            ordered_pairs.append(pair)
                            queued_pairs.add(pair)
                            if len(ordered_pairs) >= 20:
                                break
                        if len(ordered_pairs) >= 20:
                            break

                for d_obj, r_obj in ordered_pairs[:20]:
                    try:
                        pair_items = fetch(
                            origin,
                            d_obj.isoformat(),
                            r_obj.isoformat(),
                            token=token,
                            destination=dest_code,
                            currency=currency,
                            one_way=False,
                            raise_on_error=False,
                            direct=direct_only,
                            limit=30,
                        )
                    except Exception:
                        pair_items = []
                    _process_tickets(pair_items, origin, dest_code, eclipsed_pairs)
                    if drill_delay > 0:
                        time.sleep(drill_delay)

            # Слой 3: Сборные маршруты (2 отдельных билета в одну сторону туда + обратно,
            # как это делает живой поиск Aviasales/Trip.com, например 3U туда + CA обратно)
            if include_split_ow:
                ow_out: list[dict] = []
                ow_in: list[dict] = []
                for dm in depart_months:
                    try:
                        out_raw = fetch(
                            origin,
                            dm,
                            "",
                            token=token,
                            destination=dest_code,
                            currency=currency,
                            one_way=True,
                            raise_on_error=False,
                            direct=direct_only,
                            limit=100,
                        )
                    except Exception:
                        out_raw = []
                    for t in out_raw or ():
                        if t.get("return_at"):
                            continue  # пропускаем RT-объекты, чтобы не путать с OW
                        try:
                            dep = parse_dt(t["departure_at"])
                        except (KeyError, ValueError, TypeError):
                            continue
                        if not (dep_from <= dep.date() <= dep_to):
                            continue
                        tr = int(t.get("transfers", 0) or 0)
                        if tr > max_transfers:
                            continue
                        dur_h, _ = extract_leg_durations_hours(t, one_way=True)
                        if dur_h > max_duration_hours:
                            continue
                        p = t.get("price", 10**9)
                        if p >= max_price:
                            continue
                        ow_out.append({
                            "dt": dep, "price": p, "transfers": tr,
                            "hours": dur_h, "airline": t.get("airline", ""),
                            "link": t.get("link", ""),
                        })
                    if drill_delay > 0:
                        time.sleep(drill_delay)

                if ow_out:
                    ret_min_d = dep_from + timedelta(days=stay_min_days)
                    ret_max_d = dep_to + timedelta(days=stay_max_days)
                    for rm in return_months:
                        try:
                            in_raw = fetch(
                                dest_code,
                                rm,
                                "",
                                token=token,
                                destination=origin,
                                currency=currency,
                                one_way=True,
                                raise_on_error=False,
                                direct=direct_only,
                                limit=100,
                            )
                        except Exception:
                            in_raw = []
                        for t in in_raw or ():
                            if t.get("return_at"):
                                continue
                            try:
                                ret_dt = parse_dt(t["departure_at"])
                            except (KeyError, ValueError, TypeError):
                                continue
                            if not (ret_min_d <= ret_dt.date() <= ret_max_d):
                                continue
                            tr = int(t.get("transfers", 0) or 0)
                            if tr > max_transfers:
                                continue
                            dur_h, _ = extract_leg_durations_hours(t, one_way=True)
                            if dur_h > max_duration_hours:
                                continue
                            p = t.get("price", 10**9)
                            if p >= max_price:
                                continue
                            ow_in.append({
                                "dt": ret_dt, "price": p, "transfers": tr,
                                "hours": dur_h, "airline": t.get("airline", ""),
                                "link": t.get("link", ""),
                            })
                        if drill_delay > 0:
                            time.sleep(drill_delay)

                for leg_out in ow_out:
                    for leg_in in ow_in:
                        stay = (leg_in["dt"].date() - leg_out["dt"].date()).days
                        if not (stay_min_days <= stay <= stay_max_days):
                            continue
                        total_price = int(leg_out["price"]) + int(leg_in["price"])
                        if total_price > max_price:
                            continue
                        p_key = (origin, dest_code, leg_out["dt"].date(), leg_in["dt"].date())
                        existing_rt = best_rt_price_by_pair.get(p_key)
                        if existing_rt is not None and existing_rt <= total_price:
                            continue

                        al_out = leg_out["airline"]
                        al_in = leg_in["airline"]
                        combo_airline = (
                            f"{al_out}+{al_in}" if (al_out and al_in and al_out != al_in)
                            else (al_out or al_in)
                        )
                        dep_str = leg_out["dt"].strftime("%Y-%m-%d %H:%M")
                        ret_str = leg_in["dt"].strftime("%Y-%m-%d %H:%M")
                        key = (origin, dest_code, dep_str, ret_str, total_price, combo_airline, "split")
                        if key in seen:
                            continue
                        seen.add(key)

                        best_rt_price_by_pair[p_key] = total_price
                        results.append({
                            "origin": origin,
                            "destination": dest_code,
                            "one_way": False,
                            "split_ticket": True,
                            "price": total_price,
                            "price_out": int(leg_out["price"]),
                            "price_back": int(leg_in["price"]),
                            "airline": combo_airline,
                            "depart": dep_str,
                            "return": ret_str,
                            "stay_days": stay,
                            "transfers_to": leg_out["transfers"],
                            "transfers_back": leg_in["transfers"],
                            "hours_to": round(leg_out["hours"], 1),
                            "hours_back": round(leg_in["hours"], 1),
                            "link": build_aviasales_search_link(origin, dest_code, dep_str, ret_str),
                            "link_out": ("https://www.aviasales.ru" + leg_out["link"]) if leg_out["link"] else "",
                            "link_back": ("https://www.aviasales.ru" + leg_in["link"]) if leg_in["link"] else "",
                            "trip_link": build_trip_link(origin, dest_code, dep_str, ret_str, currency),
                        })

    if raise_on_all_failed and total_calls > 0 and failed_calls == total_calls and last_error is not None:
        raise RuntimeError(str(last_error)) from last_error

    # сортировка: сначала цена, при равной цене — меньше времени в пути
    results.sort(key=lambda x: (x["price"], x["hours_to"] + x["hours_back"]))
    return results


def save_csv(rows: list[dict], csv_file: str = CSV_FILE) -> None:
    if not rows:
        return
    with open(csv_file, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=rows[0].keys())
        w.writeheader()
        w.writerows(rows)


def print_table(rows: list[dict], top_n: int = TOP_N) -> None:
    if not rows:
        print("Под ваши условия билетов не найдено. Ослабьте фильтры (MAX_PRICE, MAX_TRANSFERS, даты).")
        return
    print(f"\nНайдено вариантов: {len(rows)}. Лучшие {min(top_n, len(rows))}:\n")
    print(f"{'Цена':>8} | {'Из':3} | {'Куда':4} | {'Авиакомп.':9} | {'Туда':16} | {'Обратно':16} | "
          f"{'Дней':>4} | {'Перес.':6} | {'Часов':9}")
    print("-" * 102)
    for r in rows[:top_n]:
        dest = r.get("destination", DESTINATION)
        print(f"{r['price']:>8} | {r['origin']:3} | {dest:4} | {r['airline']:9} | {r['depart']:16} | "
              f"{r['return']:16} | {r['stay_days']:>4} | "
              f"{r['transfers_to']}/{r['transfers_back']:<4} | {r['hours_to']}/{r['hours_back']}")
    print("\nСсылки на лучший вариант:")
    print("  Aviasales:", rows[0].get("link", ""))
    print("  Trip.com: ", rows[0].get("trip_link", ""))


def notify_telegram(rows: list[dict], destination: str = DESTINATION) -> None:
    bot, chat = os.getenv("TG_BOT_TOKEN"), os.getenv("TG_CHAT_ID")
    if not (bot and chat and rows):
        return
    best = rows[0]
    dest = best.get("destination", destination)
    text = (f"✈️ Лучший билет ({best['origin']} → {dest}): {best['price']} ₽\n"
            f"Авиакомпания: {best['airline']}\n"
            f"Туда: {best['depart']}\nОбратно: {best['return']} ({best['stay_days']} дн.)\n"
            f"Пересадок: {best['transfers_to']}/{best['transfers_back']}\n"
            f"Aviasales: {best.get('link', '')}\n"
            f"Trip.com: {best.get('trip_link', '')}")
    try:
        if requests is not None:
            requests.post(f"https://api.telegram.org/bot{bot}/sendMessage",
                          data={"chat_id": chat, "text": text}, timeout=15)
        else:
            payload = urllib.parse.urlencode({"chat_id": chat, "text": text}).encode("utf-8")
            urllib.request.urlopen(f"https://api.telegram.org/bot{bot}/sendMessage", data=payload, timeout=15)
    except Exception as e:
        print(f"[!] Telegram: {e}", file=sys.stderr)


def _prompt_interactive(args):
    """Интерактивный ввод параметров в консоли при флаге --interactive."""
    print("=== Настройка поиска авиабилетов ===")
    print("Популярные города вылета:", ", ".join(f"{k} ({v})" for k, v in ORIGIN_AIRPORTS.items()))
    raw_origins = input(f"Города вылета через пробел [{' '.join(args.origins)}]: ").strip()
    if raw_origins:
        args.origins = [x.upper() for x in raw_origins.replace(",", " ").split() if x]

    print("Популярные направления:", ", ".join(f"{k} ({v})" for k, v in DESTINATION_AIRPORTS.items()))
    raw_dest = input(f"Пункты назначения через пробел [{' '.join(args.destinations)}]: ").strip()
    if raw_dest:
        args.destinations = [x.upper() for x in raw_dest.replace(",", " ").split() if x]

    raw_from = input(f"Вылет туда с (YYYY-MM-DD) [{args.depart_from}]: ").strip()
    if raw_from:
        args.depart_from = raw_from

    raw_to = input(f"Вылет туда по (YYYY-MM-DD) [{args.depart_to}]: ").strip()
    if raw_to:
        args.depart_to = raw_to

    raw_stay_min = input(f"Мин. дней пребывания [{args.stay_min}]: ").strip()
    if raw_stay_min:
        args.stay_min = int(raw_stay_min)

    raw_stay_max = input(f"Макс. дней пребывания [{args.stay_max}]: ").strip()
    if raw_stay_max:
        args.stay_max = int(raw_stay_max)

    raw_price = input(f"Макс. бюджет туда-обратно, ₽ [{args.max_price}]: ").strip()
    if raw_price:
        args.max_price = int(raw_price)


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="Поиск авиабилетов через Aviasales / Travelpayouts API")
    parser.add_argument("--origins", nargs="+", default=list(ORIGINS),
                        help="Коды IATA городов вылета (например: GOJ MOW LED)")
    parser.add_argument("--destinations", "--destination", nargs="+", dest="destinations",
                        default=list(DESTINATIONS),
                        help="Коды IATA пунктов назначения, можно несколько (например: SGN DAD CXR)")
    parser.add_argument("--depart-from", default=DEPART_FROM.isoformat(),
                        help="Начало окна вылета туда в формате YYYY-MM-DD")
    parser.add_argument("--depart-to", default=DEPART_TO.isoformat(),
                        help="Конец окна вылета туда в формате YYYY-MM-DD")
    parser.add_argument("--stay-min", type=int, default=STAY_MIN_DAYS,
                        help="Минимальная длительность поездки (дней)")
    parser.add_argument("--stay-max", type=int, default=STAY_MAX_DAYS,
                        help="Максимальная длительность поездки (дней)")
    parser.add_argument("--max-price", type=int, default=MAX_PRICE,
                        help="Максимальная цена билета туда-обратно (руб)")
    parser.add_argument("--max-transfers", type=int, default=MAX_TRANSFERS,
                        help="Максимум пересадок в одну сторону")
    parser.add_argument("--max-duration", type=float, default=MAX_DURATION_HOURS,
                        help="Максимум часов в пути в одну сторону")
    parser.add_argument("--top-n", type=int, default=TOP_N,
                        help="Сколько лучших вариантов вывести")
    parser.add_argument("--one-way", action="store_true",
                        help="Искать билеты только в одну сторону (без обратного перелёта)")
    parser.add_argument("--token", default=TOKEN,
                        help="Токен Travelpayouts API (по умолчанию из TP_TOKEN)")
    parser.add_argument("--interactive", "-i", action="store_true",
                        help="Интерактивный выбор маршрута и дат перед запуском")
    return parser.parse_args(argv)


def main(argv=None) -> None:
    args = parse_args(argv)
    if args.interactive:
        _prompt_interactive(args)

    if not args.token:
        sys.exit("Задайте токен: export TP_TOKEN='ваш_токен' или --token 'ваш_токен' (travelpayouts.com)")

    rows = collect(
        token=args.token,
        origins=args.origins,
        destinations=args.destinations,
        depart_from=args.depart_from,
        depart_to=args.depart_to,
        stay_min_days=args.stay_min,
        stay_max_days=args.stay_max,
        max_price=args.max_price,
        max_transfers=args.max_transfers,
        max_duration_hours=args.max_duration,
        one_way=args.one_way,
    )
    print_table(rows, top_n=args.top_n)
    save_csv(rows)
    notify_telegram(rows, destination=",".join(args.destinations))
    if rows:
        print(f"\nВсе результаты сохранены в {CSV_FILE}")


if __name__ == "__main__":
    main()
