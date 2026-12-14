"""Garmin Connect (#107): хранилище интеграции.

Записи подключения и согласия на обработку ИИ — версии (commit_version), как
прочие сущности. Остальное — служебные объекты, которые по исключению из
append-only (CLAUDE.md, спека versioned-storage) удаляются физически:
- токены пользователя (credentials.json) — зашифрованы ключом KMS, истории
  значений нет;
- карта «аккаунт Garmin → пользователь» (garmin/users/) — технический индекс;
- очередь уведомлений (tmp/garmin-inbox/) и скачанный FIT (tmp/garmin/).
Физическое удаление идёт только через _garmin_delete — его одного пропускает
сторож в tests/test_write_preconditions.py.

Сам Garmin (HTTP), KMS и Cloud Tasks — garmin_client; сценарии — garmin.
"""
import base64
import json
import secrets as secrets_mod
from datetime import datetime, timedelta

from google.api_core.exceptions import PreconditionFailed

from gcs_store import (GARMIN_INBOX, _load_json_objects, _read_json, commit_version,
                       create_json, create_unique_json, p_garmin_conn_manifest,
                       p_garmin_conn_ver, p_garmin_consent_manifest, p_garmin_consent_ver,
                       p_garmin_credentials, p_garmin_inbox, p_garmin_link,
                       p_garmin_links_dir, p_garmin_staged_fit, p_garmin_staging_dir,
                       p_garmin_user, update_json, version_chain)

NOT_CONNECTED = "not_connected"
CONNECTED = "connected"
PENDING = "pending"          # Garmin ещё не передал права (решение 13.14)
PAUSED = "paused"
NEEDS_RECONNECT = "needs_reconnect"
DISCONNECTED = "disconnected"
STATUSES = (CONNECTED, PENDING, PAUSED, NEEDS_RECONNECT, DISCONNECTED)

ACTIVITY_EXPORT = "ACTIVITY_EXPORT"
HISTORY_LIMIT = 50


class GarminAccountInUse(Exception):
    """Аккаунт Garmin уже подключён к другому пользователю."""


def _now():
    return datetime.utcnow().isoformat() + "Z"


def _garmin_delete(bucket, path):
    """Единственная точка физического удаления объектов Garmin. False — его
    уже нет (повторный запуск удаления безопасен)."""
    blob = bucket.blob(path)
    if not blob.exists():
        return False
    blob.delete()
    return True


def erase_prefix(bucket, prefix):
    """Физически удаляет все объекты под prefix → их число."""
    return sum(_garmin_delete(bucket, b.name) for b in bucket.list_blobs(prefix=prefix))


# ── Версионные записи: подключение и согласие ────────────────────────────────

def _write_record(bucket, manifest_path, ver_path, state, author, reason):
    """Новая версия записи со state → payload. Если текущая версия уже
    такая же, новая не пишется (повтор уведомления) и возвращается текущая."""
    def claim(version, current):
        prev = _read_json(bucket, ver_path(current)) if current else None
        if prev and all(prev.get(k) == v for k, v in state.items()):
            return {"current_version": current, "gcs_object_path": ver_path(current),
                    "updated_at": prev.get("created_at")}, prev
        now = _now()
        payload = {"version": version, "is_current": True, "created_at": now,
                   "created_by": author, "change_reason": reason,
                   "supersedes_version": current or None, **state}
        if not create_json(bucket, ver_path(version), payload):
            return None
        return {"current_version": version, "gcs_object_path": ver_path(version),
                "updated_at": now}, payload

    return commit_version(bucket, manifest_path, claim)


def _read_record(bucket, manifest_path):
    manifest = _read_json(bucket, manifest_path)
    return _read_json(bucket, manifest["gcs_object_path"]) if manifest else None


