"""
Rich HTML builders for Telegram Rich Messages (Bot API 10.1+).

Вместо раздельного text + inline_keyboard все кнопки встраиваются
прямо в тело сообщения через <tg-button> / <tg-button-row>.
"""

from datetime import datetime
from html import escape

from config import TIMER_CONFIG
from core import devices
from ui.translations import WEATHER_TRANSLATIONS, MOON_PHASES, AC_MODES, FAN_MODES


# ───────────── Утилиты ─────────────

def _btn(text, callback_data, style=None):
    """Кнопка с callback_data."""
    style_attr = f' style="{style}"' if style else ''
    return (
        f'<tg-button type="callback_data"{style_attr}'
        f' data="{escape(callback_data)}">{escape(text)}</tg-button>'
    )


def _btn_disabled(text, style=None):
    """Заблокированная кнопка (отображение значения)."""
    style_attr = f' style="{style}"' if style else ''
    return f'<tg-button type="disabled"{style_attr}>{escape(text)}</tg-button>'


def _btn_row(buttons_html, align=None):
    """Оборачивает список HTML-кнопок в <tg-button-row>."""
    align_attr = f' align="{align}"' if align else ''
    return f'<tg-button-row{align_attr}>{"".join(buttons_html)}</tg-button-row>'


def _paired_btn_rows(buttons_html, align="center"):
    """Раскладывает кнопки в сетку по 2 в ряд."""
    return [
        _btn_row(buttons_html[i:i + 2], align=align)
        for i in range(0, len(buttons_html), 2)
    ]


def _device_icon(state):
    return "🟢" if state == "on" else "⚫"


def _device_minutes_on(app, entity, state):
    """Целое число минут во включённом состоянии или None."""
    if state != "on" or app is None:
        return None
    last_changed = app.get_state(entity, attribute="last_changed")
    if not last_changed:
        return None
    try:
        changed_time = datetime.fromisoformat(last_changed.replace("Z", "+00:00"))
    except Exception:
        return None
    return max(0, int((datetime.now(changed_time.tzinfo) - changed_time).total_seconds() / 60))


def _device_time_on(app, entity, state):
    """Время работы устройства в минутах."""
    minutes = _device_minutes_on(app, entity, state)
    if minutes is None:
        return None
    return f"💡 {minutes} мин"


def _extract_climate_sensor(app, sensor_item):
    """Извлекает (clean_name, temp_val, hum_val, fallback_val) из описания датчика."""
    raw_name = sensor_item["name"]
    entity_data = sensor_item.get("entity")
    clean_name = raw_name.replace("Т в ", "").replace("Т ", "").strip().capitalize()
    temp_val = None
    hum_val = None
    fallback_val = None

    if isinstance(entity_data, dict):
        temp_entity = entity_data.get("temperature")
        hum_entity = entity_data.get("humidity")
        temp_val = app.get_state(temp_entity) if temp_entity else None
        hum_val = app.get_state(hum_entity) if hum_entity else None
    elif isinstance(entity_data, list):
        for ent in entity_data:
            if isinstance(ent, str):
                val = app.get_state(ent)
                if val is not None:
                    if "temp" in ent or "temperatura" in ent:
                        temp_val = val
                    elif "vlag" in ent or "vlazhnost" in ent or "hum" in ent:
                        hum_val = val
    elif isinstance(entity_data, str):
        val = app.get_state(entity_data)
        if val is not None:
            ent_lower = entity_data.lower()
            if "temp" in ent_lower or "temperatura" in ent_lower:
                temp_val = val
            elif "vlag" in ent_lower or "vlazhnost" in ent_lower or "hum" in ent_lower:
                hum_val = val
            else:
                fallback_val = str(val)
        else:
            fallback_val = "нет данных"

    return clean_name, temp_val, hum_val, fallback_val


def _climate_comfort_badge(temp_val, hum_val):
    """Краткий статус микроклимата по температуре и влажности."""
    issues = []
    has_numeric = False

    if temp_val is not None:
        try:
            temp = float(str(temp_val).replace(",", "."))
            has_numeric = True
            if temp < 20.0:
                issues.append("🥶 Прохладно")
            elif temp > 26.0:
                issues.append("🔥 Жарко")
        except (ValueError, TypeError):
            pass

    if hum_val is not None:
        try:
            hum = float(str(hum_val).replace(",", "."))
            has_numeric = True
            if hum < 30.0:
                issues.append("🌵 Сухо")
            elif hum > 65.0:
                issues.append("💦 Сыро")
        except (ValueError, TypeError):
            pass

    if issues:
        return " · ".join(issues)
    return "✅ Комфорт" if has_numeric else "ℹ️ Нет данных"


def _to_float(val):
    if val is None:
        return None
    try:
        return float(str(val).replace(",", "."))
    except (ValueError, TypeError):
        return None


def _build_home_status_rows(app=None, ac_device=None, light_monitor=None, flight_monitor=None):
    """Строит строки сводной KPI-таблицы для главного экрана."""
    rows = []

    if app is not None:
        lights_list = devices.controllable("lights")
        on_lights = [n for n, e in lights_list if app.get_state(e) == "on"]
        if lights_list:
            light_status = (
                f"🟢 {len(on_lights)} / {len(lights_list)} вкл"
                if on_lights else f"⚫ Выкл (0 / {len(lights_list)})"
            )
        else:
            light_status = "—"

        if light_monitor is not None:
            overdue = sum(
                len(ents) for ents in (getattr(light_monitor, "notifications", {}) or {}).values()
                if ents
            )
            active_timers = len(getattr(light_monitor, "active_timers", {}) or {})
            if overdue:
                light_status += f" · 🔔 {overdue} просроч."
            elif active_timers:
                light_status += f" · ⏱ {active_timers} тайм."
        rows.append(("💡 Свет", light_status))

        blinds_list = devices.controllable("blinds")
        if blinds_list:
            open_blinds = [
                n for n, e in blinds_list
                if str(app.get_state(e)).lower() in ("open", "opening")
            ]
            blind_status = (
                f"☀️ {len(open_blinds)} / {len(blinds_list)} откр"
                if open_blinds else f"🌙 Закрыты (0 / {len(blinds_list)})"
            )
            rows.append(("🪟 Шторы", blind_status))

        sensor_items = [
            d for d in devices.by_type("climate")
            if not (isinstance(d.get("entity"), str) and str(d["entity"]).startswith("climate."))
        ]
        temps, hums = [], []
        for s in sensor_items:
            _name, t_val, h_val, _fb = _extract_climate_sensor(app, s)
            t_num = _to_float(t_val)
            h_num = _to_float(h_val)
            if t_num is not None:
                temps.append(t_num)
            if h_num is not None:
                hums.append(h_num)

        climate_parts = []
        if temps:
            climate_parts.append(f"🌡 {sum(temps) / len(temps):.1f}°C")
        if hums:
            climate_parts.append(f"💧 {sum(hums) / len(hums):.0f}%")
        if ac_device and ac_device.get("entity"):
            ac_state = app.get_state(ac_device["entity"])
            if ac_state is not None:
                ac_on = str(ac_state).lower() not in ("off", "unavailable", "unknown")
                climate_parts.append("❄️ Кондей вкл" if ac_on else "⚫ Кондей выкл")
        if climate_parts:
            rows.append(("🌡 Климат", " · ".join(climate_parts)))

    if flight_monitor is not None and hasattr(flight_monitor, "status_summary"):
        summary = flight_monitor.status_summary() or {}
        results = summary.get("last_results") or []
        if results:
            cheapest = min(results, key=lambda r: r.get("price", float("inf")))
            price = cheapest.get("price", "?")
            orig = cheapest.get("origin", "")
            dest = cheapest.get("destination", "")
            route = f" ({orig} → {dest})" if orig and dest else ""
            rows.append(("✈️ Билеты", f"💰 от {price} ₽{route}"))
        elif summary.get("enabled"):
            origs = "/".join(summary.get("origins") or [])
            dests = "/".join(summary.get("destinations") or [])
            check_t = summary.get("check_time", "")
            rows.append(("✈️ Билеты", f"🟢 {origs} → {dests} в {check_t}"))
        else:
            rows.append(("✈️ Билеты", "⏸ Мониторинг на паузе"))

    return rows


