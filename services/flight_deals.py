import html as html_lib
import json
import re
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

import config as app_config
from flight_finder import flight_finder


DEFAULT_RSS_FEEDS = [
    ("Vandrouki", "https://vandrouki.ru/feed/"),
    ("TravelRadar", "https://travelradar.world/feed/"),
]

DEFAULT_TG_CHANNELS = [
    "vandroukiru",
    "samokatus",
    "aviasales",
]

_PRICE_RE = re.compile(
    r"(\d{1,3}(?:[\s\u00a0\u202f]\d{3})+|\d{4,6})\s*(?:₽|руб(?:\.|лей|ля)?|р\.?(?![а-яa-z]))",
    re.IGNORECASE,
)
_PROMO_RE = re.compile(
    r"(?:промокод[а-я]*|promo(?:\s*code)?|код)\s*[:«\"'`]?\s*([A-Z0-9][A-Z0-9_-]{2,19})",
    re.IGNORECASE,
)
_TG_POST_RE = re.compile(
    r'data-post="([^"]+)".*?tgme_widget_message_text[^>]*>(.*?)</div>',
    re.S,
)
_HREF_RE = re.compile(r'href="(https?://[^"]+)"')


def _read_deals_config():
    raw = getattr(app_config, "FLIGHT_DEALS_CONFIG", None)
    return dict(raw) if isinstance(raw, dict) else {}