def _record_history(bucket, manifest_path, ver_path, limit=HISTORY_LIMIT):
    """Версии записи от старых к новой (только зафиксированные)."""
    manifest = _read_json(bucket, manifest_path)
    if not manifest:
        return []
    current = manifest["current_version"]
    numbers = list(range(max(1, current - limit + 1), current + 1))
    payloads = dict(zip(numbers, _load_json_objects(
        bucket, [ver_path(v) for v in numbers], skip_broken=True)))
    return [payloads[v] for v in reversed(version_chain(payloads, current))
            if isinstance(payloads[v], dict)]


def read_connection(bucket, sub):
    """Текущая версия подключения или None (не подключался)."""
    return _read_record(bucket, p_garmin_conn_manifest(sub))


def write_connection(bucket, sub, status, garmin_user_id, permissions, author, reason,
                     connected_at=None):
    """Переход подключения → версия. connected_at по умолчанию — из текущей
    версии (смена прав и пауза дату подключения не меняют)."""
    if connected_at is None:
        current = read_connection(bucket, sub) or {}
        connected_at = current.get("connected_at")
    state = {"status": status, "garmin_user_id": garmin_user_id,
             "permissions": sorted(set(permissions or [])), "connected_at": connected_at}
    return _write_record(bucket, p_garmin_conn_manifest(sub),
                         lambda v: p_garmin_conn_ver(sub, v), state, author, reason)


def connection_history(bucket, sub):
    return _record_history(bucket, p_garmin_conn_manifest(sub),
                           lambda v: p_garmin_conn_ver(sub, v))


def read_consent(bucket, sub):
    return _read_record(bucket, p_garmin_consent_manifest(sub))


def consent_granted(bucket, sub):
    """Согласие на обработку ИИ выдано. По умолчанию — нет."""
    return bool((read_consent(bucket, sub) or {}).get("granted"))


def write_consent(bucket, sub, granted, policy_revision, author):
    state = {"granted": bool(granted), "policy_revision": policy_revision}
    return _write_record(bucket, p_garmin_consent_manifest(sub),
                         lambda v: p_garmin_consent_ver(sub, v), state, author,
                         "согласие выдано" if granted else "согласие отозвано")


def consent_history(bucket, sub):
    return _record_history(bucket, p_garmin_consent_manifest(sub),
                           lambda v: p_garmin_consent_ver(sub, v))


# ── Токены ───────────────────────────────────────────────────────────────────

def save_credentials(bucket, sub, tokens, cipher):
    """Токены пользователя, зашифрованные cipher (KMS), — поверх прежних, с
    предусловием поколения. Истории значений нет намеренно."""
    sealed = base64.b64encode(cipher.encrypt(json.dumps(tokens).encode())).decode()
    # Срок refresh-токена — открыто: по нему статус needs_reconnect виден
    # без обращения к KMS. Сам срок секретом не является.
    record = {"ciphertext": sealed, "refresh_expires_at": tokens.get("refresh_expires_at"),
              "updated_at": _now()}

    def change(data):
        data.clear()
        data.update(record)
        return True

    update_json(bucket, p_garmin_credentials(sub), change, dict)


def credentials_refresh_expires_at(bucket, sub):
    return (_read_json(bucket, p_garmin_credentials(sub)) or {}).get("refresh_expires_at")


def read_credentials(bucket, sub, cipher):
    """Расшифрованные токены или None."""
    data = _read_json(bucket, p_garmin_credentials(sub))
    if not data or not data.get("ciphertext"):
        return None
    return json.loads(cipher.decrypt(base64.b64decode(data["ciphertext"])).decode())


def drop_credentials(bucket, sub):
    return _garmin_delete(bucket, p_garmin_credentials(sub))


# ── Карта «аккаунт Garmin → пользователь» ────────────────────────────────────

def garmin_user_sub(bucket, garmin_user_id):
    data = _read_json(bucket, p_garmin_user(garmin_user_id)) if garmin_user_id else None
    return (data or {}).get("sub")