# ───────────── Главное меню ─────────────

def render_main_menu(categories, ac_device=None, app=None,
                     light_monitor=None, flight_monitor=None, banner_html=None):
    """Rich HTML для главного меню — живая KPI-карточка и 2-колоночная навигация."""
    lines = ["<h3>🏠 Умный дом · Панель управления</h3>"]

    if banner_html:
        lines.append(f"<blockquote>{banner_html}</blockquote>")

    status_rows = _build_home_status_rows(
        app=app,
        ac_device=ac_device,
        light_monitor=light_monitor,
        flight_monitor=flight_monitor,
    )
    if status_rows:
        lines.append('<table bordered compact>')
        lines.append("<tr><th>Раздел</th><th>Состояние</th></tr>")
        for label, value in status_rows:
            lines.append(
                f"<tr><td><b>{escape(label)}</b></td><td>{escape(str(value))}</td></tr>"
            )
        lines.append("</table>")

    lights_on = (
        app is not None
        and any(app.get_state(e) == "on" for _n, e in devices.controllable("lights"))
    )
    ac_on = (
        app is not None
        and ac_device is not None
        and str(app.get_state(ac_device["entity"])).lower() not in ("none", "off", "unavailable", "unknown")
    )

    nav_buttons = []
    for category, data in categories.items():
        label = data.get("button_label")
        if not label:
            continue
        style = "success" if (category == "lights" and lights_on) else None
        nav_buttons.append(_btn(label, f"/menu:{category}", style=style))

    if ac_device:
        nav_buttons.append(
            _btn("❄️ Кондей", f"/menu:ac:{ac_device['entity']}",
                 style="success" if ac_on else None)
        )
    nav_buttons.append(_btn("⏱ Таймеры", "/menu:timers"))
    nav_buttons.append(_btn("✈️ Билеты", "/menu:flights", style="primary"))

    lines.extend(_paired_btn_rows(nav_buttons, align="center"))
    lines.append(_btn_row([
        _btn("🌙 Ночной режим", "/night_mode", style="danger"),
    ], align="center"))

    return "\n".join(lines)


# ───────────── Меню освещения / штор / устройств ─────────────

def render_device_menu(app, title, category, device_list):
    """
    Rich HTML для меню управляемых устройств.
    Содержит сводную карточку активных приборов и 2-колоночную сетку кнопок.
    """
    clean_title = title.replace("*", "").strip()
    lines = [f"<h3>{escape(clean_title)}</h3>"]

    if not device_list:
        lines.append("<p>Нет устройств</p>")
        lines.append(_btn_row([_btn("⬅️ Назад", "/back")], align="center"))
        return "\n".join(lines)

    active_labels = []
    toggle_buttons = []

    for name, entity in device_list:
        state = app.get_state(entity)
        is_climate = entity.startswith("climate.")
        is_active = (
            str(state).lower() not in ("none", "off", "unavailable", "unknown")
            if is_climate else state == "on"
        )
        icon = "🟢" if is_active else "⚫"

        if is_climate:
            toggle_buttons.append(
                _btn(f"{icon} {name}", f"/menu:ac:{entity}",
                     style="success" if is_active else None)
            )
            if is_active:
                active_labels.append(name)
        else:
            mins = _device_minutes_on(app, entity, state)
            if is_active and mins is not None:
                btn_label = f"{icon} {name} · {mins}м"
                active_labels.append(f"{name} ({mins}м)")
            else:
                btn_label = f"{icon} {name}"
                if is_active:
                    active_labels.append(name)
            toggle_buttons.append(
                _btn(btn_label, f"/toggle:{entity}",
                     style="success" if is_active else None)
            )

    total = len(device_list)
    active_count = len(active_labels)
    lines.append('<table bordered compact>')
    lines.append(
        f"<tr><td><b>Активно</b></td>"
        f"<td>{'🟢' if active_count else '⚫'} {active_count} из {total}</td></tr>"
    )
    if active_labels:
        lines.append(
            f"<tr><td><b>Работают сейчас</b></td>"
            f"<td>{escape(', '.join(active_labels))}</td></tr>"
        )
    lines.append("</table>")

    lines.extend(_paired_btn_rows(toggle_buttons, align="center"))

    nav_btns = [_btn("⬅️ Назад", "/back")]
    if category == "lights":
        nav_btns.insert(0, _btn("💤 Выключить все", "/lights_off", "danger"))
    lines.append(_btn_row(nav_btns, align="center"))
    return "\n".join(lines)


# ───────────── Меню климата (устройства + датчики) ─────────────

def render_climate_menu(app, title, device_list, sensor_items):
    """Rich HTML для климатического меню: быстрый доступ к приборам и 4-колоночная таблица датчиков."""
    clean_title = title.replace("*", "").strip()
    lines = [f"<h3>{escape(clean_title)}</h3>"]

    if device_list:
        device_btns = []
        for name, entity in device_list:
            state = app.get_state(entity)
            if entity.startswith("climate."):
                is_on = str(state).lower() not in ("none", "off", "unavailable", "unknown")
                icon = "❄️" if is_on else "⚫"
                style = "primary" if is_on else None
                device_btns.append(_btn(f"{icon} {name}", f"/menu:ac:{entity}", style=style))
            else:
                is_on = state == "on"
                icon = _device_icon(state)
                style = "success" if is_on else None
                device_btns.append(_btn(f"{icon} {name}", f"/toggle:{entity}", style=style))
        lines.extend(_paired_btn_rows(device_btns, align="center"))

    if sensor_items:
        lines.append("<h4>🌡️ Датчики помещений</h4>")
        lines.append('<table bordered striped compact>')
        lines.append(
            "<tr><th>Помещение</th><th>🌡 Темп</th><th>💧 Влажность</th><th>Статус</th></tr>"
        )

        for sensor in sensor_items:
            clean_name, temp_val, hum_val, fallback_val = _extract_climate_sensor(app, sensor)
            temp_str = (
                f"{escape(str(temp_val))}°C"
                if temp_val is not None
                else (escape(fallback_val) if fallback_val else "—")
            )
            hum_str = f"{escape(str(hum_val))}%" if hum_val is not None else "—"
            badge = _climate_comfort_badge(temp_val, hum_val)
            lines.append(
                f"<tr><td><b>{escape(clean_name)}</b></td>"
                f"<td align=\"center\">{temp_str}</td>"
                f"<td align=\"center\">{hum_str}</td>"
                f"<td align=\"center\">{escape(badge)}</td></tr>"
            )

        lines.append("</table>")
    elif not device_list:
        lines.append("<p>Нет устройств и датчиков климата</p>")

    lines.append(_btn_row([_btn("⬅️ Назад", "/back")], align="center"))
    return "\n".join(lines)


# ───────────── Погода ─────────────

def render_weather_menu(app, title, device_list):
    """Rich HTML для погодного меню со сводкой и таблицей показателей."""
    clean_title = title.replace("*", "").replace("\n\n", "\n").strip()
    lines = [f"<h3>{escape(clean_title)}</h3>"]

    if not device_list:
        lines.append("<p>Нет данных о погоде</p>")
        lines.append(_btn_row([_btn("⬅️ Назад", "/back")], align="center"))
        return "\n".join(lines)

    for _name, entity in device_list:
        if entity.lower().startswith("weather."):
            state = app.get_state(entity)
            if state is not None:
                summary = _sensor_value(app, _name, entity, state)
                lines.append(f"<blockquote><b>Сейчас:</b> {escape(summary)}</blockquote>")
            break

    lines.append('<table bordered striped compact>')
    lines.append("<tr><th>Показатель</th><th>Значение</th></tr>")
    for name, entity in device_list:
        state = app.get_state(entity)
        value = _sensor_value(app, name, entity, state)
        lines.append(
            f"<tr><td><b>{escape(name)}</b></td>"
            f"<td align=\"center\">{escape(value)}</td></tr>"
        )
    lines.append("</table>")

    lines.append(_btn_row([_btn("⬅️ Назад", "/back")], align="center"))
    return "\n".join(lines)


