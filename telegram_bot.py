"""Бот ИИ-тренера в Telegram (#43): разбор обновлений, команды, оформление.

Вебхук отвечает Telegram сразу: быстрое обрабатывается на месте, вопрос и
/last ставятся задачей Cloud Tasks (design, решение 1). Ход диалога —
общая с сайтом функция ai_turn.run_ai_turn, хранилище привязок —
telegram_store, клиент Bot API — telegram_client.

Служебные маршруты и обработчик задачи вызывает api.py (design, решения
1–2): модуль не зависит от HTTP-слоя, поэтому проверку «почему закрыт
API» и вызовы модели ему передают параметрами.
"""
import logging
import re
from datetime import datetime

import garmin
import gcp_rest
import telegram_client
import telegram_store
from ai_coach_store import (create_ai_thread, current_telegram_thread, read_ai_messages,
                            run_title)
from ai_turn import TurnError, run_ai_turn
from config import (ADMIN_DAILY_AI_COACH_LIMIT, APP_URL, DAILY_AI_COACH_LIMIT,
                    TELEGRAM_GARMIN, TELEGRAM_MODE, TELEGRAM_MODES, TELEGRAM_TASKS_QUEUE,
                    TELEGRAM_TASKS_SA, TELEGRAM_TASKS_URL, TELEGRAM_TASK_MAX_ATTEMPTS)
from domain import PLAN_DAYS
from storage import (read_advice_usage, read_llm_config, read_registry, read_runs)

# ── Режим выпуска и доступ (design, решение 7) ───────────────────────────────

_TASK_HANDLER_PATH = "/telegram/tasks/turn"


def mode():
    """Режим выпуска бота: off | admin | all. Неизвестное значение — off, с
    записью в журнал: кто-то ошибся в настройке стенда."""
    if TELEGRAM_MODE in TELEGRAM_MODES:
        return TELEGRAM_MODE
    if TELEGRAM_MODE:
        logging.warning("TELEGRAM_MODE=%r не распознано, бот выключен", TELEGRAM_MODE)
    return "off"


def available_to(user):
    """Бот доступен пользователю по режиму выпуска: all — всем одобренным,
    admin — только администраторам."""
    return mode() == "all" or (mode() == "admin" and user.get("role") == "admin")


def bot_denied_reason(bucket, sub, closed_reason):
    """Почему связанному пользователю закрыт бот: None — доступ есть, иначе
    причина для «Доступ приостановлен: зайдите на сайт» (решение 7)."""
    user = read_registry(bucket).get("users", {}).get(sub) or {}
    why = closed_reason(bucket, user) if user else "pending_approval"
    if why == "terms_not_accepted":
        return "нужно принять новую редакцию соглашения"
    if why == "pending_approval":
        return "заявка на рассмотрении"
    if why == "rejected":
        return "доступ отклонён"
    if not available_to(user):
        return "бот вам недоступен"
    return None


# ── Сообщения бота ────────────────────────────────────────────────────────────

HELP_TEXT = (
    "Команды бота:\n"
    "/new — начать новый разбор\n"
    "/last — разобрать последнюю пробежку (можно с вопросом: «/last как темп?»)\n"
    "/usage — сколько сообщений осталось на сегодня\n"
    "/unlink — отвязать этот аккаунт\n"
    "/help — эта справка\n\n"
    "Остальное — вопрос ИИ-тренеру. Суточный лимит общий с сайтом; "
    "предложенные правки плана применяются на сайте."
)

LINKED_TEXT = (
    "Готово, аккаунт привязан.\n\n"
    "Теперь можно спрашивать прямо здесь, например:\n"
    "— Можно завтра лёгкие 8 км?\n"
    "— Как собрать неделю перед стартом?\n\n" + HELP_TEXT
)

