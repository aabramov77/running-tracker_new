"""ИИ-тренер в Telegram (#43): хранилище привязок.

Привязка аккаунта приложения к аккаунту Telegram — две версионные записи
(write_state_record, design, решения 5–6):
- запись пользователя `users/<sub>/telegram/link/…`:
  {status: linked | unlinked, telegram_user_id, username, linked_at};
- обратный индекс аккаунта `telegram/accounts/<id>/…`: {status, sub} — по
  нему входящее сообщение находит владельца за два чтения.

Аккаунт считается привязанным, только когда обе записи linked и указывают
друг на друга: сбой посередине лечится повтором той же операции, обе
записи идемпотентны. Отвязка логическая — версиями; одноразовые коды
привязки и их отметки использования не удаляются: открытого кода в них
нет, устаревший ничего не даёт. Физического удаления в коде нет, поэтому
сторож tests/test_write_preconditions.py не получает нового исключения.
"""
import hashlib
import json
import secrets as secrets_mod
from datetime import datetime, timedelta

from gcs_store import (StorageBusy, WRITE_ATTEMPTS, create_json,
                       p_telegram_account_manifest, p_telegram_account_ver,
                       p_telegram_code, p_telegram_code_used, p_telegram_link_manifest,
                       p_telegram_link_ver, read_state_record, state_record_history,
                       write_state_record, GuardRefused)

LINKED = "linked"
UNLINKED = "unlinked"

LINK_CODE_TTL_SEC = 10 * 60           # ссылка привязки действует 10 минут
USERNAME_MAX = 64                    # предел имени пользователя Telegram
CODE_MAX = 64                       # предел параметра start у Bot API