def claim_garmin_user(bucket, garmin_user_id, sub):
    """Закрепляет аккаунт Garmin за sub. Создаётся с предусловием «объекта
    нет», поэтому из двух одновременных подключений одного аккаунта проходит
    одно. Занят другим — GarminAccountInUse."""
    if create_json(bucket, p_garmin_user(garmin_user_id), {"sub": sub, "created_at": _now()}):
        return
    if garmin_user_sub(bucket, garmin_user_id) != sub:
        raise GarminAccountInUse()


def release_garmin_user(bucket, garmin_user_id, sub):
    """Убирает карту, если она указывает на sub."""
    if garmin_user_id and garmin_user_sub(bucket, garmin_user_id) == sub:
        return _garmin_delete(bucket, p_garmin_user(garmin_user_id))
    return False


# ── Связи активностей Garmin с пробежками ────────────────────────────────────

def read_link(bucket, sub, activity_id):
    return _read_json(bucket, p_garmin_link(sub, activity_id))


def write_link(bucket, sub, activity_id, run_id, how):
    """Активность принята: пробежка создана (how=created) или найден дубль
    (how=matched). False — связь уже есть (повтор)."""
    return create_json(bucket, p_garmin_link(sub, activity_id),
                       {"run_id": run_id, "how": how, "created_at": _now()})


def list_links(bucket, sub):
    blobs = bucket.list_blobs(prefix=p_garmin_links_dir(sub))
    return [link for link in _load_json_objects(bucket, [b.name for b in blobs],
                                                skip_broken=True) if isinstance(link, dict)]


# ── Очередь уведомлений и скачанный FIT ──────────────────────────────────────

_INBOX_STAMP = "%Y%m%dT%H%M%S%f"


def put_inbox(bucket, item):
    """Элемент уведомления → имя объекта очереди."""
    def make():
        name = f"{datetime.utcnow().strftime(_INBOX_STAMP)}-{secrets_mod.token_hex(4)}"
        return p_garmin_inbox(name), {"name": name, "item": item}

    return create_unique_json(bucket, make)["name"]


def read_inbox(bucket, name):
    data = _read_json(bucket, p_garmin_inbox(name))
    return (data or {}).get("item") if data else None


def drop_inbox(bucket, name):
    return _garmin_delete(bucket, p_garmin_inbox(name))


def stale_inbox(bucket, older_than_sec, now=None):
    """Имена объектов очереди старше older_than_sec — задачи на них, видимо,
    не поставились."""
    edge = (now or datetime.utcnow()) - timedelta(seconds=older_than_sec)
    names = []
    for blob in bucket.list_blobs(prefix=GARMIN_INBOX):
        name = blob.name[len(GARMIN_INBOX):-len(".json")]
        try:
            stamp = datetime.strptime(name.split("-", 1)[0], _INBOX_STAMP)
        except ValueError:
            continue
        if stamp < edge:
            names.append(name)
    return names


def inbox_items_for(bucket, garmin_user_id):
    """Имена необработанных уведомлений аккаунта Garmin — для удаления."""
    names = []
    for blob in bucket.list_blobs(prefix=GARMIN_INBOX):
        data = _read_json(bucket, blob.name) or {}
        if (data.get("item") or {}).get("userId") == garmin_user_id:
            names.append(data.get("name") or blob.name[len(GARMIN_INBOX):-len(".json")])
    return names


def stage_fit(bucket, sub, activity_id, data):
    """FIT, скачанный по одноразовой ссылке, — сразу во временный объект:
    повтор задачи берёт его отсюда. Уже есть — не трогаем."""
    try:
        bucket.blob(p_garmin_staged_fit(sub, activity_id)).upload_from_string(
            data, content_type="application/octet-stream", if_generation_match=0)
    except PreconditionFailed:      # уже положен прошлой попыткой
        pass


def read_staged_fit(bucket, sub, activity_id):
    blob = bucket.blob(p_garmin_staged_fit(sub, activity_id))
    return blob.download_as_bytes() if blob.exists() else None


def drop_staged_fit(bucket, sub, activity_id):
    return erase_prefix(bucket, p_garmin_staging_dir(sub) + f"{activity_id}/")