def _sensor_value(app, name, entity, state):
    """Форматированное значение сенсора."""
    if state is None:
        return "нет данных"

    entity_lower = entity.lower()

    if entity_lower.startswith("weather."):
        condition = WEATHER_TRANSLATIONS.get(str(state).lower(), str(state))
        temp = app.get_state(entity, attribute="temperature")
        humidity = app.get_state(entity, attribute="humidity")
        parts = [condition]
        if temp is not None:
            parts.append(f"🌡️ {temp}°C")
        if humidity is not None:
            parts.append(f"💧 {humidity}%")
        return ", ".join(parts)

    elif "moon" in entity_lower:
        return MOON_PHASES.get(str(state).lower(), str(state))

    elif "sun_" in entity_lower or "rising" in entity_lower or "setting" in entity_lower:
        try:
            dt = datetime.fromisoformat(str(state))
            local_dt = dt.astimezone()
            return local_dt.strftime("%H:%M")
        except Exception:
            return str(state)

    return str(state)


# ───────────── Кондиционер ─────────────

def render_ac_menu(name, state, current_temp, target_temp, fan_mode,
                   entity_id, breather_state=None, breather_mode=None,
                   last_mode=None, sub_menu=None):
    """Rich HTML для пульта кондиционера."""
    is_on = str(state).lower() != "off"

    if is_on:
        mode_text = AC_MODES.get(str(state).lower(), str(state))
        status_icon = "🟢"
    else:
        active_mode = last_mode if last_mode and last_mode != "off" else "cool"
        mode_text = AC_MODES.get(active_mode, AC_MODES["cool"])
        status_icon = "🔴"

    fan_text = FAN_MODES.get(str(fan_mode).lower(), str(fan_mode)) if fan_mode else "—"

    lines = [f"<h3>⚙️ {escape(name)}</h3>"]
    lines.append('<table bordered compact>')
    lines.append("<tr><th>Параметр</th><th>Значение</th></tr>")
    lines.append(
        f"<tr><td><b>Состояние</b></td>"
        f"<td align=\"center\">{status_icon} {escape(mode_text)}</td></tr>"
    )
    if current_temp is not None:
        lines.append(
            f"<tr><td><b>В комнате</b></td>"
            f"<td align=\"center\">🌡 {escape(str(current_temp))}°C</td></tr>"
        )
    if target_temp is not None:
        lines.append(
            f"<tr><td><b>Цель</b></td>"
            f"<td align=\"center\">🎯 {escape(str(target_temp))}°C</td></tr>"
        )
    lines.append(
        f"<tr><td><b>Вентилятор</b></td>"
        f"<td align=\"center\">💨 {escape(fan_text)}</td></tr>"
    )
    if breather_state is not None:
        br_on = breather_state == "on"
        br_mode = str(breather_mode).lower() if breather_mode else ""
        br_speed = FAN_MODES.get(br_mode, br_mode) if br_mode else ""
        br_label = f"{'🟢 Вкл' if br_on else '⚫ Выкл'} {br_speed}".strip()
        lines.append(
            f"<tr><td><b>Бризер</b></td>"
            f"<td align=\"center\">{escape(br_label)}</td></tr>"
        )
    lines.append("</table>")

    if sub_menu == "modes":
        lines.append("<h4>Выбери режим:</h4>")
        lines.append(_btn_row([
            _btn("❄️ Охлаждение", f"/ac:mode:{entity_id}:cool",
                 "success" if str(state).lower() == "cool" else None),
            _btn("☀️ Обогрев", f"/ac:mode:{entity_id}:heat",
                 "success" if str(state).lower() == "heat" else None),
        ], align="center"))
        lines.append(_btn_row([
            _btn("💧 Осушение", f"/ac:mode:{entity_id}:dry",
                 "success" if str(state).lower() == "dry" else None),
            _btn("💨 Вентилятор", f"/ac:mode:{entity_id}:fan_only",
                 "success" if str(state).lower() == "fan_only" else None),
            _btn("🤖 Авто", f"/ac:mode:{entity_id}:auto",
                 "success" if str(state).lower() == "auto" else None),
        ], align="center"))
        lines.append(_btn_row([
            _btn("⬅️ Назад к кондиционеру", f"/menu:ac:{entity_id}"),
            _btn("🏠 Главная", "/back"),
        ], align="center"))
        return "\n".join(lines)

    if sub_menu == "breather":
        breather_on = breather_state == "on"
        br_mode = str(breather_mode).lower() if breather_mode else ""
        lines.append("<h4>🍃 Управление бризером</h4>")
        lines.append(_btn_row([
            _btn("🍃 Вкл", f"/ac:breather:{entity_id}:on", "success" if breather_on else None),
            _btn("🛑 Выкл", f"/ac:breather:{entity_id}:off", "danger" if not breather_on else None),
            _btn("🍃 Авт", f"/ac:breather:{entity_id}:auto"),
        ], align="center"))
        lines.append(_btn_row([
            _btn("🍃 1 (Слаб)", f"/ac:breather:{entity_id}:level1",
                 "primary" if br_mode == "level1" else None),
            _btn("🍃 3 (Средн)", f"/ac:breather:{entity_id}:level3",
                 "primary" if br_mode == "level3" else None),
            _btn("🍃 5 (Сильн)", f"/ac:breather:{entity_id}:level5",
                 "primary" if br_mode == "level5" else None),
        ], align="center"))
        lines.append(_btn_row([
            _btn("⬅️ Назад к кондиционеру", f"/menu:ac:{entity_id}"),
            _btn("🏠 Главная", "/back"),
        ], align="center"))
        return "\n".join(lines)

    # Основной пульт
    if target_temp is not None:
        lines.append(_btn_row([
            _btn("🔽 -1°", f"/ac:temp:{entity_id}:down"),
            _btn_disabled(f"🎯 {target_temp}°C"),
            _btn("🔼 +1°", f"/ac:temp:{entity_id}:up"),
        ], align="center"))

    if is_on:
        power_btn = _btn("🛑 Выключить", f"/ac:toggle:{entity_id}:off", "danger")
    else:
        power_btn = _btn("🟢 Включить", f"/ac:toggle:{entity_id}:on", "success")

    lines.append(_btn_row([
        _btn("⚙️ Режимы ▸", f"/menu:ac_modes:{entity_id}", "primary"),
        power_btn,
    ], align="center"))

    lines.append("<h4>💨 Скорость вентилятора</h4>")
    lines.append(_btn_row([
        _btn("💨 Авт", f"/ac:fan:{entity_id}:auto",
             "primary" if str(fan_mode).lower() == "auto" else None),
        _btn("💨 Слаб", f"/ac:fan:{entity_id}:level1",
             "primary" if str(fan_mode).lower() == "level1" else None),
        _btn("💨 Ср", f"/ac:fan:{entity_id}:level4",
             "primary" if str(fan_mode).lower() == "level4" else None),
        _btn("💨 Сильн", f"/ac:fan:{entity_id}:level7",
             "primary" if str(fan_mode).lower() == "level7" else None),
    ], align="center"))

    lines.append(_btn_row([
        _btn("🍃 Бризер ▸", f"/menu:ac_breather:{entity_id}",
             "primary" if breather_state == "on" else None),
    ], align="center"))

    lines.append(_btn_row([
        _btn("⬅️ Назад в Климат", "/menu:climate"),
        _btn("🏠 Главная", "/back"),
    ], align="center"))

    return "\n".join(lines)


# ───────────── Таймеры ─────────────

def _timer_value_text(minutes, is_custom):
    if not minutes:
        return "выключен"
    return f"{minutes} мин{' ✏️' if is_custom else ''}"