def _clean_html(raw_html):
    text = re.sub(r"<br\s*/?>", "\n", str(raw_html or ""), flags=re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html_lib.unescape(text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def _extract_price(text):
    matches = _PRICE_RE.findall(str(text or ""))
    prices = []
    for m in matches:
        digits = re.sub(r"\D", "", m)
        if digits:
            val = int(digits)
            if 500 <= val <= 500000:
                prices.append(val)
    return min(prices) if prices else None


def _extract_promo(text):
    m = _PROMO_RE.search(str(text or ""))
    if not m:
        return ""
    candidate = m.group(1).strip()
    if candidate.isdigit() and len(candidate) < 4:
        return ""
    return candidate


def _http_get_text(url, timeout=8):
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/126.0.0.0 Safari/537.36"
            ),
            "Accept-Language": "ru-RU,ru;q=0.9",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace")


_AIRPORT_ALIASES = {
    "SGN": ("хошимин", "сайгон", "вьетнам"),
    "DAD": ("дананг", "вьетнам"),
    "CXR": ("нячанг", "камран", "вьетнам"),
    "PQC": ("фукуок", "вьетнам"),
    "HAN": ("хано", "вьетнам"),
    "DLI": ("далат", "вьетнам"),
    "BKK": ("бангкок", "таиланд", "тайланд"),
    "HKT": ("пхукет", "таиланд", "тайланд"),
    "DPS": ("бали", "денпасар", "индонез"),
    "SYX": ("сань", "хайнань", "кита"),
    "HAK": ("хайкоу", "хайнань", "кита"),
    "CMB": ("коломбо", "шри-ланк", "шри ланк"),
    "MLE": ("мальдив", "мале"),
    "DXB": ("дуба", "оаэ", "эмират"),
    "IST": ("стамбул", "турц"),
    "AYT": ("анталь", "анталия", "турц"),
}

_UNIVERSAL_PROMO_WORDS = (
    "промокод", "распродажа авиакомпани", "распродажа аэрофлот",
    "распродажа s7", "распродажа побед", "распродажа trip",
    "скидка на все", "кэшбэк на авиабилет", "кешбэк на авиабилет",
)


def build_route_keywords(origins, destinations, custom_airports=None):
    """Собирает ключевые слова (города, алиасы, страны, коды IATA) строго по выбранным направлениям."""
    kws = set()
    custom = custom_airports or {}
    dest_set = {str(d).upper().strip() for d in (destinations or []) if d}
    orig_set = {str(o).upper().strip() for o in (origins or []) if o}

    for code in dest_set:
        kws.add(code.lower())
        for alias in _AIRPORT_ALIASES.get(code, ()):
            kws.add(alias)
        name = (
            custom.get(code)
            or flight_finder.DESTINATION_AIRPORTS.get(code)
            or flight_finder.ORIGIN_AIRPORTS.get(code)
        )
        if name:
            for part in re.split(r"[\s,·()/-]+", str(name).lower()):
                if len(part) >= 3:
                    kws.add(part[:6] if len(part) >= 6 else part)

    for group_title, airports in getattr(flight_finder, "DESTINATION_GROUPS", {}).items():
        if any(code in airports for code in dest_set):
            clean_group = re.sub(r"^[^\wА-Яа-я]+", "", group_title).lower()
            # Если в заголовке одна страна (например, «Вьетнам», «Таиланд»), добавляем её;
            # для сборных групп через запятую («Индонезия, Малайзия, Сингапур») опираемся на точные алиасы выше.
            if "," not in clean_group and " и " not in clean_group:
                for word in re.split(r"[\s/]+", clean_group):
                    if len(word) >= 4:
                        kws.add(word[:6] if len(word) >= 6 else word)

    kws.discard("город")
    kws.discard("аэропорт")
    return {
        "keywords": sorted(kws),
        "origins": sorted(orig_set),
        "destinations": sorted(dest_set),
    }


def _matches_keywords(text, keywords):
    hay = str(text or "").lower()
    if not hay:
        return False
    for kw in keywords or ():
        if kw and re.search(rf"(?<!\w){re.escape(str(kw).lower())}", hay):
            return True
    return False


class FlightDealsFetcher:
    """
    Собирает скидки, спецпредложения и новости о распродажах авиабилетов из 3 источников:
      1. Travelpayouts Special Offers API (официальные распродажи по выбранным направлениям)
      2. RSS-ленты Vandrouki и TravelRadar
      3. Публичные Telegram-каналы (@vandroukiru, @samokatus, @aviasales)
    """

    def __init__(self, app=None, cfg=None):
        self.app = app
        self._override_cfg = cfg

    def _log(self, msg):
        if self.app and hasattr(self.app, "log"):
            self.app.log(msg)

    def _cfg(self):
        return dict(self._override_cfg) if isinstance(self._override_cfg, dict) else _read_deals_config()

    def _parse_tp_offer(self, o, orig_code, dest_set, seen, forced_match=False):
        if not isinstance(o, dict):
            return None
        dest = str(o.get("destination") or "").upper().strip()
        price = o.get("price")
        dep = str(o.get("departure_at") or "")[:10]
        deal_id = f"tp:{orig_code}:{dest}:{dep}:{price}"
        if deal_id in seen:
            return None
        seen.add(deal_id)

        airline = o.get("airline_title") or o.get("airline") or ""
        dest_name = o.get("destination_name") or dest
        orig_name = o.get("origin_name") or orig_code
        link = str(o.get("link") or "")
        full_link = (
            f"https://www.aviasales.ru{link}" if link.startswith("/") else link
        )
        title = f"{orig_name} → {dest_name} ({airline})" if airline else f"{orig_name} → {dest_name}"
        text = o.get("title") or title
        if dep:
            text = f"{text} · вылет {dep}"

        return {
            "id": deal_id,
            "source": "Aviasales Акция",
            "kind": "special_offer",
            "title": title,
            "text": text,
            "route": f"{orig_code}→{dest}",
            "price": int(price) if isinstance(price, (int, float)) else None,
            "promo_code": "",
            "link": full_link,
            "published_at": dep,
            "matches_route": bool(forced_match or (dest in dest_set)),
        }

    def fetch_special_offers(self, token, origins, destinations=None, currency="rub", only_my_routes=True):
        """Загружает официальные спецпредложения Travelpayouts по выбранным направлениям."""
        if not token:
            return []
        dest_list = [str(d).upper().strip() for d in (destinations or []) if d]
        dest_set = set(dest_list)
        results = []
        seen = set()

        for orig in list(origins or ["MOW"])[:3]:
            orig_code = str(orig).upper().strip()
            # 1. Прицельные спецпредложения строго по каждому выбранному направлению
            for dest_code in dest_list[:5]:
                params = urllib.parse.urlencode({
                    "origin": orig_code,
                    "destination": dest_code,
                    "locale": "ru",
                    "currency": currency,
                    "token": token,
                })
                url = f"https://api.travelpayouts.com/aviasales/v3/get_special_offers?{params}"
                try:
                    raw = json.loads(_http_get_text(url, timeout=8))
                    offers = raw.get("data") or []
                except Exception as e:
                    self._log(f"[DEALS] Travelpayouts special_offers failed ({orig_code}->{dest_code}): {e}")
                    continue
                for o in offers[:5]:
                    parsed = self._parse_tp_offer(o, orig_code, dest_set, seen, forced_match=True)
                    if parsed:
                        results.append(parsed)

            # 2. Общие спецпредложения по городу вылета — только в режиме «Все скидки»
            if not only_my_routes or not dest_list:
                params = urllib.parse.urlencode({
                    "origin": orig_code,
                    "locale": "ru",
                    "currency": currency,
                    "token": token,
                })
                url = f"https://api.travelpayouts.com/aviasales/v3/get_special_offers?{params}"
                try:
                    raw = json.loads(_http_get_text(url, timeout=8))
                    offers = raw.get("data") or []
                except Exception as e:
                    self._log(f"[DEALS] Travelpayouts special_offers failed ({orig_code}): {e}")
                    continue
                for o in offers[:10]:
                    parsed = self._parse_tp_offer(o, orig_code, dest_set, seen)
                    if parsed:
                        results.append(parsed)
        return results

    def fetch_rss_deals(self, feeds=None, per_feed=12):
        """Парсит RSS-ленты Vandrouki / Pirates.travel."""
        active_feeds = feeds if feeds is not None else self._cfg().get("rss_feeds", DEFAULT_RSS_FEEDS)
        results = []
        for entry in active_feeds:
            if isinstance(entry, (list, tuple)) and len(entry) >= 2:
                source_name, url = str(entry[0]), str(entry[1])
            elif isinstance(entry, dict):
                source_name = str(entry.get("name") or "RSS")
                url = str(entry.get("url") or "")
            else:
                continue
            if not url:
                continue

            try:
                xml_text = _http_get_text(url, timeout=10)
                root = ET.fromstring(xml_text)
            except Exception as e:
                self._log(f"[DEALS] RSS fetch failed ({source_name}): {e}")
                continue

            for item in root.findall(".//item")[:per_feed]:
                title = _clean_html(item.findtext("title") or "")
                link = str(item.findtext("link") or "").strip()
                desc = _clean_html(item.findtext("description") or "")
                pub = str(item.findtext("pubDate") or "").strip()
                if not title:
                    continue
                full_text = f"{title}. {desc}" if desc else title
                deal_id = f"rss:{link or title[:80]}"
                results.append({
                    "id": deal_id,
                    "source": source_name,
                    "kind": "rss",
                    "title": title,
                    "text": full_text[:400],
                    "route": "",
                    "price": _extract_price(full_text),
                    "promo_code": _extract_promo(full_text),
                    "link": link,
                    "published_at": pub[:25],
                    "matches_route": False,
                })
        return results

    def fetch_telegram_channel_deals(self, channels=None, per_channel=15):
        """Парсит публичные веб-превью Telegram-каналов со скидками (https://t.me/s/<channel>)."""
        active_channels = (
            channels if channels is not None
            else self._cfg().get("telegram_channels", DEFAULT_TG_CHANNELS)
        )
        results = []
        for raw_ch in active_channels:
            ch = str(raw_ch or "").lstrip("@").strip()
            if not ch:
                continue
            url = f"https://t.me/s/{ch}"
            try:
                page = _http_get_text(url, timeout=10)
            except Exception as e:
                self._log(f"[DEALS] TG channel fetch failed (@{ch}): {e}")
                continue

            matches = _TG_POST_RE.findall(page)
            for post_id, raw_body in reversed(matches[-per_channel:]):
                clean = _clean_html(raw_body)
                if len(clean) < 20:
                    continue
                first_line = clean.split("\n", 1)[0]
                title = first_line[:110] + ("…" if len(first_line) > 110 else "")
                hrefs = [
                    u for u in _HREF_RE.findall(raw_body)
                    if not u.startswith("https://t.me/")
                ]
                link = hrefs[0] if hrefs else f"https://t.me/{post_id}"
                results.append({
                    "id": f"tg:{post_id}",
                    "source": f"@{ch}",
                    "kind": "telegram",
                    "title": title,
                    "text": clean[:450],
                    "route": "",
                    "price": _extract_price(clean),
                    "promo_code": _extract_promo(clean),
                    "link": link,
                    "published_at": "",
                    "matches_route": False,
                })
        return results

    def fetch_all(self, token, origins, destinations, currency="rub",
                  only_my_routes=True, custom_airports=None):
        """Собирает, дедуплицирует и (при only_my_routes=True) отбирает акции строго по направлению."""
        combined = []
        combined.extend(
            self.fetch_special_offers(
                token, origins, destinations, currency=currency, only_my_routes=only_my_routes
            )
        )
        combined.extend(self.fetch_rss_deals())
        combined.extend(self.fetch_telegram_channel_deals())

        kw_info = build_route_keywords(origins, destinations, custom_airports)
        keywords = kw_info["keywords"]

        # Дедупликация по ссылке (часто один и тот же пост есть и в RSS Vandrouki, и в @vandroukiru)
        deduped = []
        seen_links = set()
        seen_ids = set()
        for item in combined:
            norm_link = str(item.get("link") or "").split("?", 1)[0].rstrip("/").lower()
            if item["id"] in seen_ids:
                continue
            if norm_link and norm_link in seen_links and item.get("kind") != "special_offer":
                continue
            seen_ids.add(item["id"])
            if norm_link:
                seen_links.add(norm_link)

            hay = f"{item.get('title', '')} {item.get('text', '')} {item.get('route', '')}"
            is_match = bool(item.get("matches_route")) or _matches_keywords(hay, keywords)
            is_universal_promo = bool(item.get("promo_code")) or any(
                pw in hay.lower() for pw in _UNIVERSAL_PROMO_WORDS
            )
            item["matches_route"] = is_match

            if only_my_routes and not (is_match or is_universal_promo):
                continue
            deduped.append(item)
        return deduped