NOT_LINKED_TEXT = "Чтобы пользоваться ботом, подключите его в профиле на сайте"
EXPIRED_TEXT = "Ссылка устарела. Получите новую в профиле на сайте"
USED_TEXT = "Эта ссылка уже использована"
BUSY_TEXT = "Этот Telegram уже привязан к другому аккаунту. Сначала отвяжите его там"
UNLINKED_TEXT = "Аккаунт отвязан. Подключить снова можно в профиле на сайте"
NEW_THREAD_TEXT = "Начат новый разбор"
NO_RUNS_TEXT = "В журнале пока нет пробежек"
NOT_A_TEXT_TEXT = "Пока понимаю только текст"
TOO_LONG_TEXT = "Слишком длинно, сократите до 2000 символов"
GARMIN_LAST_REFUSED_TEXT = ("Пробежки из Garmin в Telegram пока не разбираются — "
                            "разберите её на сайте")
LIMIT_ENDED_TEXT = ("На сегодня сообщения закончились ({limit} из {limit}). "
                    "Счётчик обнулится в 03:00 по Москве")
LLM_DOWN_TEXT = "Тренер сейчас не может ответить, попробуйте позже"
LLM_OFF_TEXT = "ИИ-тренер не настроен, обратитесь к администратору"
QUESTION_MAX = 2000                # предел вопроса в боте (как CHAT_TEXT_MAX)


def _site_link():
    """Ссылка на сайт стенда — там профиль с блоком Telegram."""
    return f"\n{APP_URL}" if APP_URL else ""


def _send(chat_id, text, http=None):
    """Сообщение в чат, сбой которого ход не роняет: причина — в журнал."""
    try:
        telegram_client.send_message(chat_id, text, http=http)
    except telegram_client.TelegramError as exc:
        logging.warning("telegram: сообщение в чат %s не ушло: %s", chat_id, exc)


def _typing(chat_id, http=None):
    """«печатает…», пока модель готовит ответ. Сбой не важен."""
    try:
        telegram_client.send_chat_action(chat_id, http=http)
    except telegram_client.TelegramError:
        pass


# ── Оформление ответа (design, решение 12) ───────────────────────────────────
# То же, что рисует сайт (mdLite): **жирный** — жирным, «- » — маркер списка.
# Экранирование до замены гарантирует, что текст модели не станет разметкой.

MESSAGE_MAX = 4096                 # предел Telegram на одно сообщение

_BOLD_RE = re.compile(r"\*\*(.+?)\*\*")
_LIST_RE = re.compile(r"(?m)^- ")

_DAY_LABELS = dict(PLAN_DAYS)       # подписи дней недели — из плана, не своя копия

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
    lines = [f"Неделя {c['week']}, {_DAY_LABELS.get(c['day'], c['day'])}: "
             f"{c.get('old') or '—'} → {c['text']}"
             for c in changes[:10] if isinstance(c, dict) and c.get("week")]
    if not lines:
        return ""
    text = "\n".join(lines)
    if app_url:
        text += f"\n\nПрименить или отклонить можно в приложении: {app_url}?thread={thread_id}"
    return text


# ── Очередь вопросов (design, решение 1) ─────────────────────────────────────

_QUEUE = None


def _queue():
    """Очередь Cloud Tasks стенда: задача вызывает POST /telegram/tasks/turn
    с OIDC-токеном своего аккаунта. Имя — tg-<update_id>: повторная доставка
    того же обновления не ставит вторую задачу (409 — «уже стоит»)."""
    global _QUEUE
    if _QUEUE is None:
        _QUEUE = gcp_rest.TaskQueue(TELEGRAM_TASKS_QUEUE, TELEGRAM_TASKS_SA,
                                    TELEGRAM_TASKS_URL, handler_path=_TASK_HANDLER_PATH)
    return _QUEUE


def _enqueue(queue, update_id, body):
    try:
        (queue or _queue()).enqueue(f"tg-{update_id}", body)
        return 200
    except Exception:
        logging.exception("telegram: задача tg-%s не поставлена", update_id)
        return 500