def render_timers_menu(overview):
    """Rich HTML для списка таймеров света: таблица + 2-колоночная сетка комнат."""
    lines = [
        "<h3>⏱ Таймеры света</h3>",
        "<blockquote>Уведомление придёт, если свет горит дольше заданного лимита.</blockquote>",
    ]

    if not overview:
        lines.append("<p>Нет настроенных светильников.</p>")
        lines.append(_btn_row([_btn("⬅️ Назад", "/back")], align="center"))
        return "\n".join(lines)

    lines.append('<table bordered striped compact>')
    lines.append("<tr><th>Комната</th><th>Свет</th><th>Таймер</th></tr>")
    room_buttons = []
    for name, entity, minutes, is_on, is_custom in overview:
        icon = "🟢" if is_on else "⚫"
        light_cell = "🟢 горит" if is_on else "⚫ выкл"
        timer_text = _timer_value_text(minutes, is_custom)
        lines.append(
            f"<tr><td><b>{escape(name)}</b></td>"
            f"<td align=\"center\">{light_cell}</td>"
            f"<td align=\"center\">{escape(timer_text)}</td></tr>"
        )

        short_timer = f"{minutes}м" if minutes else "выкл"
        token = devices.entity_token(entity)
        room_buttons.append(
            _btn(
                f"{icon} {name} · {short_timer}",
                f"/timer:open:{token}",
                style="success" if is_on else None,
            )
        )
    lines.append("</table>")

    lines.extend(_paired_btn_rows(room_buttons, align="center"))
    lines.append(_btn_row([_btn("⬅️ Назад", "/back")], align="center"))
    return "\n".join(lines)


def render_timer_edit_menu(name, entity, minutes, default_minutes, is_on):
    """Rich HTML для экрана настройки таймера одной комнаты."""
    token = devices.entity_token(entity)

    lines = [f"<h3>⏱ Таймер: {escape(name)}</h3>"]

    current_val = "выключен" if not minutes else f"{minutes} мин"
    default_val = "не задан" if not default_minutes else f"{default_minutes} мин"
    light_status = "🟢 горит" if is_on else "⚫ выключен"
    limits = f"{TIMER_CONFIG['min_minutes']}–{TIMER_CONFIG['max_minutes']} мин"

    lines.append('<table bordered compact>')
    lines.append("<tr><th>Параметр</th><th>Значение</th></tr>")
    lines.append(
        f"<tr><td><b>Свет сейчас</b></td><td align=\"center\">{light_status}</td></tr>"
    )
    lines.append(
        f"<tr><td><b>Текущий лимит</b></td><td align=\"center\"><b>{escape(current_val)}</b></td></tr>"
    )
    lines.append(
        f"<tr><td><b>По умолчанию</b></td><td align=\"center\">{escape(default_val)}</td></tr>"
    )
    lines.append(
        f"<tr><td><b>Диапазон</b></td><td align=\"center\">{escape(limits)}</td></tr>"
    )
    lines.append("</table>")

    step_btns = [
        _btn(f"{'➖' if step < 0 else '➕'} {abs(step)}", f"/timer:adjust:{token}:{step}")
        for step in TIMER_CONFIG["steps"]
    ]
    lines.append(_btn_row(step_btns, align="center"))

    preset_btns = [
        _btn(f"{value} мин", f"/timer:set:{token}:{value}",
             "primary" if minutes == value else None)
        for value in (10, 30, 60, 120)
    ]
    lines.append(_btn_row(preset_btns, align="center"))

    if minutes:
        toggle_btn = _btn("🔕 Отключить", f"/timer:set:{token}:0", "danger")
    else:
        toggle_btn = _btn("🔔 Включить", f"/timer:set:{token}:{default_minutes or 15}", "success")

    lines.append(_btn_row([
        toggle_btn,
        _btn("♻️ По умолчанию", f"/timer:reset:{token}"),
    ], align="center"))

    lines.append(_btn_row([
        _btn("⬅️ К таймерам", "/menu:timers"),
        _btn("🏠 Главная", "/back"),
    ], align="center"))

    return "\n".join(lines)


# ───────────── Уведомления о свете ─────────────

def render_light_notification_html(entities_with_minutes, callback_data, is_group=False):
    """Rich HTML карточка уведомления о долго горящем свете."""
    items = list(entities_with_minutes or [])
    group_mode = bool(is_group or len(items) > 1)

    if not group_mode and len(items) == 1:
        name, minutes = items[0]
        time_label = f"{minutes} мин" if minutes is not None else "дольше лимита"
        lines = [
            "<h3>💡 Напоминание о свете</h3>",
            f"<blockquote>Свет в помещении <b>{escape(str(name))}</b> горит уже <b>{escape(time_label)}</b>.</blockquote>",
            '<table bordered compact>',
            "<tr><th>Комната</th><th>Время</th><th>Статус</th></tr>",
            (
                f"<tr><td><b>{escape(str(name))}</b></td>"
                f"<td align=\"center\">⏱ {escape(time_label)}</td>"
                f"<td align=\"center\">🟡 Вкл</td></tr>"
            ),
            "</table>",
            _btn_row([_btn("💤 Выключить свет", callback_data, style="danger")], align="center"),
        ]
        return "\n".join(lines)

    lines = [
        f"<h3>💡 Долго горит свет ({len(items)} комн.)</h3>",
        "<blockquote>Сразу в нескольких комнатах превышено время работы освещения.</blockquote>",
        '<table bordered striped compact>',
        "<tr><th>Комната</th><th>Горит</th><th>Статус</th></tr>",
    ]
    for name, minutes in items:
        time_label = f"⏱ {minutes} мин" if minutes is not None else "⏱ лимит"
        lines.append(
            f"<tr><td><b>{escape(str(name))}</b></td>"
            f"<td align=\"center\">{escape(time_label)}</td>"
            f"<td align=\"center\">🟡 Вкл</td></tr>"
        )
    lines.append("</table>")
    lines.append(_btn_row([_btn("💤 Выключить всё", callback_data, style="danger")], align="center"))
    return "\n".join(lines)


# ───────────── Авиабилеты (Flight Finder) ─────────────

def _render_flights_results_table(results, default_dest="SGN"):
    """Строит нативную HTML-таблицу найденных авиабилетов со ссылками на Aviasales и Trip.com."""
    if not results:
        return ""
    lines = [
        '<table bordered striped compact>',
        (
            "<tr>"
            "<th>№</th>"
            "<th>Цена</th>"
            "<th>Рейс</th>"
            "<th>А/к</th>"
            "<th>Туда</th>"
            "<th>Обратно</th>"
            "<th>Дн.</th>"
            "<th>Пер.</th>"
            "<th>В пути</th>"
            "<th>Купить</th>"
            "</tr>"
        ),
    ]
    for idx, r in enumerate(results, start=1):
        r_price = f"{int(r['price']):,} ₽".replace(",", " ")
        r_dest = r.get("destination", default_dest)
        route_cell = f"{escape(str(r['origin']))} → {escape(str(r_dest))}"
        airline_raw = escape(str(r.get("airline") or "—"))
        airline_cell = f"🧩 {airline_raw}" if r.get("split_ticket") else airline_raw
        dep_cell = escape(str(r.get("depart", ""))[:16])
        is_ow = bool(r.get("one_way")) or not r.get("return")
        ret_cell = "—" if is_ow else escape(str(r.get("return", ""))[:16])
        stay_cell = "—" if is_ow else f"{r['stay_days']}"
        tr_cell = f"{r['transfers_to']}" if is_ow else f"{r['transfers_to']}/{r['transfers_back']}"
        hrs_cell = f"{r['hours_to']}ч" if is_ow else f"{r['hours_to']}/{r['hours_back']}ч"

        buy_links = []
        if r.get("link"):
            buy_links.append(f'<a href="{escape(r["link"])}">Aviasales</a>')
        if r.get("trip_link"):
            buy_links.append(f'<a href="{escape(r["trip_link"])}">Trip.com</a>')
        buy_cell = " · ".join(buy_links) if buy_links else "—"

        lines.append(
            f"<tr>"
            f'<td align="center">{idx}</td>'
            f"<td><b>{r_price}</b></td>"
            f"<td>{route_cell}</td>"
            f'<td align="center">{airline_cell}</td>'
            f"<td>{dep_cell}</td>"
            f"<td>{ret_cell}</td>"
            f'<td align="center">{stay_cell}</td>'
            f'<td align="center">{tr_cell}</td>'
            f'<td align="center">{hrs_cell}</td>'
            f"<td>{buy_cell}</td>"
            f"</tr>"
        )
    lines.append("</table>")
    return "\n".join(lines)


