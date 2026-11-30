import json
import os
import re
import urllib.error
import urllib.request

import config as app_config


def _read_llm_config():
    raw = getattr(app_config, "LLM_CONFIG", None)
    return dict(raw) if isinstance(raw, dict) else {}


_PROVIDER_DEFAULTS = {
    "gemini": {
        "model": "gemini-3.5-flash-lite",
        "base_url": "https://generativelanguage.googleapis.com/v1beta",
    },
    "openrouter": {
        "model": "google/gemini-2.0-flash-001",
        "base_url": "https://openrouter.ai/api/v1",
    },
    "deepseek": {
        "model": "deepseek-chat",
        "base_url": "https://api.deepseek.com/v1",
    },
    "openai": {
        "model": "gpt-4o-mini",
        "base_url": "https://api.openai.com/v1",
    },
}

_GEMINI_FALLBACK_MODELS = (
    "gemini-3.5-flash-lite",
    "gemini-3-flash-preview",
    "gemini-3.8-flash",
)

_DEAL_HOT_WORDS = (
    "распродаж", "скидк", "промокод", "ошибоч", "горящ", "дешев", "акци",
    "чартер", "sale", "promo", "кэшбэк", "кешбэк", "минус", "выгодн",
)
_NOISE_WORDS = (
    "подписывай", "реклам", "erid:", "партнерский материал", "розыгрыш",
    "ваканси", "страховк", "e-sim", "esim", "сим-карт",
)


