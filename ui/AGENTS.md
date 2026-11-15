# UI Directory Rules (`ui/`)

All changes under `ui/`—especially [rich_views.py](rich_views.py)—must follow the Telegram Rich HTML Design System defined in `.agents/skills/telegram-rich-ui/SKILL.md`.

## Mandatory Standards

1. **Read the design skill first**: Before modifying layouts, tables, badges, or buttons in `ui/`, read `.agents/skills/telegram-rich-ui/SKILL.md`.
2. **Cohesive Dashboard Structure**:
   - Start every screen with `<h3>...</h3>`.
   - Put transient confirmations or alerts in `<blockquote>...</blockquote>`.
   - Present metrics, telemetry, and overviews in `<table bordered compact>` or `<table bordered striped compact>` rather than plain bullet lists.
   - Keep secondary/verbose details inside `<details><summary>...</summary>...</details>` when appropriate.
3. **2-Column Action Grids & Semantic Styles**:
   - Pair navigation and toggle buttons in balanced 2-column `<tg-button-row align="center">` rows (full-width row only for wide labels, primary standalone actions, or `⬅️ Назад`).
   - Use `_btn(..., style="success" | "primary" | "danger")` consistently: `success` for active ON devices/monitors, `primary` for primary CTAs and selected modes, `danger` only for bulk-off / Night Mode / disable / reset.
4. **Hard Technical Guardrails**:
   - Escape all dynamic strings with `html.escape()`.
   - Keep every `<tg-button data="...">` callback string `<= 64` bytes in UTF-8.
   - Do not remove plain-text / `inline_keyboard` fallbacks in `ui/views.py`.
   - Whenever changing Rich HTML output, update or add unit tests in `tests/` and verify with `python -m unittest discover -s tests -v`.
