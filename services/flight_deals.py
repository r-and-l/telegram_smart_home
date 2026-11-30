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


def build_route_keywords(origins, destinations, custom_airports=None):
    """Собирает ключевые слова (города, страны, коды IATA) по выбранным маршрутам пользователя."""
    kws = set()
    custom = custom_airports or {}
    dest_set = {str(d).upper().strip() for d in (destinations or []) if d}
    orig_set = {str(o).upper().strip() for o in (origins or []) if o}

    for code in dest_set:
        kws.add(code.lower())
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
            for word in re.split(r"[\s,/]+", clean_group):
                if len(word) >= 4 and word != "и":
                    kws.add(word[:6] if len(word) >= 6 else word)
            # Если выбрана страна ЮВА — добавляем «ази» для общих распродаж по Азии
            if any(c in dest_set for c in ("SGN", "DAD", "CXR", "PQC", "HAN", "BKK", "HKT", "DPS", "SIN", "KUL", "SYX")):
                kws.add("ази")

    # Исключаем слишком общие слова, чтобы не было ложных срабатываний
    kws.discard("город")
    kws.discard("аэропорт")
    # Города вылета не используем как единственное совпадение (иначе любой пост "из Москвы" совпадёт),
    # но возвращаем их отдельно для контекста LLM.
    return {
        "keywords": sorted(kws),
        "origins": sorted(orig_set),
        "destinations": sorted(dest_set),
    }


class FlightDealsFetcher:
    """
    Собирает скидки, спецпредложения и новости о распродажах авиабилетов из 3 источников:
      1. Travelpayouts Special Offers API (официальные распродажи авиакомпаний)
      2. RSS-ленты Vandrouki и Pirates.travel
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

    def fetch_special_offers(self, token, origins, destinations=None, currency="rub"):
        """Загружает официальные спецпредложения Travelpayouts по городам вылета."""
        if not token:
            return []
        dest_set = {str(d).upper().strip() for d in (destinations or []) if d}
        results = []
        seen = set()

        for orig in list(origins or ["MOW"])[:3]:
            orig_code = str(orig).upper().strip()
            params = urllib.parse.urlencode({
                "origin": orig_code,
                "locale": "ru",
                "currency": currency,
                "token": token,
            })
            url = f"https://api.travelpayouts.com/aviasales/v3/get_special_offers?{params}"
            try:
                raw = json.loads(_http_get_text(url, timeout=10))
                offers = raw.get("data") or []
            except Exception as e:
                self._log(f"[DEALS] Travelpayouts special_offers failed ({orig_code}): {e}")
                continue

            for o in offers[:10]:
                if not isinstance(o, dict):
                    continue
                dest = str(o.get("destination") or "").upper().strip()
                price = o.get("price")
                dep = str(o.get("departure_at") or "")[:10]
                deal_id = f"tp:{orig_code}:{dest}:{dep}:{price}"
                if deal_id in seen:
                    continue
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

                results.append({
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
                    "matches_route": dest in dest_set,
                })
        return results

    def fetch_rss_deals(self, feeds=None, per_feed=6):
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

    def fetch_telegram_channel_deals(self, channels=None, per_channel=6):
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

    def fetch_all(self, token, origins, destinations, currency="rub"):
        """Собирает и дедуплицирует свежие предложения со всех 3 источников."""
        combined = []
        combined.extend(self.fetch_special_offers(token, origins, destinations, currency=currency))
        combined.extend(self.fetch_rss_deals())
        combined.extend(self.fetch_telegram_channel_deals())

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
            deduped.append(item)
        return deduped
