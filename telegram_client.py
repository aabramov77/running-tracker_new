"""ИИ-тренер в Telegram (#43): клиент Bot API по REST (httpx).

Токен бота приходит из Secret Manager (deploy-cloudrun.yml) и попадает
только в адрес запроса: ни в текст исключения, ни в журнал он не
выводится. Тело ответа в исключение тоже не попадает — Telegram кладёт в
него echo параметров запроса.

Все внешние вызовы идут через объект http в духе httpx.Client — тесты
подставляют заглушку.
"""
import httpx

from config import TELEGRAM_BOT_TOKEN

BOT_API = "https://api.telegram.org"
TIMEOUT_SEC = 15


class TelegramError(Exception):
    """Bot API ответил ошибкой или не ответил. status — HTTP-код; текст —
    только операция и код, без тела ответа и токена. retry=True — стоит
    повторить (429, 5xx, сеть); False — повторять бессмысленно (400 и
    прочее)."""

    def __init__(self, status=None, message="", retry=False):
        super().__init__(message or f"telegram http {status}")
        self.status = status
        self.retry = retry


# Один клиент на модуль (как в gcp_rest), а не новый на каждое сообщение:
# иначе на инстансе копятся незакрытые соединения.
_HTTP = None


def _default_http():
    global _HTTP
    if _HTTP is None:
        _HTTP = httpx.Client(timeout=TIMEOUT_SEC)
    return _HTTP


def _post(http, token, method, payload, op):
    try:
        response = http.post(f"{BOT_API}/bot{token}/{method}", json=payload)
    except httpx.HTTPError:
        # сообщение httpx может нести адрес запроса — с токеном; поэтому
        # цепочку не тянем, а текст исключения пишем свой
        raise TelegramError(None, "telegram unreachable", retry=True) from None
    if response.status_code >= 300:
        retry = response.status_code == 429 or response.status_code >= 500
        raise TelegramError(response.status_code, f"telegram {op} failed", retry=retry)
    return response


def send_message(chat_id, text, html=False, http=None, token=None):
    """sendMessage в чат. html=True — с parse_mode: HTML (оформление
    собирает telegram_bot). Возвращает result из ответа Bot API."""
    http = http or _default_http()
    token = TELEGRAM_BOT_TOKEN if token is None else token
    if not token:
        raise TelegramError(None, "bot token not configured")
    payload = {"chat_id": chat_id, "text": text}
    if html:
        payload["parse_mode"] = "HTML"
    return _post(http, token, "sendMessage", payload, "sendMessage").json().get("result")


def send_chat_action(chat_id, http=None, token=None):
    """sendChatAction 'typing' — «печатает…», пока модель готовит ответ."""
    http = http or _default_http()
    token = TELEGRAM_BOT_TOKEN if token is None else token
    if not token:
        raise TelegramError(None, "bot token not configured")
    _post(http, token, "sendChatAction", {"chat_id": chat_id, "action": "typing"},
          "sendChatAction")
    return True