def _telegram_thread_title():
    """«Telegram · ДД.ММ.ГГГГ» — дата UTC, как у суточного лимита."""
    return f"Telegram · {datetime.utcnow().strftime('%d.%m.%Y')}"


# ── Вебхук: команды и быстрые ответы ─────────────────────────────────────────

def handle_update(bucket, update, closed_reason, queue=None, http=None):
    """Разбор одного обновления из вебхука (design, решение 1).

    Быстрое — здесь и сейчас: /start, /help, /usage, /unlink, /new и все
    отказы. Вопрос и /last — задачей в Cloud Tasks; не поставилась — 500,
    Telegram доставит обновление снова. Возвращает код ответа вебхуку.
    Модель не вызывается: ни один из ответов здесь её не ждёт.
    """
    message = update.get("message") if isinstance(update, dict) else None
    if not isinstance(message, dict):
        return 200
    chat = message.get("chat") if isinstance(message.get("chat"), dict) else {}
    sender = message.get("from") if isinstance(message.get("from"), dict) else {}
    tg_id, chat_id = sender.get("id"), chat.get("id")
    # только личные чаты: в группах и каналах бот молчит (спека «Только
    # личные сообщения»)
    if chat.get("type") != "private" or not isinstance(tg_id, int) \
            or not isinstance(chat_id, int):
        return 200
    update_id = update.get("update_id")
    text = message.get("text")
    parts = text.split() if isinstance(text, str) else []
    command = parts[0] if parts and parts[0].startswith("/") else None

    if command == "/start" and len(parts) > 1:
        return _link_by_code(bucket, chat_id, tg_id, sender.get("username"), parts[1], http)
    sub = telegram_store.linked_sub(bucket, tg_id)
    if sub is None:
        _send(chat_id, NOT_LINKED_TEXT + _site_link(), http)
        return 200
    denied = bot_denied_reason(bucket, sub, closed_reason)
    if denied:
        _send(chat_id, f"Доступ приостановлен: зайдите на сайт — {denied}.", http)
        return 200
    if not isinstance(text, str) or not text.strip():
        _send(chat_id, NOT_A_TEXT_TEXT, http)         # голосовое, фото, файл
        return 200
    if command == "/help":
        _send(chat_id, HELP_TEXT, http)
        return 200
    if command == "/usage":
        user = read_registry(bucket).get("users", {}).get(sub) or {}
        limit = ADMIN_DAILY_AI_COACH_LIMIT if user.get("role") == "admin" \
            else DAILY_AI_COACH_LIMIT
        count = read_advice_usage(bucket, sub).get("count", 0)
        _send(chat_id, f"Сегодня использовано {count} из {limit}", http)
        return 200
    if command == "/unlink":
        telegram_store.unlink_account(bucket, sub, created_by=f"telegram:{tg_id}")
        _send(chat_id, UNLINKED_TEXT, http)
        return 200
    if command == "/new":
        # новый разбор не нужен, если текущий ещё пуст (спека «Команда /new»)
        current = current_telegram_thread(bucket, sub)
        if not current or read_ai_messages(bucket, sub, current["id"]):
            create_ai_thread(bucket, sub, _telegram_thread_title(),
                             created_by=f"telegram:{tg_id}", channel="telegram")
        _send(chat_id, NEW_THREAD_TEXT, http)
        return 200
    if command == "/last":
        return _enqueue(queue, update_id, {
            "update_id": update_id, "telegram_user_id": tg_id, "chat_id": chat_id,
            "text": text[len("/last"):].strip(), "last": True})
    if command:
        _send(chat_id, HELP_TEXT, http)               # неизвестная команда
        return 200
    if len(text) > QUESTION_MAX:
        _send(chat_id, TOO_LONG_TEXT, http)
        return 200
    return _enqueue(queue, update_id, {
        "update_id": update_id, "telegram_user_id": tg_id, "chat_id": chat_id,
        "text": text, "last": False})


