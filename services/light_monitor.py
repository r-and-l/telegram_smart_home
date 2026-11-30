from datetime import datetime

from config import LIGHT_MONITOR_CONFIG, TIMER_CONFIG
from core import devices
from ui import rich_views


class LightMonitor:
    """
    Следит за длительно включенным светом и присылает уведомления с кнопкой выключения.

    Уведомления живут в персистентном хранилище (state.json), поэтому перезагрузка
    модулей или рестарт AppDaemon не оставляет «осиротевших» сообщений в чате:
    при старте и далее по таймеру состояние сверяется с реальным состоянием света.
    """

    # Минимальная задержка перед уведомлением: свет уже перегорел лимит,
    # но состояние в HA должно успеть устояться после запуска приложения.
    _MIN_TIMER_DELAY = 10

    def __init__(self, app, telegram_api, store=None):
        self.app = app
        self.telegram = telegram_api
        self.store = store or telegram_api.store

        self.active_timers = {}                  # entity -> handle таймера AppDaemon
        self.pending_group_notifications = {}     # entity -> datetime постановки в очередь
        # message_id (str) -> [entity, ...]; хранится в state.json
        self.notifications = self._load_notifications()
        # Короткие токены групп для callback_data: token (str) -> [entity, ...].
        # Список сущностей в callback_data не влезает в лимит Telegram (64 байта).
        self.groups = self._load_groups()
        # Переопределения таймеров, заданные из Telegram: entity -> minutes | 0 (выключено)
        self.timer_overrides = dict(self.store.get("timers", {}))

        for device in devices.lights():
            self.app.listen_state(self.light_state_changed, device["entity"])

        # Сверка при старте: удалить уведомления для уже погашенного света
        # и запустить таймеры для того, что горит.
        self.reconcile()

    # ───────────── Персистентность уведомлений ─────────────

    def _load_notifications(self):
        raw = self.store.get("notifications", {})
        result = {}
        if isinstance(raw, dict):
            for message_id, entities in raw.items():
                if isinstance(entities, list):
                    result[str(message_id)] = [e for e in entities if isinstance(e, str)]
        return result

    def _load_groups(self):
        raw = self.store.get("notification_groups", {})
        if not isinstance(raw, dict):
            return {}
        return {
            str(token): [e for e in entities if isinstance(e, str)]
            for token, entities in raw.items()
            if isinstance(entities, list)
        }

    def _save_notifications(self):
        self._prune_groups()
        self.store.set("notifications", self.notifications)
        self.store.set("notification_groups", self.groups)

    def _register_group(self, entities):
        """Регистрирует группу и возвращает короткий токен для callback_data."""
        existing = [str(t) for t in self.groups if self.groups[t] == list(entities)]
        if existing:
            return existing[0]
        token = str(max((int(t) for t in self.groups if t.isdigit()), default=0) + 1)
        self.groups[token] = list(entities)
        return token

    def group_entities(self, token):
        """Сущности группового уведомления по токену из callback_data."""
        return list(self.groups.get(str(token), []))

    def _prune_groups(self):
        """Удаляет токены групп, на которые больше не ссылается ни одно уведомление."""
        alive = set()
        for entities in self.notifications.values():
            alive.add(tuple(entities))
        self.groups = {
            token: entities for token, entities in self.groups.items()
            if tuple(entities) in alive
        }

    def _notification_of(self, entity):
        """message_id уведомления, в которое входит сущность, либо None."""
        for message_id, entities in self.notifications.items():
            if entity in entities:
                return message_id
        return None

    # ───────────── Таймеры ─────────────

    def timer_minutes(self, entity):
        """
        Итоговый таймер сущности в минутах.
        None — уведомления отключены (в конфиге не задано или выключено из Telegram).
        """
        if entity in self.timer_overrides:
            value = self.timer_overrides[entity]
            return value if value else None
        device = devices.by_entity(entity)
        if not device:
            return None
        return device.get("timer_minutes")

    def default_timer_minutes(self, entity):
        device = devices.by_entity(entity)
        return device.get("timer_minutes") if device else None

    def set_timer_minutes(self, entity, minutes):
        """
        Устанавливает таймер из Telegram. minutes=0/None выключает уведомления.
        Значение обрезается границами TIMER_CONFIG и сразу применяется к горящему свету.
        """
        if devices.by_entity(entity) is None:
            return None

        if not minutes or int(minutes) <= 0:
            value = 0
        else:
            value = max(TIMER_CONFIG["min_minutes"], min(TIMER_CONFIG["max_minutes"], int(minutes)))

        self.timer_overrides[entity] = value
        self.store.set("timers", self.timer_overrides)
        self.app.log(f"[TIMER] Timer for {entity} set to {value or 'OFF'} min")

        # Применяем новое значение немедленно
        if value and self.app.get_state(entity) == "on":
            self._start_light_timer(entity)
        else:
            self._cancel_light_timer(entity)
            if not value:
                self._detach_entity(entity)
        return value

    def adjust_timer_minutes(self, entity, delta):
        """Сдвигает таймер на delta минут. Ниже минимума не опускается — для выключения есть set_timer_minutes(0)."""
        current = self.timer_minutes(entity) or self.default_timer_minutes(entity) or TIMER_CONFIG["min_minutes"]
        return self.set_timer_minutes(entity, max(TIMER_CONFIG["min_minutes"], current + delta))

    def reset_timer_minutes(self, entity):
        """Возвращает таймер к значению из config.py."""
        self.timer_overrides.pop(entity, None)
        self.store.set("timers", self.timer_overrides)
        if self.app.get_state(entity) == "on":
            self._start_light_timer(entity)
        return self.timer_minutes(entity)

    def timers_overview(self):
        """[(name, entity, minutes|None, is_on, is_custom)] для меню настроек."""
        overview = []
        for device in devices.lights():
            entity = device["entity"]
            overview.append((
                device["name"],
                entity,
                self.timer_minutes(entity),
                self.app.get_state(entity) == "on",
                entity in self.timer_overrides,
            ))
        return overview

    # ───────────── Реакция на состояние света ─────────────

    def light_state_changed(self, entity, attribute, old, new, kwargs):
        """Обработчик изменения состояния света"""
        if new == "on":
            self._start_light_timer(entity)
        else:
            self._cancel_light_timer(entity)
            self._detach_entity(entity)

    def _start_light_timer(self, entity):
        """Запускает таймер уведомления о долгом горении света"""
        self._cancel_light_timer(entity)

        minutes = self.timer_minutes(entity)
        if not minutes:
            return

        # Отсчёт ведётся от момента включения света, а не от запуска таймера.
        # Иначе рестарт AppDaemon (или reconcile) обнуляет прогресс, и для
        # долгих таймеров уведомление не приходит никогда.
        elapsed = self._seconds_since_on(entity)
        remaining = max(self._MIN_TIMER_DELAY, minutes * 60 - elapsed)

        handle = self.app.run_in(self._send_light_notification, remaining, entity=entity)
        self.active_timers[entity] = handle
        self.app.log(
            f"Started timer for {entity}: {minutes} min total, "
            f"{int(elapsed // 60)} min already on, fires in {int(remaining)} s"
        )

    def _seconds_since_on(self, entity):
        """Сколько секунд свет уже горит по данным Home Assistant (0, если неизвестно)."""
        last_changed = self.app.get_state(entity, attribute="last_changed")
        if not last_changed:
            return 0
        try:
            changed_at = datetime.fromisoformat(str(last_changed).replace("Z", "+00:00"))
        except (TypeError, ValueError):
            return 0
        elapsed = (datetime.now(changed_at.tzinfo) - changed_at).total_seconds()
        return max(0, elapsed)

    def _is_overdue(self, entity):
        """Превысил ли горящий свет установленный для него лимит времени."""
        if self.app.get_state(entity) != "on":
            return False
        minutes = self.timer_minutes(entity)
        if not minutes:
            return False
        return self._seconds_since_on(entity) + 5 >= minutes * 60

    def _cancel_light_timer(self, entity):
        """Отменяет таймер для света"""
        handle = self.active_timers.pop(entity, None)
        if handle is not None:
            try:
                self.app.cancel_timer(handle)
            except Exception as e:
                self.app.log(f"Failed to cancel timer for {entity}: {e}")
            self.app.log(f"Cancelled timer for {entity}")

    # ───────────── Отправка уведомлений ─────────────

    def _send_light_notification(self, kwargs):
        """Колбэк таймера: отправляет уведомление о долгом горении света"""
        entity = kwargs["entity"]
        self.active_timers.pop(entity, None)

        device = devices.by_entity(entity)
        if not device or self.app.get_state(entity) != "on":
            return

        now = self.app.datetime()
        self.pending_group_notifications[entity] = now

        window_seconds = LIGHT_MONITOR_CONFIG["group_notification_window"] * 60

        # Собираем все горящие светильники в единое уведомление:
        # 1) уже находящиеся в активных уведомлениях (чтобы новые всегда объединялись с ними)
        # 2) попавшие в окно группировки pending_group_notifications
        # 3) текущая сработавшая сущность
        # 4) другие сущности с активным таймером, которые тоже уже превысили лимит (коалесценция)
        combined = []

        for msg_entities in self.notifications.values():
            for e in msg_entities:
                if e not in combined and self.app.get_state(e) == "on":
                    combined.append(e)

        for e, ts in list(self.pending_group_notifications.items()):
            if (now - ts).total_seconds() <= window_seconds and self.app.get_state(e) == "on":
                if e not in combined:
                    combined.append(e)

        if entity not in combined:
            combined.append(entity)

        for other in list(self.active_timers.keys()):
            if other not in combined and self._is_overdue(other):
                self.pending_group_notifications[other] = now
                combined.append(other)

        # Если ровно этот набор уже отображён в единственном активном уведомлении — пропускаем
        active_msgs = [mid for mid, ents in self.notifications.items() if ents]
        if len(active_msgs) == 1 and self.notifications[active_msgs[0]] == combined:
            self.app.log(f"[SKIP] Notification for {combined} already active (msg {active_msgs[0]}), skipping")
            return

        if len(combined) > 1:
            self._send_group_notification(combined)
        else:
            self._send_individual_notification(entity)

    def _entity_burn_minutes(self, entity):
        """Реальное время горения или fallback к лимиту таймера (в минутах)."""
        return (
            int(self._seconds_since_on(entity) // 60)
            or self.timer_minutes(entity)
            or self.default_timer_minutes(entity)
        )

    def _notification_rich_html(self, entities, callback_data):
        """Rich HTML для уведомления о свете по списку сущностей и callback."""
        entities_with_minutes = [
            (devices.name_of(e), self._entity_burn_minutes(e))
            for e in entities
        ]
        return rich_views.render_light_notification_html(
            entities_with_minutes,
            callback_data=callback_data,
            is_group=(len(entities) > 1),
        )

    def _deliver_notification(self, entities):
        """Отправляет уведомление с Rich HTML и фолбеком для тестовых заглушек."""
        text, keyboard = self._notification_content(entities)
        rich_html = self._notification_rich_html(entities, keyboard[0][0][1])
        try:
            return self.telegram.send_notification(
                text=text,
                inline_keyboard=keyboard,
                rich_html=rich_html,
            )
        except TypeError:
            return self.telegram.send_notification(
                text=text,
                inline_keyboard=keyboard,
            )

    def _update_notification_message(self, message_id, entities, text, keyboard):
        """Редактирует уведомление с Rich HTML и фолбеком для тестовых заглушек."""
        rich_html = self._notification_rich_html(entities, keyboard[0][0][1])
        try:
            return self.telegram.edit_notification(
                int(message_id),
                text,
                inline_keyboard=keyboard,
                rich_html=rich_html,
            )
        except TypeError:
            return self.telegram.edit_notification(
                int(message_id),
                text,
                inline_keyboard=keyboard,
            )

    def _notification_content(self, entities):
        """Текст и клавиатура уведомления для набора сущностей."""
        if len(entities) == 1:
            entity = entities[0]
            # Реальное время горения, а не значение таймера: после рестарта
            # приложения уведомление может прийти позже установленного лимита
            minutes = self._entity_burn_minutes(entity)
            text = (f"💡 Свет в {devices.name_of(entity)} горит уже {minutes} минут!"
                    f"\n\nВыключить?")
            keyboard = [[("Выключить", f"/turn_off:{entity}")]]
            return text, keyboard

        names = "\n".join(f"• {devices.name_of(e)}" for e in entities)
        text = f"💡 Свет долго горит в нескольких комнатах:\n{names}\n\nВыключить всё?"
        keyboard = [[("Выключить всё", f"/turn_off_group:{self._register_group(entities)}")]]
        return text, keyboard

    def _send_individual_notification(self, entity):
        """Отправляет индивидуальное уведомление (или обновляет уже существующее)"""
        existing = self._notification_of(entity)
        if existing:
            self.app.log(f"[SKIP] Notification for {entity} already exists (msg {existing}), skipping")
            return

        message_id = self._deliver_notification([entity])
        if message_id:
            self.notifications[str(message_id)] = [entity]
            self._save_notifications()
            self.app.log(f"Sent individual notification for {entity}")
        else:
            self.app.log(f"[WARN] Failed to send notification for {entity}, will retry on next reconcile")

    def _send_group_notification(self, entities):
        """Отправляет групповое уведомление, убирая ранее отправленные по этим сущностям"""
        # Убираем уже висящие уведомления по этим сущностям, чтобы в чате было только одно сообщение
        for entity in list(entities):
            self._detach_entity(entity, refresh=False, keep_pending=True)

        message_id = self._deliver_notification(entities)
        if message_id:
            self.notifications[str(message_id)] = list(entities)
            self._save_notifications()
            self.app.log(f"Sent group notification for {entities}")
        else:
            self.app.log(f"[WARN] Failed to send group notification for {entities}, will retry on next reconcile")

    # ───────────── Снятие уведомлений ─────────────

    def _detach_entity(self, entity, refresh=True, keep_pending=False):
        """
        Убирает сущность из всех её уведомлений.
        Если в уведомлении больше никого не осталось — удаляет сообщение,
        иначе (refresh=True) переписывает текст под оставшийся свет.
        """
        if not keep_pending:
            self.pending_group_notifications.pop(entity, None)

        # Заодно доудаляем осиротевшие записи, где прошлое удаление не прошло из-за сети
        for mid in list(self.notifications.keys()):
            if not self.notifications[mid]:
                if self.telegram.delete_notification(int(mid)):
                    self.notifications.pop(mid, None)
                    self._save_notifications()

        matching_ids = [
            mid for mid, entities in list(self.notifications.items())
            if entity in entities
        ]
        if not matching_ids:
            return

        for message_id in matching_ids:
            remaining = [
                e for e in self.notifications.get(message_id, [])
                if e != entity and self.app.get_state(e) == "on"
            ]

            if not remaining:
                if self.telegram.delete_notification(int(message_id)):
                    self.notifications.pop(message_id, None)
                    self._save_notifications()
                    self.app.log(f"Removed notification for {entity}")
                else:
                    # Не удалось удалить — оставляем запись с пустым списком, следующая сверка повторит попытку
                    self.notifications[message_id] = []
                    self._save_notifications()
                    self.app.log(
                        f"[WARN] Failed to delete notification {message_id} for {entity}, queued for reconcile retry"
                    )
                continue

            self.notifications[message_id] = remaining
            # Клавиатура строится до сохранения: она регистрирует новый токен группы
            text, keyboard = self._notification_content(remaining)
            self._save_notifications()

            if refresh:
                self._update_notification_message(message_id, remaining, text, keyboard)

    def reconcile(self, kwargs=None):
        """
        Сверяет уведомления и таймеры с реальным состоянием света.

        Вызывается при старте и периодически. Закрывает главную причину
        «висящих» уведомлений: пропущенное событие выключения, рестарт
        AppDaemon или неудачное удаление сообщения.
        """
        # 1. Уведомления по уже выключенному свету
        for message_id in list(self.notifications.keys()):
            entities = self.notifications[message_id]
            still_on = [e for e in entities if self.app.get_state(e) == "on"]

            if not still_on:
                if self.telegram.delete_notification(int(message_id)):
                    self.notifications.pop(message_id, None)
                    self.app.log(f"Reconcile: removed stale notification {message_id}")
                else:
                    self.notifications[message_id] = []
                    self.app.log(f"[WARN] Reconcile: failed to delete stale notification {message_id}, will retry")
                continue

            if still_on != entities:
                self.notifications[message_id] = still_on
                text, keyboard = self._notification_content(still_on)
                self._update_notification_message(message_id, still_on, text, keyboard)
                self.app.log(f"Reconcile: notification {message_id} narrowed to {still_on}")

        # 1b. Если одновременно висит несколько живых уведомлений — объединяем их в одно
        active_msg_ids = [mid for mid, ents in self.notifications.items() if ents]
        if len(active_msg_ids) > 1:
            merged = []
            for mid in active_msg_ids:
                for e in self.notifications[mid]:
                    if e not in merged:
                        merged.append(e)
            self._send_group_notification(merged)

        self._save_notifications()

        # 2. Таймеры: должны быть у горящего света без активного уведомления
        for device in devices.lights():
            entity = device["entity"]
            is_on = self.app.get_state(entity) == "on"

            if not is_on:
                self._cancel_light_timer(entity)
                self.pending_group_notifications.pop(entity, None)
                continue

            if not self.timer_minutes(entity):
                self._cancel_light_timer(entity)
                continue

            if entity not in self.active_timers and self._notification_of(entity) is None:
                self.app.log(f"Reconcile: light {entity} is ON without timer, starting it")
                self._start_light_timer(entity)

    # ───────────── Действия по кнопкам уведомлений ─────────────

    def _delete_untracked_callback_message(self, callback_message_id):
        """Удаляет осиротевшее сообщение уведомления, если по его кнопке нажали в чате."""
        if not callback_message_id:
            return
        if str(callback_message_id) in self.notifications:
            return
        if callback_message_id == getattr(self.telegram, "main_message_id", None):
            return
        if not self.telegram.delete_notification(int(callback_message_id)):
            self.notifications[str(callback_message_id)] = []
            self._save_notifications()
            self.app.log(
                f"[WARN] Failed to delete untracked notification {callback_message_id}, queued for reconcile retry"
            )

    def turn_off(self, entity, callback_message_id=None):
        self.app.call_service("homeassistant/turn_off", entity_id=entity)
        self._cancel_light_timer(entity)
        self._detach_entity(entity)
        self._delete_untracked_callback_message(callback_message_id)

    def turn_off_all(self, entities, callback_message_id=None):
        for idx, entity in enumerate(entities):
            self.app.call_service("homeassistant/turn_off", entity_id=entity)
            self._cancel_light_timer(entity)
            self._detach_entity(entity, refresh=(idx == len(entities) - 1))
        self._delete_untracked_callback_message(callback_message_id)
