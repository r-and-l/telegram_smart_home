---
name: telegram-rich-ui
description: Design system and implementation guide for Telegram Rich HTML messages (`ui/rich_views.py`) in Telegram Smart Home. Use when designing, editing, or reviewing any Rich HTML screen, table, dashboard card, alert banner, or inline `<tg-button>` layout.
---

# Telegram Rich HTML UI Design System

This skill defines the visual grammar, supported HTML subset, layout rules, and safety constraints for all Telegram Rich Messages in `telegram_smart_home`.

## 1. Supported Rich HTML Subset

Telegram Bot API (`rich_message.html`) in this project supports:

- **Headings & Text**: `<h3>`, `<h4>`, `<p>`, `<b>`, `<i>`, `<code>`, `<blockquote>`
- **Tables**:
  - `<table bordered compact>` — KPI / status cards and key-value summaries
  - `<table bordered striped compact>` — multi-row sensor, weather, flight, or timer tables
  - `<table compact>` — borderless alignment grids when needed
  - Cells: `<tr>`, `<th>`, `<td align="center|right|left">`
- **Collapsible Sections**: `<details><summary>...</summary>...</details>` for secondary details or verbose lists
- **Interactive Buttons**:
  - `<tg-button-row>` or `<tg-button-row align="center">...</tg-button-row>`
  - `<tg-button type="callback_data" data="..." [style="primary|success|danger"]>Label</tg-button>`
  - `<tg-button type="url" url="..." [style="primary|success|danger"]>Label</tg-button>`
  - `<tg-button type="disabled">Info</tg-button>`

Unsupported tags or attributes (arbitrary `<div style=...>`, `<span>`, external CSS, `<script>`) must NOT be used.

## 2. Screen Anatomy

Follow a consistent 4-zone vertical rhythm on every screen:

1. **Header (`<h3>`)**: Emoji + clear section title (`🏠 Умный дом · Панель управления`, `💡 Освещение`, `🌡️ Климат`, `⏱ Таймеры света`).
2. **Optional Banner (`<blockquote>`)**: Contextual confirmation or alert (e.g. night mode activated, overdue light warning, scan status).
3. **Structured Telemetry / Summary (`<table>`)**:
   - Use `<table bordered compact>` for compact status metrics (`💡 Свет`, `🪟 Шторы`, `🌡 Климат`, `✈️ Билеты`) or single-item key-value cards.
   - Use `<table bordered striped compact>` for multi-room tables, weather metrics, or schedules.
   - Use `<details><summary>...</summary>...</details>` if secondary items would bloat the primary view.
4. **Action & Navigation Controls (`<tg-button-row>`)**:
   - Arrange menu/device toggle grids in **2 buttons per row** via `_btn_row(..., align="center")` so desktop and mobile Telegram clients stay compact and scannable.
   - Put destructive/primary footer actions and `⬅️ Назад` cleanly separated at the bottom.

## 3. Semantic Button Styling (`style`)

| Meaning | `style` | Examples |
| --- | --- | --- |
| Primary CTA / Active selected mode / Direct quick action | `"primary"` | `🔍 Искать сейчас`, active AC mode, `✈️ Билеты` |
| Active ON state / Safe confirmation | `"success"` | Lit room toggle (`🟢 Гостиная · 12м`), enabled timer/monitor |
| Destructive / Turn all off / Night mode / Reset | `"danger"` | `💤 Выключить все`, `🌙 Ночной режим`, `🚫 Выключить` |
| Neutral navigation / inactive toggle | omitted (`None`) | `⬅️ Назад`, inactive toggles (`⚫ Кухня`) |

Never overload a single screen with `danger` buttons: reserve `danger` for bulk-off, night mode, disable, or reset actions.

## 4. Safety & Compatibility Invariants

- **`html.escape(...)`**: Always escape every dynamic label, device name, sensor reading, airport, or error string before interpolating into Rich HTML.
- **`callback_data` <= 64 UTF-8 bytes**: Keep tokens short (`devices.entity_token(entity)`, short indices, compact prefixes). Never exceed 64 UTF-8 bytes.
- **Keep fallbacks in `ui/views.py` intact**: Plain HTML + `inline_keyboard` / `rich_blocks` must remain functional if a Telegram client or test double does not render `rich_html`.
- **Test double compatibility**: Methods calling `send_notification` or `edit_notification` with `rich_html=...` must wrap calls in `try ... except TypeError:` and fall back to positional/plain arguments for mock compatibility.

## 5. Review Checklist Before Finishing Any UI Change

1. Does the screen follow the 4-zone vertical hierarchy (`<h3>` -> optional `<blockquote>` -> `<table>` -> `<tg-button-row>`)?
2. Are all dynamic values escaped with `html.escape()`?
3. Are all `callback_data` strings <= 64 bytes in UTF-8?
4. Are toggle/category grids balanced cleanly in 2-column rows?
5. Do unit tests verify both the rendered Rich HTML structure and existing routing/callbacks?