def render_flights_report_html(summary):
    """Rich HTML таблица для ежедневного или ручного отчёта о найденных авиабилетах."""
    origins_str = ", ".join(summary["origins"])
    dests = summary.get("destinations") or [summary["destination"]]
    dests_str = ", ".join(dests)
    dest_label = summary.get("destination_label", dests_str)
    price_fmt = f"{summary['max_price']:,}".replace(",", " ")

    is_one_way = bool(summary.get("one_way", False))
    trip_mode_str = "➡️ Только в одну сторону" if is_one_way else f"🔄 Туда-обратно ({summary['stay_min_days']}–{summary['stay_max_days']} дн.)"

    lines = [
        f"<h3>✈️ Отчёт по билетам: {escape(origins_str)} → {escape(dest_label)}</h3>",
        '<table bordered compact>',
        f"<tr><td><b>Вылет туда</b></td><td>{escape(summary['depart_from'])} — {escape(summary['depart_to'])}</td></tr>",
        f"<tr><td><b>Формат</b></td><td>{trip_mode_str}</td></tr>",
        f"<tr><td><b>Бюджет</b></td><td>до {price_fmt} ₽ (пересадок ≤ {summary['max_transfers']}, в пути ≤ {summary.get('max_duration_hours', 24)} ч)</td></tr>",
        "</table>",
    ]

    if summary.get("last_error"):
        lines.append(f"<blockquote>⚠️ <b>Ошибка поиска:</b> {escape(str(summary['last_error']))}</blockquote>")

    results = summary.get("last_results") or []
    if not results and not summary.get("last_error"):
        lines.append("<p>😔 <b>Под заданные условия билетов не найдено.</b></p>")
    elif results:
        lines.append(
            f"<p>Найдено вариантов: <b>{summary['last_total']}</b> "
            f"(лучшие {len(results)}):</p>"
        )
        lines.append(_render_flights_results_table(results, default_dest=dests[0]))

    lines.append(_btn_row([
        _btn("⚙️ Настроить поиск", "/flights:open_menu", "primary"),
        _btn("🗑 Скрыть отчёт", "/flights:dismiss", "danger"),
    ], align="center"))
    return "\n".join(lines)


def _render_deals_table(deals):
    """Строит нативную HTML-таблицу скидок, акций и новостей о распродажах."""
    if not deals:
        return ""
    lines = [
        '<table bordered striped compact>',
        "<tr><th>Источник</th><th>Скидка / Акция</th><th>Цена</th><th>Ссылка</th></tr>",
    ]
    for d in deals:
        src = escape(str(d.get("source") or "Скидка"))
        badge = "🎯 " if d.get("matches_route") else ""
        text = escape(str(d.get("summary") or d.get("title") or "—"))
        promo = str(d.get("promo_code") or "").strip()
        promo_html = f" · <code>{escape(promo)}</code>" if promo else ""
        price = d.get("price")
        price_cell = f"<b>{int(price):,} ₽</b>".replace(",", " ") if isinstance(price, (int, float)) and price > 0 else "—"
        link = str(d.get("link") or "").strip()
        link_cell = f'<a href="{escape(link)}">Открыть</a>' if link else "—"
        lines.append(
            f"<tr>"
            f"<td>{src}</td>"
            f"<td>{badge}{text}{promo_html}</td>"
            f'<td align="center">{price_cell}</td>'
            f'<td align="center">{link_cell}</td>'
            f"</tr>"
        )
    lines.append("</table>")
    return "\n".join(lines)


def render_flight_price_drop_html(summary, drop_highlights):
    """Rich HTML уведомление при падении цены или появлении новых билетов в почасовом режиме."""
    origins_str = ", ".join(summary["origins"])
    dests = summary.get("destinations") or [summary["destination"]]
    dest_label = summary.get("destination_label", ", ".join(dests))

    quote_lines = [f"<b>{escape(str(h))}</b>" for h in (drop_highlights or [])]
    if summary.get("last_ai_verdict"):
        quote_lines.append(escape(str(summary["last_ai_verdict"])))

    lines = [
        f"<h3>📉 Умный алерт: {escape(origins_str)} → {escape(dest_label)}</h3>",
        f"<blockquote>{'<br/>'.join(quote_lines)}</blockquote>" if quote_lines else "",
    ]
    lines = [ln for ln in lines if ln]

    results = summary.get("last_results") or []
    if results:
        lines.append(_render_flights_results_table(results, default_dest=dests[0]))

    lines.append(_btn_row([
        _btn("⚙️ Открыть билеты", "/flights:open_menu", "primary"),
        _btn("🗑 Скрыть", "/flights:dismiss", "danger"),
    ], align="center"))
    return "\n".join(lines)


def render_deals_alert_html(deals, digest="", provider_label="", route_label=""):
    """Rich HTML уведомление со свежими скидками, распродажами и дайджестом ИИ."""
    header_suffix = f": {escape(str(route_label))}" if route_label else ""
    lines = [f"<h3>🔥 Скидки и акции на авиабилеты{header_suffix}</h3>"]

    quote_parts = []
    if digest:
        quote_parts.append(escape(str(digest)))
    if provider_label:
        quote_parts.append(f"<i>{escape(str(provider_label))}</i>")
    if quote_parts:
        lines.append(f"<blockquote>{' · '.join(quote_parts)}</blockquote>")

    if deals:
        lines.append(_render_deals_table(deals))
    else:
        lines.append("<p>Подходящих свежих скидок сейчас не найдено.</p>")

    lines.append(_btn_row([
        _btn("🔥 Все скидки", "/flights:open_deals", "primary"),
        _btn("🗑 Скрыть", "/flights:dismiss", "danger"),
    ], align="center"))
    return "\n".join(lines)


def _format_schedule_status(summary):
    enabled = summary.get("enabled", True)
    check_time = summary.get("check_time", "10:00")
    mode = summary.get("check_mode", "daily")
    interval = int(summary.get("check_interval_hours", 1))
    if not enabled:
        return "🔴 Выключен"
    if mode == "hourly_smart":
        return f"⚡ Каждые {interval} ч (умно) + сводка в {escape(str(check_time))}"
    if mode == "hourly_always":
        return f"🔔 Каждые {interval} ч (всегда)"
    return f"🟢 Раз в день в {escape(str(check_time))}"