def _link_by_code(bucket, chat_id, tg_id, username, code, http):
    """«/start <код>»: привязка аккаунта по одноразовой ссылке (решение 5).
    Отказ ничего не меняет и не сжигает код."""
    try:
        telegram_store.link_account(bucket, tg_id, username, code,
                                     created_by=f"telegram:{tg_id}")
    except telegram_store.LinkCodeInvalid as exc:
        if exc.reason == "used":
            _send(chat_id, USED_TEXT, http)
        else:
            _send(chat_id, EXPIRED_TEXT + _site_link(), http)
        return 200
    except telegram_store.TelegramAccountInUse:
        _send(chat_id, BUSY_TEXT, http)
        return 200
    _send(chat_id, LINKED_TEXT, http)
    return 200


# ── Обработчик задачи: ход и отправка (design, решение 11) ───────────────────

def _recorded_answer(bucket, sub, thread, update_id):
    """Ответ на вопрос с этим telegram_update_id, если ход уже записан:
    повторная доставка того же сообщения не делает второй ход."""
    messages = read_ai_messages(bucket, sub, thread["id"])
    for idx, message in enumerate(messages):
        if message.get("role") == "athlete" \
                and message.get("telegram_update_id") == update_id:
            return next((m for m in messages[idx + 1:] if m.get("role") == "ai"), None)
    return None


def _last_run(bucket, sub):
    """Последняя по дате нескрытая пробежка пользователя (для /last)."""
    return max((r for r in read_runs(bucket, sub) if not r.get("deleted")),
               key=lambda r: str(r.get("date") or ""), default=None)


def _error_phrase(exc, limit):
    """Фраза вместо кода ошибки хода (спека «Сообщения об ошибках в боте»)."""
    if exc.code == "daily_limit_reached":
        return LIMIT_ENDED_TEXT.format(limit=limit)
    if exc.code == "llm_not_configured":
        return LLM_OFF_TEXT
    if exc.code == "garmin_ai_not_allowed":
        return GARMIN_LAST_REFUSED_TEXT
    if exc.code == "message_too_long":
        return TOO_LONG_TEXT
    if exc.code == "empty_message":
        return NOT_A_TEXT_TEXT
    return LLM_DOWN_TEXT


