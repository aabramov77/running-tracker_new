"""Бот ИИ-тренера в Telegram (#43): разбор обновлений, команды, оформление.

Вебхук отвечает Telegram сразу: быстрое обрабатывается на месте, вопрос и
/last ставятся задачей Cloud Tasks (design, решение 1). Ход диалога —
общая с сайтом функция ai_turn.run_ai_turn, хранилище привязок —
telegram_store, клиент Bot API — telegram_client.

Служебные маршруты и обработчик задачи вызывает api.py (design, решения
1–2): модуль не зависит от HTTP-слоя.
"""
import re

import telegram_client

# ── Оформление ответа (design, решение 12) ───────────────────────────────────
# То же, что рисует сайт (mdLite): **жирный** — жирным, «- » — маркер списка.
# Экранирование до замены гарантирует, что текст модели не станет разметкой.

MESSAGE_MAX = 4096                 # предел Telegram на одно сообщение

_BOLD_RE = re.compile(r"\*\*(.+?)\*\*")
_LIST_RE = re.compile(r"(?m)^- ")

DAY_LABELS = {"mon": "пн", "tue": "вт", "wed": "ср", "thu": "чт",
              "fri": "пт", "sat": "сб", "sun": "вс"}

GARMIN_DATA_NOTE = "Ответ учитывает данные с устройств Garmin"


def _greedy(items, joiner, limit, hard=False):
    """Складывает элементы, пока сумма (с разделителем) не превысит limit.
    Элемент длиннее предела при hard=True режется жёстко, иначе уходит
    целиком — его режет следующий уровень (абзац → строки → символы)."""
    out, buf = [], ""
    for item in items:
        candidate = buf + joiner + item if buf else item
        if len(candidate) <= limit:
            buf = candidate
            continue
        if buf:
            out.append(buf)
            buf = ""
        if len(item) <= limit:
            buf = item
        elif hard:
            out.extend(item[i:i + limit] for i in range(0, len(item), limit))
        else:
            out.append(item)
    if buf:
        out.append(buf)
    return out


def split_reply(text, limit=MESSAGE_MAX):
    """Части ответа: по пустым строкам, абзац длиннее предела — по строкам,
    строка длиннее — жёстко (design, решение 12)."""
    parts = []
    for paragraph in _greedy(text.split("\n\n"), "\n\n", limit):
        parts.extend(_greedy(paragraph.split("\n"), "\n", limit, hard=True))
    return parts


def format_reply_part(part):
    """HTML части ответа: экранирование до замены, **…** → <b>…</b>,
    «- » в начале строки → «• »."""
    text = part.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    text = _BOLD_RE.sub(r"<b>\1</b>", text)
    return _LIST_RE.sub("• ", text)


def reply_html_parts(reply):
    """[(HTML-часть, запасной текст без разметки), …] — ответ тренера к
    отправке. Запасной текст — на случай, если Telegram отвергнет разметку
    (400 can't parse entities): та же часть уйдёт без parse_mode."""
    return [(format_reply_part(part), part.replace("**", ""))
            for part in split_reply(reply)]


def send_reply(chat_id, reply, http=None, token=None):
    """Отправляет ответ тренера частями с оформлением сайта.

    Ошибка разбора HTML у Telegram — та же часть без parse_mode; прочие
    сбои (сеть, 429, 5xx) поднимаются TelegramError: задачу повторит
    Cloud Tasks, повтор найдёт записанный ход и только отправит ответ."""
    for html, plain in reply_html_parts(reply):
        try:
            telegram_client.send_message(chat_id, html, html=True, http=http, token=token)
        except telegram_client.TelegramError as exc:
            if exc.status != 400:
                raise
            telegram_client.send_message(chat_id, plain, http=http, token=token)


# ── Сообщения после ответа: правки плана и пометки Garmin ────────────────────

def garmin_note(reason):
    """Пометка под ответом: почему пробежки Garmin не учтены (спека
    «Данные Garmin в боте»). Пусто — причина не наша или их нет."""
    if reason == "telegram":
        return "Пробежки из Garmin не учтены: в Telegram они пока не передаются"
    if reason == "consent":
        return ("Пробежки из Garmin не учтены: нет согласия на их обработку — "
                "дайте его в блоке Garmin в профиле на сайте")
    if reason == "provider":
        return "Пробежки из Garmin не учтены: текущий провайдер их не допускает"
    return ""


def proposal_text(proposal, thread_id, app_url):
    """Список предложенных правок и ссылка на разбор — отдельным сообщением
    после ответа (спека «Предложение правок плана в боте»). Применить или
    отклонить из бота нельзя. Пусто — правок нет."""
    changes = (proposal or {}).get("changes") or []
    lines = [f"Неделя {c['week']}, {DAY_LABELS.get(c['day'], c['day'])}: "
             f"{c.get('old') or '—'} → {c['text']}"
             for c in changes[:10] if isinstance(c, dict) and c.get("week")]
    if not lines:
        return ""
    text = "\n".join(lines)
    if app_url:
        text += f"\n\nПрименить или отклонить можно в приложении: {app_url}?thread={thread_id}"
    return text