class LLMClient:
    """
    Лёгкий клиент для облачных LLM (Google Gemini и любые OpenAI-совместимые API:
    OpenRouter, DeepSeek, OpenAI, Ollama) на стандартной библиотеке Python.

    Если API-ключ не задан или API временно недоступен — автоматически
    переключается на детерминированный эвристический анализ.
    """

    def __init__(self, app=None, cfg=None):
        self.app = app
        self._override_cfg = cfg

    def _log(self, msg):
        if self.app and hasattr(self.app, "log"):
            self.app.log(msg)

    def _resolve_settings(self):
        cfg = dict(self._override_cfg) if isinstance(self._override_cfg, dict) else _read_llm_config()
        enabled = bool(cfg.get("enabled", True))
        provider = str(cfg.get("provider") or "auto").strip().lower()
        api_key = str(cfg.get("api_key") or "").strip()

        if not api_key:
            for env_name, env_provider in (
                ("GEMINI_API_KEY", "gemini"),
                ("OPENROUTER_API_KEY", "openrouter"),
                ("DEEPSEEK_API_KEY", "deepseek"),
                ("OPENAI_API_KEY", "openai"),
                ("LLM_API_KEY", provider if provider != "auto" else "openai"),
            ):
                val = os.getenv(env_name, "").strip()
                if val:
                    api_key = val
                    if provider == "auto":
                        provider = env_provider
                    break

        if provider == "auto":
            if api_key.startswith(("AIza", "AQ.")):
                provider = "gemini"
            elif api_key.startswith("sk-or-"):
                provider = "openrouter"
            else:
                provider = "openai"

        defaults = _PROVIDER_DEFAULTS.get(provider, _PROVIDER_DEFAULTS["openai"])
        model = str(cfg.get("model") or defaults["model"]).strip()
        base_url = str(cfg.get("base_url") or defaults["base_url"]).strip().rstrip("/")
        timeout = int(cfg.get("timeout", 20))
        return {
            "enabled": enabled and bool(api_key),
            "provider": provider,
            "api_key": api_key,
            "model": model,
            "base_url": base_url,
            "timeout": max(5, min(60, timeout)),
        }

    def is_configured(self):
        return self._resolve_settings()["enabled"]

    def provider_label(self):
        s = self._resolve_settings()
        if not s["enabled"]:
            return "🧠 Автоанализ (без LLM-ключа)"
        return f"🤖 {s['provider'].capitalize()} ({s['model']})"

    # ───────────── HTTP-запросы к LLM ─────────────

    def _call_json(self, system_prompt, user_payload):
        """Отправляет запрос в LLM и возвращает распарсенный JSON-dict или None."""
        s = self._resolve_settings()
        if not s["enabled"]:
            return None

        user_text = json.dumps(user_payload, ensure_ascii=False)
        try:
            if s["provider"] == "gemini":
                candidates = [s["model"]] + [
                    m for m in _GEMINI_FALLBACK_MODELS if m != s["model"]
                ]
                body = {
                    "system_instruction": {"parts": [{"text": system_prompt}]},
                    "contents": [{"role": "user", "parts": [{"text": user_text}]}],
                    "generationConfig": {
                        "temperature": 0.2,
                        "responseMimeType": "application/json",
                    },
                }
                encoded = json.dumps(body, ensure_ascii=False).encode("utf-8")
                text = ""
                last_err = None
                for model_name in candidates:
                    url = f"{s['base_url']}/models/{model_name}:generateContent?key={s['api_key']}"
                    req = urllib.request.Request(
                        url,
                        data=encoded,
                        headers={"Content-Type": "application/json"},
                    )
                    try:
                        with urllib.request.urlopen(req, timeout=s["timeout"]) as resp:
                            raw = json.loads(resp.read().decode("utf-8"))
                        parts = (
                            raw.get("candidates", [{}])[0]
                            .get("content", {})
                            .get("parts", [])
                        )
                        text = "".join(p.get("text", "") for p in parts if isinstance(p, dict)).strip()
                        if text:
                            break
                    except urllib.error.HTTPError as e:
                        last_err = e
                        if e.code in (404, 429, 503):
                            self._log(f"[LLM] Gemini {model_name} returned HTTP {e.code}, trying fallback")
                            continue
                        raise
                if not text and last_err is not None:
                    raise last_err
            else:
                url = f"{s['base_url']}/chat/completions"
                body = {
                    "model": s["model"],
                    "temperature": 0.2,
                    "response_format": {"type": "json_object"},
                    "messages": [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": user_text},
                    ],
                }
                headers = {
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {s['api_key']}",
                    "User-Agent": "telegram-smart-home/1.0",
                }
                req = urllib.request.Request(
                    url,
                    data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                    headers=headers,
                )
                with urllib.request.urlopen(req, timeout=s["timeout"]) as resp:
                    raw = json.loads(resp.read().decode("utf-8"))
                text = (
                    raw.get("choices", [{}])[0]
                    .get("message", {})
                    .get("content", "")
                    .strip()
                )

            return self._parse_json_response(text)
        except Exception as e:
            self._log(f"[LLM] Request failed ({s['provider']}): {e}")
            return None

    @staticmethod
    def _parse_json_response(text):
        if not text:
            return None
        cleaned = text.strip()
        if cleaned.startswith("```"):
            cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned, flags=re.S).strip()
        try:
            parsed = json.loads(cleaned)
            return parsed if isinstance(parsed, dict) else None
        except Exception:
            m = re.search(r"\{.*\}", cleaned, flags=re.S)
            if not m:
                return None
            try:
                parsed = json.loads(m.group(0))
                return parsed if isinstance(parsed, dict) else None
            except Exception:
                return None

    # ───────────── Анализ скидок и новостей ─────────────

    def analyze_deals(self, deals, route_context, only_my_routes=False):
        """
        Оценивает список скидок/новостей: отсеивает рекламу, нецелевые направления и неподходящие даты,
        выделяет совпадения с маршрутом и датами пользователя, извлекает промокоды и формирует дайджест.
        """
        items = list(deals or [])
        dep_from = str(route_context.get("depart_from") or "").strip()
        ret_to = str(route_context.get("return_to") or route_context.get("depart_to") or "").strip()
        dates_label = f" на даты {dep_from}..{ret_to}" if (dep_from and ret_to) else ""
        if not items:
            empty_msg = (
                f"По вашему направлению{dates_label} свежих акций и распродаж сейчас не найдено."
                if only_my_routes else "Новых акций и распродаж пока не найдено."
            )
            return {
                "digest": empty_msg,
                "items": [],
                "used_llm": False,
                "provider": self.provider_label(),
            }

        heuristic = self._heuristic_analyze_deals(items, route_context, only_my_routes=only_my_routes)
        if not self.is_configured():
            return heuristic

        compact_candidates = [
            {
                "id": d["id"],
                "source": d.get("source", ""),
                "kind": d.get("kind", ""),
                "title": d.get("title", "")[:140],
                "text": d.get("text", "")[:260],
                "price": d.get("price"),
                "route_hint": d.get("route", ""),
                "offer_date": d.get("published_at", ""),
                "prefiltered_match": bool(d.get("matches_route")),
                "matches_dates": d.get("matches_dates"),
            }
            for d in items[:18]
        ]
        strict_rule = (
            "ВАЖНО: пользователь включил строгий фильтр ПО НАПРАВЛЕНИЮ И ДАТАМ ПОЕЗДКИ "
            "(направление: user_route.destinations_labels и user_route.keywords; "
            "окно вылета: user_route.depart_from..user_route.depart_to, возврат: "
            "user_route.return_from..user_route.return_to, допуск ±10-14 дней). "
            "Ставь matches_route=true ТОЛЬКО для предложений, которые ОДНОВРЕМЕННО подходят: "
            "1) по выбранному географическому направлению (или это универсальный промокод авиакомпании/агрегатора, "
            "применимый к этому перелёту), И "
            "2) по датам поездки (даты перелёта из акции попадают в период user_route.depart_from..user_route.return_to ±2 недели, "
            "либо это открытый промокод/распродажа без жёстких ограничений на ближайшие дни, действующая на эти даты). "
            "ОБЯЗАТЕЛЬНО отбрасывай (matches_route=false и score<=3): "
            "- горящие билеты на ближайшие дни/другие месяцы (например, «сегодня в ночь», «завтра», декабрь/январь/август, "
            "если пользователь летит в феврале–марте); "
            "- любые чужие города/страны (Ижевск, Ульяновск, Бари, Хургада, Бразилия, Эстония и т.п.); "
            "- новостные дайджесты без скидки, рекламу, eSIM, отели без перелётов и дорогие пакетные туры. "
            if only_my_routes else ""
        )
        system_prompt = (
            "Ты аналитик дешёвых авиабилетов и распродаж для русскоязычного путешественника. "
            "Отфильтруй рекламу, eSIM, отели без перелётов, общие новостные дайджесты и шум. "
            + strict_rule
            + "Верни строго JSON формата: "
            '{"digest": "краткая сводка в 1-2 предложения на русском", '
            '"items": [{"id": "...", "score": 1..10, "matches_route": true/false, '
            '"summary": "суть предложения с датами/ценой до 90 символов", "promo_code": ""}]}. '
            "Оценка 8-10 — реально выгодная скидка/промокод/распродажа точно на маршрут и даты; "
            "6-7 — достойное спецпредложение по маршруту и датам; 4-5 — умеренно интересно; "
            "1-3 — шум/реклама/не те даты/чужое направление."
        )
        resp = self._call_json(
            system_prompt,
            {"user_route": route_context, "candidates": compact_candidates},
        )
        if not resp or not isinstance(resp.get("items"), list):
            return heuristic

        by_id = {d["id"]: dict(d) for d in items}
        ranked = []
        for ai_item in resp["items"]:
            if not isinstance(ai_item, dict):
                continue
            deal_id = ai_item.get("id")
            if deal_id not in by_id:
                continue
            try:
                score = max(1, min(10, int(ai_item.get("score", 5))))
            except (TypeError, ValueError):
                score = 5
            if score < 4:
                continue
            merged = by_id[deal_id]
            ai_match = ai_item.get("matches_route")
            merged["matches_route"] = bool(ai_match) if ai_match is not None else bool(merged.get("matches_route"))
            if only_my_routes and not merged["matches_route"]:
                continue
            merged["score"] = score
            if ai_item.get("summary"):
                merged["summary"] = str(ai_item["summary"]).strip()[:140]
            if ai_item.get("promo_code"):
                merged["promo_code"] = str(ai_item["promo_code"]).strip()[:32]
            ranked.append(merged)

        if not ranked and not only_my_routes:
            return heuristic

        ranked.sort(
            key=lambda x: (
                not x.get("matches_route", False),
                -int(x.get("score", 0)),
                x.get("price") or 10**9,
            )
        )
        digest = str(resp.get("digest") or heuristic["digest"]).strip()[:320]
        return {
            "digest": digest,
            "items": ranked,
            "used_llm": True,
            "provider": self.provider_label(),
        }

    def _heuristic_analyze_deals(self, deals, route_context, only_my_routes=False):
        keywords = [
            str(k).lower()
            for k in (route_context.get("keywords") or [])
            if k and len(str(k)) >= 2
        ]
        max_price = int(route_context.get("max_price") or 60000)

        scored = []
        for raw in deals:
            d = dict(raw)
            haystack = f"{d.get('title', '')} {d.get('text', '')} {d.get('route', '')}".lower()

            if any(noise in haystack for noise in _NOISE_WORDS) and not d.get("price"):
                continue

            score = 5
            if only_my_routes and d.get("matches_dates") is False:
                continue
            matched = bool(d.get("matches_route"))
            if not matched and keywords:
                matched = any(
                    re.search(rf"(?<!\w){re.escape(kw)}", haystack)
                    for kw in keywords
                )
            if d.get("matches_dates") is False:
                matched = False
            if only_my_routes and not matched:
                continue
            if matched:
                score += 3

            if any(hw in haystack for hw in _DEAL_HOT_WORDS):
                score += 1
            if d.get("promo_code"):
                score += 1
            price = d.get("price")
            if isinstance(price, (int, float)) and price > 0:
                if price <= max_price * 0.55:
                    score += 2
                elif price <= max_price:
                    score += 1

            d["matches_route"] = matched
            d["score"] = max(1, min(10, score))
            if not d.get("summary"):
                title = str(d.get("title") or d.get("text") or "").strip()
                d["summary"] = title[:110] + ("…" if len(title) > 110 else "")
            scored.append(d)

        scored.sort(
            key=lambda x: (
                not x.get("matches_route", False),
                -int(x.get("score", 0)),
                x.get("price") or 10**9,
            )
        )
        matched_cnt = sum(1 for x in scored if x.get("matches_route"))
        if only_my_routes:
            digest = (
                f"По вашему направлению найдено {len(scored)} актуальных акций и скидок."
                if scored
                else "По вашему направлению свежих акций сейчас не найдено."
            )
        elif matched_cnt:
            digest = (
                f"Найдено {len(scored)} актуальных акций, из них {matched_cnt} "
                "совпадают с вашим направлением/регионом."
            )
        elif scored:
            digest = f"Собрано {len(scored)} свежих скидок и распродаж авиабилетов."
        else:
            digest = "Подходящих скидок и распродаж сейчас не найдено."

        return {
            "digest": digest,
            "items": scored,
            "used_llm": False,
            "provider": self.provider_label(),
        }

    # ───────────── Оценка найденных билетов ─────────────

    def evaluate_flights(self, flights, price_history, route_context, top_deals=None):
        """Краткий вердикт (ИИ или эвристика): выгодная ли сейчас цена на найденные билеты."""
        rows = list(flights or [])
        if not rows:
            return ""

        fallback = self._heuristic_evaluate_flights(rows, price_history, route_context)
        if not self.is_configured():
            return fallback

        payload = {
            "route": route_context,
            "best_flights": [
                {
                    "origin": r.get("origin"),
                    "destination": r.get("destination"),
                    "price": r.get("price"),
                    "airline": r.get("airline"),
                    "depart": r.get("depart"),
                    "hours_to": r.get("hours_to"),
                    "hours_back": r.get("hours_back"),
                    "transfers_to": r.get("transfers_to"),
                    "one_way": r.get("one_way"),
                }
                for r in rows[:5]
            ],
            "price_history": price_history or {},
            "related_deals": [
                {"title": d.get("summary") or d.get("title"), "price": d.get("price")}
                for d in (top_deals or [])[:3]
            ],
        }
        system_prompt = (
            "Ты эксперт по ценам на авиабилеты. Проанализируй найденные билеты, "
            "историю минимальных цен и бюджет пользователя. Верни строго JSON: "
            '{"verdict": "1-2 коротких предложения на русском: стоит ли брать сейчас или ждать"}. '
            "Не выдумывай цены, опирайся только на переданные данные."
        )
        resp = self._call_json(system_prompt, payload)
        if resp and resp.get("verdict"):
            return str(resp["verdict"]).strip()[:280]
        return fallback

    @staticmethod
    def _heuristic_evaluate_flights(rows, price_history, route_context):
        best = rows[0]
        price = int(best.get("price", 0))
        origin = best.get("origin", "")
        dest = best.get("destination", "")
        mode = "ow" if best.get("one_way") else "rt"
        hist = (price_history or {}).get(f"{origin}->{dest}:{mode}") or {}
        prev_min = hist.get("min_price")
        budget = int(route_context.get("max_price") or 60000)

        price_fmt = f"{price:,}".replace(",", " ")
        if prev_min and price < prev_min:
            diff = prev_min - price
            diff_fmt = f"{diff:,}".replace(",", " ")
            pct = round(diff * 100 / prev_min)
            return (
                f"🔥 Новый минимум по {origin}→{dest}: {price_fmt} ₽ "
                f"(ниже прошлого рекорда на {diff_fmt} ₽ / -{pct}%) — отличный момент для покупки."
            )
        if prev_min and price <= prev_min * 1.03:
            return f"✅ Цена {price_fmt} ₽ ({origin}→{dest}) держится на уровне лучшего минимума."
        if budget > 0 and price <= budget * 0.75:
            return f"💰 Лучший билет {price_fmt} ₽ заметно ниже вашего бюджета — выгодный вариант."
        return f"ℹ️ Лучший найденный вариант: {price_fmt} ₽ ({origin}→{dest}, {best.get('hours_to', '?')} ч в пути)."