def handle_turn_task(bucket, body, closed_reason, ask, build_turn, write_memory,
                     http=None, retries=0):
    """POST /telegram/tasks/turn — ход по вопросу из бота (design, решение 11).

    Привязка и доступ проверяются заново: между доставкой и задачей
    пользователь мог отвязаться или потерять доступ. Ответ:
    - 200 — ход сделан и отправлен, или ход не нужен (отказ, сбой модели —
      пользователю ушла фраза об ошибке, попытка возвращена);
    - 500 — Telegram не принял отправку (сеть, 5xx, 429) или сервис сбойнул
      (хранилище занято и т. п.): Cloud Tasks повторит, а повтор найдёт
      записанный ход и только отправит его. На последней попытке очереди
      (retries = TELEGRAM_TASK_MAX_ATTEMPTS - 1) любой сбой превращается в
      фразу пользователю и 200: иначе после всех повторов не пришло бы
      ничего.
    """
    update_id = body.get("update_id")
    tg_id, chat_id = body.get("telegram_user_id"), body.get("chat_id")
    text, last = body.get("text"), bool(body.get("last"))
    if not (isinstance(update_id, int) and isinstance(tg_id, int)
            and isinstance(chat_id, int)):
        logging.warning("telegram: мусорное тело задачи: %r", body)
        return 200
    sub = telegram_store.linked_sub(bucket, tg_id)
    if not sub:
        return 200                     # отвязался между доставкой и задачей
    user = read_registry(bucket).get("users", {}).get(sub) or {}
    denied = bot_denied_reason(bucket, sub, closed_reason)
    if denied:
        _send(chat_id, f"Доступ приостановлен: зайдите на сайт — {denied}.", http)
        return 200

    thread = current_telegram_thread(bucket, sub)
    recorded = _recorded_answer(bucket, sub, thread, update_id) if thread else None
    if recorded is not None:
        # Telegram повторил доставку: ход уже записан — только отправляем ответ
        return _deliver_reply(chat_id, thread, recorded, http)

    _typing(chat_id, http)
    final_attempt = retries >= TELEGRAM_TASK_MAX_ATTEMPTS - 1
    limit = ADMIN_DAILY_AI_COACH_LIMIT if user.get("role") == "admin" \
        else DAILY_AI_COACH_LIMIT
    try:
        run = None
        if last:
            run = _last_run(bucket, sub)
            if run is None:
                _send(chat_id, NO_RUNS_TEXT, http)
                return 200
            if run.get("source") == "garmin":
                cfg = read_llm_config(bucket) or {}
                garmin_ok, _ = garmin.ai_permission(bucket, sub, cfg.get("provider"))
                if not garmin_ok or TELEGRAM_GARMIN != "on":
                    # /last на пробежке из Garmin без разрешения (флаг, согласие,
                    # провайдер) — отказ без хода, попытка не расходуется
                    _send(chat_id, GARMIN_LAST_REFUSED_TEXT + _site_link(), http)
                    return 200
            text = text or "Разбери эту тренировку"
            # перед ответом — подпись пробежки (спека «Команда /last»); у
            # пробежки из Garmin в конце атрибуция «Garmin [модель]»
            label = garmin.source_label(run)
            attribution = f" · {label}" if label else ""
            _send(chat_id, f"Разбираю пробежку: {run_title(run)}{attribution}", http)
        if thread is None:
            thread = create_ai_thread(bucket, sub, _telegram_thread_title(),
                                      created_by=f"telegram:{tg_id}",
                                      channel="telegram")

        result = run_ai_turn(
            bucket, {"sub": sub, "email": user.get("email") or sub,
                     "role": user.get("role")},
            thread, text, run=run, channel="telegram",
            garmin_allowed=TELEGRAM_GARMIN == "on",
            extra={"telegram_update_id": update_id},
            ask=ask, build_turn=build_turn, write_memory=write_memory, limit=limit)
    except TurnError as exc:
        if exc.code == "usage_busy" and not final_attempt:
            # хранилище занято — повтор задачи, а не фраза: счётчик может
            # освободиться к следующей попытке
            logging.warning("telegram: счётчик занят на tg-%s, повтор", update_id)
            return 500
        _send(chat_id, _error_phrase(exc, limit), http)
        return 200
    except Exception:
        logging.exception("telegram: ход по tg-%s не удался", update_id)
        if final_attempt:
            # последняя попытка — повторов больше нет, говорим пользователю
            _send(chat_id, LLM_DOWN_TEXT, http)
            return 200
        return 500
    return _deliver_reply(chat_id, thread, result["messages"][1], http)


def _deliver_reply(chat_id, thread, answer, http):
    """Ответ тренера — с оформлением, пометками Garmin и правками плана.

    500 — Telegram не принял отправку: повтор задачи найдёт записанный ход
    и отправит его снова. Пометки и правки — одним сообщением после ответа.
    """
    try:
        send_reply(chat_id, answer["text"], http=http)
    except telegram_client.TelegramError as exc:
        if exc.retry:
            return 500
        logging.warning("telegram: ответ в чат %s не принят: %s", chat_id, exc)
        return 200
    if answer.get("garmin_excluded"):
        _send(chat_id, garmin_note(answer["garmin_excluded"]), http)
    elif answer.get("garmin_data"):
        _send(chat_id, GARMIN_DATA_NOTE, http)
    changes = proposal_text(answer.get("proposal"), thread["id"], APP_URL)
    if changes:
        _send(chat_id, changes, http)
    return 200