class LinkCodeInvalid(Exception):
    """Код привязки не принят: unknown | expired | used. Ничего не меняется."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


class TelegramAccountInUse(Exception):
    """Аккаунт Telegram уже привязан к другому пользователю."""


def _now_iso(moment=None):
    return (moment or datetime.utcnow()).isoformat() + "Z"


def clean_username(value):
    """Имя пользователя Telegram ('@…' в Bot API без @, здесь — как есть)."""
    return str(value or "").lstrip("@").strip()[:USERNAME_MAX]


# ── Одноразовые коды привязки ────────────────────────────────────────────────

def issue_link_code(bucket, sub, created_by, ttl_sec=LINK_CODE_TTL_SEC):
    """Выдаёт одноразовый код привязки → (код, expires_at).

    В бакете — только хеш кода (sha256): открытого кода в хранилище нет.
    """
    for _ in range(WRITE_ATTEMPTS):
        code = secrets_mod.token_urlsafe(24)
        digest = hashlib.sha256(code.encode()).hexdigest()
        now = datetime.utcnow()
        expires_at = now + timedelta(seconds=ttl_sec)
        if create_json(bucket, p_telegram_code(digest),
                       {"sub": sub, "created_by": created_by,
                        "created_at": _now_iso(now), "expires_at": _now_iso(expires_at)}):
            return code, _now_iso(expires_at)
    raise StorageBusy()


def read_code(bucket, code):
    """Запись кода привязки {sub, created_at, expires_at} или None — код
    не выдавался. Неверный по форме код просто не находится."""
    if not isinstance(code, str) or not 0 < len(code) <= CODE_MAX:
        return None
    blob = bucket.blob(p_telegram_code(hashlib.sha256(code.encode()).hexdigest()))
    if not blob.exists():
        return None
    return json.loads(blob.download_as_text())


# ── Записи привязки ───────────────────────────────────────────────────────────

def read_link(bucket, sub):
    """Текущая версия записи привязки пользователя или None."""
    return read_state_record(bucket, p_telegram_link_manifest(sub))


def linked_sub(bucket, telegram_user_id):
    """Пользователь, к которому привязан аккаунт Telegram, или None.

    Аккаунт считается привязанным, только если обе записи linked и
    указывают друг на друга (design, решение 6).
    """
    index = read_state_record(bucket, p_telegram_account_manifest(telegram_user_id))
    if not index or index.get("status") != LINKED:
        return None
    sub = index.get("sub")
    link = read_link(bucket, sub) if sub else None
    if not link or link.get("status") != LINKED or \
            link.get("telegram_user_id") != telegram_user_id:
        return None
    return sub


def _not_linked_to_another(bucket, telegram_user_id, sub):
    """guard записи индекса аккаунта (решение 6): отказ, только если аккаунт
    занят по правилу привязки — обе записи linked и указывают друг на друга.
    «Хвост» в индексе прежнего аккаунта после прерванной перепривязки (его
    владелец уже на другом аккаунте) занятым не считается и перезаписывается.
    При гонке захват повторяется на свежей версии, и guard видит победителя."""
    def guard(prev):
        if prev is None or prev.get("status") != LINKED or prev.get("sub") == sub:
            return True
        owner = linked_sub(bucket, telegram_user_id)
        return owner in (None, sub)
    return guard


def link_account(bucket, telegram_user_id, username, code, created_by):
    """Привязывает аккаунт Telegram к пользователю по одноразовому коду →
    sub пользователя, к которому привязали.

    Порядок (design, решение 5): код найден и не истёк → отметки used нет →
    аккаунт не привязан к другому → создать used (проиграл гонку — код
    «уже использован») → индекс аккаунта (с guard) → запись пользователя →
    прежний аккаунт пользователя, если был, закрывается. Отказ до used
    код не сжигает.
    """
    record = read_code(bucket, code)
    if not record or not isinstance(record.get("sub"), str) or not record["sub"]:
        raise LinkCodeInvalid("unknown")
    sub = record["sub"]
    now = datetime.utcnow()
    try:
        expires = datetime.fromisoformat((record.get("expires_at") or "").replace("Z", "+00:00"))
        expires = expires.replace(tzinfo=None)      # все времена в записи — UTC
    except ValueError:
        expires = None
    if expires is None or now >= expires:
        raise LinkCodeInvalid("expired")
    digest = hashlib.sha256(code.encode()).hexdigest()
    if bucket.blob(p_telegram_code_used(digest)).exists():
        raise LinkCodeInvalid("used")
    owner = linked_sub(bucket, telegram_user_id)
    if owner and owner != sub:
        raise TelegramAccountInUse()
    # Отметка использования создаётся, только если её ещё нет: из двух
    # одновременных /start с одним кодом выигрывает один.
    if not create_json(bucket, p_telegram_code_used(digest),
                       {"telegram_user_id": telegram_user_id, "used_at": _now_iso(now)}):
        raise LinkCodeInvalid("used")

    previous = read_link(bucket, sub)
    reason = "relink" if previous and previous.get("status") == LINKED else "link"
    username = clean_username(username)
    _write_index(bucket, sub, telegram_user_id, created_by, reason)
    write_state_record(bucket, p_telegram_link_manifest(sub),
                       lambda v: p_telegram_link_ver(sub, v),
                       {"status": LINKED, "telegram_user_id": telegram_user_id,
                        "username": username, "linked_at": _now_iso(now)},
                       created_by, reason)
    old = previous.get("telegram_user_id") \
        if previous and previous.get("status") == LINKED else None
    if old and old != telegram_user_id:
        # Перепривязка: прежний аккаунт пользователя закрывается (спека
        # «Привязка другого аккаунта Telegram»).
        write_state_record(bucket, p_telegram_account_manifest(old),
                           lambda v: p_telegram_account_ver(old, v),
                           {"status": UNLINKED, "sub": sub}, created_by, "unlink")
    return sub


def _write_index(bucket, sub, telegram_user_id, created_by, reason):
    """Индекс аккаунта → linked; аккаунт, занятый другим, — отказ."""
    try:
        return write_state_record(
            bucket, p_telegram_account_manifest(telegram_user_id),
            lambda v: p_telegram_account_ver(telegram_user_id, v),
            {"status": LINKED, "sub": sub}, created_by, reason,
            guard=_not_linked_to_another(bucket, telegram_user_id, sub))
    except GuardRefused:
        raise TelegramAccountInUse() from None


def unlink_account(bucket, sub, created_by):
    """Логическая отвязка (design, решение 6): запись пользователя →
    unlinked, затем индекс её аккаунта → unlinked.

    Повтор отвязки не пишет версию. Разборы и реплики не трогаются.
    Возвращает прежнюю запись привязки или None, если привязки нет.
    """
    link = read_link(bucket, sub)
    if not link or link.get("status") != LINKED:
        return None
    telegram_user_id = link.get("telegram_user_id")
    write_state_record(bucket, p_telegram_link_manifest(sub),
                       lambda v: p_telegram_link_ver(sub, v),
                       {"status": UNLINKED,
                        "telegram_user_id": telegram_user_id,
                        "username": link.get("username"),
                        "linked_at": link.get("linked_at")},
                       created_by, "unlink")
    if telegram_user_id:
        write_state_record(bucket, p_telegram_account_manifest(telegram_user_id),
                           lambda v: p_telegram_account_ver(telegram_user_id, v),
                           {"status": UNLINKED, "sub": sub}, created_by, "unlink")
    return link