def render_flights_menu(summary, sub_menu=None):
    """Rich HTML для меню поиска авиабилетов (основной экран, города, даты и скидки/акции)."""
    origins = summary["origins"]
    origins_str = ", ".join(origins)
    dests = summary.get("destinations") or [summary["destination"]]
    dests_str = ", ".join(dests)
    dest_label = summary.get("destination_label", dests_str)
    enabled = summary["enabled"]
    check_time = summary["check_time"]
    check_mode = summary.get("check_mode", "daily")
    check_interval = int(summary.get("check_interval_hours", 1))
    max_price = summary["max_price"]
    price_fmt = f"{max_price:,}".replace(",", " ")
    is_one_way = bool(summary.get("one_way", False))
    trip_badge = "➡️ только туда" if is_one_way else f"🔄 туда-обратно, {summary['stay_min_days']}–{summary['stay_max_days']} дн."
    schedule_status = _format_schedule_status(summary)

    deals_enabled = bool(summary.get("deals_enabled", True))
    deals_items = summary.get("deals_items") or []
    deals_matched = int(summary.get("deals_matched_count", 0))
    llm_label = summary.get("llm_provider_label") or "🧠 Автоанализ"
    deals_badge = (
        f"🟢 Вкл ({len(deals_items)} акц., 🎯 {deals_matched})"
        if deals_enabled else "🔴 Выкл"
    )

    lines = [
        f"<h3>✈️ Авиабилеты: {escape(origins_str)} → {escape(dests_str)}</h3>",
        '<table bordered compact>',
        f"<tr><td><b>🛫 Откуда</b></td><td>{escape(', '.join(summary.get('origins_labels', origins)))}</td></tr>",
        f"<tr><td><b>🛬 Куда</b></td><td>{escape(dest_label)}</td></tr>",
        (
            f"<tr><td><b>📅 Вылет туда</b></td>"
            f"<td>{escape(summary['depart_from'])} — {escape(summary['depart_to'])} "
            f"({trip_badge})</td></tr>"
        ),
        (
            f"<tr><td><b>💰 Фильтры</b></td>"
            f"<td>до {price_fmt} ₽ · пересадок ≤ {summary['max_transfers']} · "
            f"в пути ≤ {summary['max_duration_hours']} ч</td></tr>"
        ),
        f"<tr><td><b>⏰ Автопоиск</b></td><td>{schedule_status}</td></tr>",
        f"<tr><td><b>🔥 Скидки / ИИ</b></td><td>{deals_badge} · {escape(str(llm_label))}</td></tr>",
        "</table>",
    ]

    def _render_in_message_airport_selector(mode, selected_codes, groups_dict, all_options):
        """
        Рендерит встроенный прямо в сообщение поиск аэропортов (результаты из БД Aviasales,
        раскрывающиеся на клиенте <details>-аккордеоны по странам/регионам и экранную мини-клавиатуру).
        """
        toggle_cmd = "origin" if mode == "orig" else "dest"
        sec = []

        # 1. Быстрые кнопки поиска + результаты из живой БД Aviasales
        search_res = summary.get("place_search_results") or []
        search_q = summary.get("place_search_query") or ""
        if search_res:
            sec.append("<details open>")
            sec.append(
                f"<summary>🔎 <b>Найдено в БД Aviasales по запросу «{escape(search_q)}» ({len(search_res)})</b></summary>"
            )
            for i in range(0, len(search_res), 2):
                pair = search_res[i:i + 2]
                row_btns = []
                for item in pair:
                    code = item["code"]
                    label = item.get("label") or item.get("name") or code
                    active = code in selected_codes
                    icon = "🟢" if active else "➕"
                    style = "success" if active else "primary"
                    row_btns.append(_btn(f"{icon} {label} ({code})", f"/flights:{toggle_cmd}:{code}", style))
                sec.append(_btn_row(row_btns, align="center"))
            sec.append("</details>")

        # 2. Встроенная прямо в сообщение экранная клавиатура (по образцу HTMLBubbles)
        kb_open = " open" if search_q else ""
        q_display = search_q if search_q else "пусто — нажимайте буквы"
        sec.append(f"<details{kb_open}>")
        sec.append(
            f"<summary>⌨️ <b>Ввести название буквами прямо в сообщении</b>"
            f"{f' («{escape(search_q)}»)' if search_q else ''}</summary>"
        )
        sec.append(_btn_row([
            _btn_disabled(f"🔎 {q_display}"),
            _btn("⌫", f"/flights:kbs:{mode}"),
            _btn("✖ Сброс", f"/flights:kclr:{mode}", "danger" if search_q else None),
        ], align="center"))
        kb_rows = [
            ["А", "Б", "В", "Г", "Д", "Е", "Ж", "З"],
            ["И", "Й", "К", "Л", "М", "Н", "О", "П"],
            ["Р", "С", "Т", "У", "Ф", "Х", "Ц", "Ч"],
            ["Ш", "Щ", "Э", "Ю", "Я", "-"],
        ]
        for row_chars in kb_rows:
            sec.append(_btn_row([
                _btn(ch, f"/flights:kch:{mode}:{ch}") for ch in row_chars
            ], align="center"))
        sec.append("</details>")

        # 3. Мгновенно раскрывающиеся прямо в сообщении аккордеоны стран и регионов (<details>)
        seen_codes = set()
        for group_title, airports in groups_dict.items():
            seen_codes.update(airports.keys())
            active_in_group = [c for c in airports if c in selected_codes]
            open_attr = " open" if active_in_group else ""
            badge = f" — выбрано: {', '.join(active_in_group)}" if active_in_group else ""
            sec.append(f"<details{open_attr}>")
            sec.append(f"<summary><b>{escape(group_title)}</b>{escape(badge)}</summary>")
            items = list(airports.items())
            for i in range(0, len(items), 2):
                pair = items[i:i + 2]
                row_btns = []
                for code, city_name in pair:
                    active = code in selected_codes
                    icon = "🟢" if active else "⚫"
                    style = "success" if active else None
                    row_btns.append(_btn(f"{icon} {city_name} ({code})", f"/flights:{toggle_cmd}:{code}", style))
                sec.append(_btn_row(row_btns, align="center"))
            sec.append("</details>")

        # Пользовательские аэропорты из поиска, не входящие в стандартные группы
        extra_items = [(c, n) for c, n in all_options.items() if c not in seen_codes]
        if extra_items:
            sec.append("<details open>")
            sec.append("<summary>⭐ <b>Добавленные из поиска аэропорты</b></summary>")
            for i in range(0, len(extra_items), 2):
                pair = extra_items[i:i + 2]
                row_btns = []
                for code, city_name in pair:
                    active = code in selected_codes
                    icon = "🟢" if active else "⚫"
                    style = "success" if active else None
                    row_btns.append(_btn(f"{icon} {city_name} ({code})", f"/flights:{toggle_cmd}:{code}", style))
                sec.append(_btn_row(row_btns, align="center"))
            sec.append("</details>")

        return sec

    # ─── Подменю выбора городов отправления ───
    if sub_menu == "origins":
        lines.append("<h4>🛫 Города отправления (можно выбрать несколько)</h4>")
        lines.append(
            "<p>💡 Нажмите на регион ниже, чтобы <b>мгновенно раскрыть список прямо в сообщении</b>, "
            "воспользуйтесь встроенной клавиатурой или просто напишите город/страну в чат:</p>"
        )
        lines.extend(_render_in_message_airport_selector(
            mode="orig",
            selected_codes=origins,
            groups_dict=summary.get("origin_groups", {}),
            all_options=summary.get("origin_options", {}),
        ))
        lines.append(_btn_row([
            _btn("⬅️ К билетам", "/menu:flights"),
            _btn("🏠 Главная", "/back"),
        ], align="center"))
        return "\n".join(lines)

    # ─── Подменю выбора пунктов назначения (мультивыбор 2 и более + поиск по БД) ───
    if sub_menu == "dest":
        lines.append("<h4>🛬 Пункты назначения (можно выбрать 2 и более)</h4>")
        lines.append(
            "<p>💡 Нажмите на любую страну ниже, чтобы <b>мгновенно раскрыть её аэропорты прямо в сообщении</b>, "
            "откройте встроенную клавиатуру букв или напишите страну/город в чат:</p>"
        )
        lines.extend(_render_in_message_airport_selector(
            mode="dest",
            selected_codes=dests,
            groups_dict=summary.get("destination_groups", {}),
            all_options=summary.get("destination_options", {}),
        ))
        lines.append(_btn_row([
            _btn("⬅️ К билетам", "/menu:flights"),
            _btn("🏠 Главная", "/back"),
        ], align="center"))
        return "\n".join(lines)

    # ─── Подменю выбора дат и длительности (встроенный интерактивный календарь) ───
    if sub_menu == "dates":
        import calendar
        from datetime import date as _date

        lines.append("<h4>✈️ Тип маршрута</h4>")
        lines.append(_btn_row([
            _btn("🔄 Туда-обратно", "/flights:one_way_dates:0", "primary" if not is_one_way else None),
            _btn("➡️ Только в одну сторону", "/flights:one_way_dates:1", "primary" if is_one_way else None),
        ], align="center"))

        dep_from_str = summary["depart_from"]
        dep_to_str = summary["depart_to"]
        d_from_obj = _date.fromisoformat(dep_from_str)
        cal_year = int(summary.get("cal_year") or d_from_obj.year)
        cal_month = int(summary.get("cal_month") or d_from_obj.month)
        pick_step = summary.get("cal_pick_step") or "from"

        month_names_ru = {
            1: "Январь", 2: "Февраль", 3: "Март", 4: "Апрель",
            5: "Май", 6: "Июнь", 7: "Июль", 8: "Август",
            9: "Сентябрь", 10: "Октябрь", 11: "Ноябрь", 12: "Декабрь",
        }
        month_title = f"{month_names_ru.get(cal_month, cal_month)} {cal_year}"

        lines.append(f"<h4>🗓 Календарь вылета: {escape(dep_from_str)} — {escape(dep_to_str)}</h4>")
        if pick_step == "to":
            lines.append(
                f"<p>🔵 Выбрано начало <b>{escape(dep_from_str)}</b>. "
                "Нажмите <b>вторую дату</b> для конца диапазона (или оставьте как есть для вылета ровно в этот день):</p>"
            )
        else:
            lines.append(
                "<p>🟢 Нажмите на <b>первую дату</b> вылета в календаре "
                "(1 клик — точная дата, 2 клика — диапазон «с … по …»):</p>"
            )

        # Шапка календаря: переключение месяца
        lines.append(_btn_row([
            _btn("◀️ Пред.", "/flights:cal_nav:-1"),
            _btn_disabled(f"🗓 {month_title}"),
            _btn("След. ▶️", "/flights:cal_nav:1"),
            _btn("Весь мес.", "/flights:cal_whole"),
        ], align="center"))

        # Заголовки дней недели
        lines.append(_btn_row([
            _btn_disabled(wd) for wd in ("Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс")
        ], align="center"))

        # Сетка дней месяца
        cal_matrix = calendar.Calendar(firstweekday=0).monthdayscalendar(cal_year, cal_month)
        for week in cal_matrix:
            week_btns = []
            for day_num in week:
                if day_num == 0:
                    week_btns.append(_btn_disabled("·"))
                else:
                    iso_d = f"{cal_year:04d}-{cal_month:02d}-{day_num:02d}"
                    if iso_d == dep_from_str and iso_d == dep_to_str:
                        style = "success"
                        lbl = f"[{day_num}]"
                    elif iso_d == dep_from_str:
                        style = "success"
                        lbl = f"[{day_num}▸"
                    elif iso_d == dep_to_str:
                        style = "success"
                        lbl = f"◂{day_num}]"
                    elif dep_from_str < iso_d < dep_to_str:
                        style = "primary"
                        lbl = f"{day_num}"
                    else:
                        style = None
                        lbl = f"{day_num}"
                    week_btns.append(_btn(lbl, f"/flights:cal_day:{iso_d}", style))
            lines.append(_btn_row(week_btns, align="center"))

        # Быстрые кнопки ширины окна от выбранной даты
        lines.append(_btn_row([
            _btn("Точно 1 дн", "/flights:span:0"),
            _btn("+3 дн", "/flights:span:3"),
            _btn("Окно 7д", "/flights:span:7"),
            _btn("Окно 14д", "/flights:span:14"),
            _btn("Окно 30д", "/flights:span:30"),
        ], align="center"))

        # Дополнительный спойлер для точного сдвига кнопками ±1/±7/±30 дней
        lines.append("<details>")
        lines.append("<summary>⚙️ <b>Точный сдвиг дат кнопками (±1, ±7, ±30 дн.)</b></summary>")
        lines.append(_btn_row([
            _btn("⏪ -30д", "/flights:from:-30"),
            _btn("◀️ -7д", "/flights:from:-7"),
            _btn("-1д", "/flights:from:-1"),
            _btn_disabled(summary["depart_from"]),
            _btn("+1д", "/flights:from:1"),
            _btn("▶️ +7д", "/flights:from:7"),
            _btn("⏩ +30д", "/flights:from:30"),
        ], align="center"))
        lines.append(_btn_row([
            _btn("◀️ -7д", "/flights:to:-7"),
            _btn("-1д", "/flights:to:-1"),
            _btn_disabled(summary["depart_to"]),
            _btn("+1д", "/flights:to:1"),
            _btn("▶️ +7д", "/flights:to:7"),
        ], align="center"))
        lines.append(_btn_row([
            _btn("⏪ -1 мес", "/flights:win:-30"),
            _btn("◀️ -7 дн", "/flights:win:-7"),
            _btn("▶️ +7 дн", "/flights:win:7"),
            _btn("⏩ +1 мес", "/flights:win:30"),
        ], align="center"))
        lines.append("</details>")

        if is_one_way:
            lines.append("<p>➡️ <i>Выбран поиск только в одну сторону — обратный вылет и длительность пребывания не учитываются.</i></p>")
        else:
            from datetime import timedelta as _td
            d_to_obj = _date.fromisoformat(dep_to_str)
            ret_from_str = (d_from_obj + _td(days=int(summary["stay_min_days"]))).isoformat()
            ret_to_str = (d_to_obj + _td(days=int(summary["stay_max_days"]))).isoformat()
            lines.append("<h4>🏝 Длительность поездки (дней)</h4>")
            lines.append(
                f"<p>🔙 Обратный вылет: <b>{escape(ret_from_str)} — {escape(ret_to_str)}</b></p>"
            )
            stay_label = f"{summary['stay_min_days']}–{summary['stay_max_days']} дн."
            lines.append(_btn_row([
                _btn("➖ 5д", "/flights:stay_shift:-5"),
                _btn("➖ 1д", "/flights:stay_shift:-1"),
                _btn_disabled(stay_label),
                _btn("➕ 1д", "/flights:stay_shift:1"),
                _btn("➕ 5д", "/flights:stay_shift:5"),
            ], align="center"))

            stay_presets = [
                ("7–10 дн", 7, 10),
                ("12–16 дн", 12, 16),
                ("20–25 дн", 20, 25),
                ("25–33 дн", 25, 33),
            ]
            lines.append(_btn_row([
                _btn(
                    label,
                    f"/flights:stay:{mn}:{mx}",
                    "primary" if (summary["stay_min_days"], summary["stay_max_days"]) == (mn, mx) else None,
                )
                for label, mn, mx in stay_presets
            ], align="center"))

        lines.append(_btn_row([
            _btn("⬅️ К билетам", "/menu:flights"),
            _btn("🏠 Главная", "/back"),
        ], align="center"))
        return "\n".join(lines)

    # ─── Подменю скидок, акций и новостей о распродажах ───
    if sub_menu == "deals":
        only_my = bool(summary.get("deals_only_my_routes", True))
        visible_deals = [
            d for d in deals_items
            if (not only_my or d.get("matches_route"))
        ]
        if only_my:
            lines.append(
                f"<h4>🔥 Скидки по направлению: {escape(dest_label)} "
                f"({escape(summary['depart_from'])} .. {escape(summary['depart_to'])})</h4>"
            )
        else:
            lines.append("<h4>🔥 Все горящие скидки и акции</h4>")

        if summary.get("is_checking_deals"):
            lines.append("<blockquote>⏳ <b>Проверяю распродажи, RSS и Telegram-каналы…</b></blockquote>")
        elif summary.get("deals_error"):
            lines.append(
                f"<blockquote>⚠️ <b>Ошибка сбора скидок:</b> {escape(str(summary['deals_error']))}</blockquote>"
            )
        elif summary.get("deals_last_digest"):
            checked_at = summary.get("deals_last_check") or "только что"
            lines.append(
                f"<blockquote><b>{escape(str(llm_label))}</b> ({escape(str(checked_at))}): "
                f"{escape(str(summary['deals_last_digest']))}</blockquote>"
            )

        if visible_deals:
            lines.append(_render_deals_table(visible_deals[:10]))
        elif not summary.get("is_checking_deals"):
            empty_hint = (
                "По выбранному направлению и датам пока нет свежих акций — переключите фильтр на «🌍 Все горящие скидки» или нажмите «🔄 Проверить скидки»."
                if only_my
                else "Нажмите «🔄 Проверить скидки» — бот соберёт акции с Aviasales, Vandrouki, TravelRadar и Telegram-каналов."
            )
            lines.append(f"<p>{empty_hint}</p>")

        lines.append("<details>")
        lines.append("<summary>📡 <b>Источники скидок и подключение нейросети</b></summary>")
        lines.append(
            "<p><b>Источники:</b> Travelpayouts Special Offers, Vandrouki RSS, TravelRadar RSS, "
            "Telegram-каналы <code>@vandroukiru</code>, <code>@samokatus</code>, <code>@aviasales</code>.</p>"
        )
        if summary.get("llm_configured"):
            lines.append(
                f"<p><b>Нейросеть активна:</b> {escape(str(llm_label))} — фильтрует рекламу, "
                "выделяет промокоды и оценивает выгодность цен.</p>"
            )
        else:
            lines.append(
                "<p><b>Нейросеть:</b> сейчас работает встроенный автоанализ. "
                "Для ИИ-анализа добавьте <code>LLM_CONFIG = {'api_key': '...'}</code> в <code>config.py</code> "
                "(подходит бесплатный ключ Google Gemini, OpenRouter или DeepSeek).</p>"
            )
        lines.append("</details>")

        scan_label = "⏳ Сканирую..." if summary.get("is_checking_deals") else "🔄 Проверить скидки"
        lines.append(_btn_row([
            _btn(scan_label, "/flights:deals_scan", "primary"),
            _btn("📤 Прислать подборку", "/flights:deals_report"),
        ], align="center"))

        filter_btn = _btn(
            "🎯 Маршрут и даты" if only_my else "🌍 Все горящие скидки",
            "/flights:deals_filter",
            "success" if only_my else None,
        )
        deals_toggle_btn = (
            _btn("🔕 Выкл алерты скидок", "/flights:deals_toggle", "danger")
            if deals_enabled
            else _btn("🔔 Вкл алерты скидок", "/flights:deals_toggle", "success")
        )
        lines.append(_btn_row([filter_btn, deals_toggle_btn], align="center"))
        lines.append(_btn_row([
            _btn("⬅️ К билетам", "/menu:flights"),
            _btn("🏠 Главная", "/back"),
        ], align="center"))
        return "\n".join(lines)

    # ─── Основной экран ───
    if not summary["has_token"]:
        lines.append(
            "<p>⚠️ <b>Токен не задан:</b> укажите <code>tp_token</code> в "
            "<code>FLIGHT_CONFIG</code> (<code>config.py</code>) или <code>TP_TOKEN</code>.</p>"
        )

    if summary["is_searching"]:
        lines.append("<p>⏳ <b>Идёт поиск билетов...</b></p>")
    elif summary["last_error"]:
        lines.append(f"<blockquote>⚠️ <b>Ошибка:</b> {escape(str(summary['last_error']))}</blockquote>")
    elif summary["last_check"]:
        counts = summary.get("last_counts_by_dest") or {}
        counts_str = ""
        if counts:
            parts = [f"{escape(k)}: <b>{v}</b>" for k, v in counts.items()]
            counts_str = " (" + " · ".join(parts) + ")"
        lines.append(
            f"<p>🕒 Последняя проверка: {escape(str(summary['last_check']))} — "
            f"всего найдено: <b>{summary['last_total']}</b>{counts_str}</p>"
        )

    if summary.get("last_ai_verdict") and not summary["is_searching"]:
        lines.append(f"<blockquote>{escape(str(summary['last_ai_verdict']))}</blockquote>")

    results = summary.get("last_results") or []
    if results:
        lines.append(_render_flights_results_table(results, default_dest=dests[0]))
        has_split = any(r.get("split_ticket") for r in results)
        split_note = (
            " <b>🧩</b> — сборный маршрут из 2 отдельных билетов туда и обратно."
            if has_split else ""
        )
        lines.append(
            f"<p>💡 <i>API ищет прямые RT-тарифы, точные пары дат и сборные 2×OW маршруты.{split_note} "
            "Проверяйте обе ссылки: на китайских авиакомпаниях цена на <b>Trip.com</b> "
            "часто на 10–15 тыс. ₽ ниже, чем у агентств на Aviasales.</i></p>"
        )

    # Кнопка немедленного запуска поиска + переход к скидкам и акциям
    search_label = "⏳ Идёт поиск..." if summary["is_searching"] else "🔍 Обновить таблицу"
    deals_btn_label = f"🔥 Скидки ({len(deals_items)}) ▸" if deals_items else "🔥 Скидки и акции ▸"
    lines.append(_btn_row([
        _btn(search_label, "/flights:search", "primary"),
        _btn(deals_btn_label, "/menu:flights_deals", "success" if deals_matched else None),
    ], align="center"))
    lines.append(_btn_row([
        _btn("📤 Прислать отчёт", "/flights:report"),
        _btn("🔄 Проверить скидки", "/flights:deals_scan"),
    ], align="center"))

    # Кнопки перехода к настройке маршрута и дат
    lines.append(_btn_row([
        _btn("🔄 Туда-обратно", "/flights:one_way:0", "primary" if not is_one_way else None),
        _btn("➡️ В одну сторону", "/flights:one_way:1", "primary" if is_one_way else None),
    ], align="center"))
    lines.append(_btn_row([
        _btn(f"🛫 Откуда ({origins_str}) ▸", "/menu:flights_origins"),
        _btn(f"🛬 Куда ({dests_str}) ▸", "/menu:flights_dest"),
    ], align="center"))
    lines.append(_btn_row([
        _btn(f"📅 Даты и дни ({summary['depart_from']} .. {summary['depart_to']}) ▸", "/menu:flights_dates"),
    ], align="center"))

    # Настройка пересадок и макс. времени в пути (важно для Дананга и регионов)
    lines.append("<h4>🔄 Пересадки и время в пути</h4>")
    cur_tr = summary.get("max_transfers", 2)
    cur_dur = summary.get("max_duration_hours", 36)
    lines.append(_btn_row([
        _btn("Прямые", "/flights:transfers:0", "primary" if cur_tr == 0 else None),
        _btn("≤ 1 пер.", "/flights:transfers:1", "primary" if cur_tr == 1 else None),
        _btn("≤ 2 пер.", "/flights:transfers:2", "primary" if cur_tr == 2 else None),
        _btn("≤ 3 пер.", "/flights:transfers:3", "primary" if cur_tr == 3 else None),
    ], align="center"))
    lines.append(_btn_row([
        _btn("≤ 16 ч", "/flights:duration:16", "primary" if cur_dur == 16 else None),
        _btn("≤ 24 ч", "/flights:duration:24", "primary" if cur_dur == 24 else None),
        _btn("≤ 36 ч", "/flights:duration:36", "primary" if cur_dur == 36 else None),
        _btn("≤ 48 ч", "/flights:duration:48", "primary" if cur_dur == 48 else None),
    ], align="center"))

    # Режим и расписание автопроверки
    lines.append("<h4>⏰ Режим автопоиска и расписание</h4>")
    lines.append(_btn_row([
        _btn("📅 Раз в день", "/flights:mode:daily", "primary" if check_mode == "daily" else None),
        _btn("⚡ Каждый час (умно)", "/flights:mode:hourly_smart", "success" if check_mode == "hourly_smart" else None),
        _btn("🔔 Каждый час", "/flights:mode:hourly_always", "primary" if check_mode == "hourly_always" else None),
    ], align="center"))
    if check_mode in ("hourly_smart", "hourly_always"):
        lines.append(_btn_row([
            _btn("1 ч", "/flights:interval:1", "primary" if check_interval == 1 else None),
            _btn("2 ч", "/flights:interval:2", "primary" if check_interval == 2 else None),
            _btn("4 ч", "/flights:interval:4", "primary" if check_interval == 4 else None),
            _btn("6 ч", "/flights:interval:6", "primary" if check_interval == 6 else None),
        ], align="center"))
    lines.append(_btn_row([
        _btn("➖ 1ч", "/flights:time:-60"),
        _btn("➖ 15м", "/flights:time:-15"),
        _btn_disabled(f"🕒 {check_time}"),
        _btn("➕ 15м", "/flights:time:15"),
        _btn("➕ 1ч", "/flights:time:60"),
    ], align="center"))

    preset_btns = [
        _btn(t, f"/flights:set_time:{t}", "primary" if check_time == t else None)
        for t in ("08:00", "10:00", "14:00", "20:00")
    ]
    lines.append(_btn_row(preset_btns, align="center"))

    # Настройка бюджета
    lines.append("<h4>💰 Максимальная цена</h4>")
    lines.append(_btn_row([
        _btn("➖ 5 000 ₽", "/flights:budget:-5000"),
        _btn_disabled(f"{price_fmt} ₽"),
        _btn("➕ 5 000 ₽", "/flights:budget:5000"),
    ], align="center"))

    toggle_btn = (
        _btn("🔕 Выкл автопоиск", "/flights:toggle", "danger")
        if enabled
        else _btn("🔔 Вкл автопоиск", "/flights:toggle", "success")
    )
    lines.append(_btn_row([
        toggle_btn,
        _btn("♻️ По умолчанию", "/flights:reset"),
    ], align="center"))

    lines.append(_btn_row([
        _btn("⬅️ Назад", "/back"),
    ], align="center"))

    return "\n".join(lines)

