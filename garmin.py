"""Garmin Connect (#107): сценарии интеграции.

Подключение (OAuth2 PKCE: код меняется на токены здесь, с секретом
приложения), отключение, приём и разбор уведомлений Garmin, удаление данных
из Garmin по запросу пользователя. Хранилище — garmin_store, HTTP к Garmin и
Google Cloud — garmin_client. Решения — OpenSpec change
garmin-connect-integration (design.md).
"""
import logging
import re
import time
from datetime import datetime

from ai_coach_store import erase_garmin_ai
from config import (GARMIN_CLIENT_ID, GARMIN_DUPLICATE_DIST_SHARE, GARMIN_DUPLICATE_START_SEC,
                    GARMIN_INBOX_RETRY_SEC, GARMIN_MODE, GARMIN_REDIRECT_URI,
                    GARMIN_REFRESH_RENEW_DAYS, GARMIN_TASK_MAX_RETRIES)
from fit_parser import _fmt_pace, parse_fit_file
from garmin_client import (GarminAuthError, GarminClient, GarminError, KmsCipher,
                           TaskQueue, is_garmin_url)
from garmin_store import (ACTIVITY_EXPORT, CONNECTED, DISCONNECTED, NEEDS_RECONNECT,
                          NOT_CONNECTED, PAUSED, PENDING, _garmin_delete, claim_garmin_user,
                          connection_history, consent_granted, credentials_refresh_expires_at,
                          drop_credentials, drop_inbox, drop_staged_fit, erase_prefix,
                          garmin_user_sub, inbox_items_for, list_links, put_inbox,
                          read_connection, read_consent, read_credentials, read_inbox,
                          read_link, read_staged_fit, release_garmin_user, save_credentials,
                          stage_fit, stale_inbox, write_connection, write_consent, write_link)
from gcs_store import (create_json, p_garmin_audit, p_garmin_dir, p_garmin_link,
                       p_garmin_staging_dir, p_runs_dir)
from load import format_duration
from run_structure import guess_type
from storage import (GARMIN_TMP_PREFIX, SOURCE_GARMIN, drop_tmp_fit, forget_runs,
                     plan_for_date, read_athlete_profile, read_plans_index, read_runs, save_run,
                     write_parsed_fit_to_tmp)

# Беговые виды активностей Garmin (документация программы, список видов).
RUNNING_TYPES = frozenset({
    "RUNNING", "INDOOR_RUNNING", "OBSTACLE_RUN", "STREET_RUNNING", "TRACK_RUNNING",
    "TRAIL_RUNNING", "TREADMILL_RUNNING", "ULTRA_RUN", "VIRTUAL_RUN"})
# Виды уведомлений, которые включены в портале (решение 1 design.md).
NOTICE_KINDS = ("activityFiles", "deregistrations", "userPermissionsChange")
AUTHOR = "garmin"
ACCESS_MARGIN_SEC = 60


class Services:
    """Внешние зависимости сценариев: Garmin, KMS, очередь. Тесты
    подставляют заглушки через garmin.services."""

    def __init__(self, client=None, cipher=None, queue=None, clock=time.time):
        self._client, self._cipher, self._queue = client, cipher, queue
        self.clock = clock

    @property
    def client(self):
        if self._client is None:
            self._client = GarminClient()
        return self._client

    @property
    def cipher(self):
        if self._cipher is None:
            self._cipher = KmsCipher()
        return self._cipher

    @property
    def queue(self):
        if self._queue is None:
            self._queue = TaskQueue()
        return self._queue


_SERVICES = Services()


def services():
    return _SERVICES


def _iso(ts):
    return datetime.utcfromtimestamp(ts).isoformat() + "Z"


# ── Режим выпуска ────────────────────────────────────────────────────────────

def mode():
    return GARMIN_MODE if GARMIN_MODE in ("off", "admin", "all") else "off"


def available_to(user):
    """Блок Garmin и маршруты подключения доступны пользователю."""
    return mode() == "all" or (mode() == "admin" and user.get("role") == "admin")


# ── Статус ───────────────────────────────────────────────────────────────────

def status(bucket, sub, now=None, svc=None, resolve=True):
    """Статус для GET /garmin — без токенов. В pending (решение 13.14) права
    один раз переспрашиваются у Garmin (resolve=False — без этого)."""
    conn = read_connection(bucket, sub)
    if resolve and (conn or {}).get("status") == PENDING:
        conn = _resolve_pending(bucket, sub, conn, svc or services())
    consent = read_consent(bucket, sub) or {}
    state = (conn or {}).get("status") or NOT_CONNECTED
    if state in (CONNECTED, PENDING, PAUSED) and _refresh_expired(bucket, sub, now):
        state = NEEDS_RECONNECT
    return {
        "status": state,
        "connected_at": (conn or {}).get("connected_at") if state != NOT_CONNECTED else None,
        "activity_export": ACTIVITY_EXPORT in ((conn or {}).get("permissions") or []),
        "ai_consent": bool(consent.get("granted")),
        "ai_consent_policy": consent.get("policy_revision"),
        "client_id": GARMIN_CLIENT_ID,
        "redirect_uri": GARMIN_REDIRECT_URI,
    }


def _refresh_expired(bucket, sub, now=None):
    """Срок refresh-токена истёк (виден без расшифровки)."""
    expires = credentials_refresh_expires_at(bucket, sub)
    return bool(expires) and expires <= (now if now is not None else time.time())


# ── Подключение ──────────────────────────────────────────────────────────────

def _state_for(permissions):
    return CONNECTED if ACTIVITY_EXPORT in permissions else PAUSED


def _permissions_or_none(svc, access_token):
    """Права пользователя; None — Garmin их ещё не отдаёт (403 сразу после
    выдачи токена, решение 13.14)."""
    try:
        return svc.client.permissions(access_token)
    except GarminError as exc:
        if exc.step == "permissions" and exc.status == 403:
            return None
        raise


def connect(bucket, sub, code, code_verifier, svc=None):
    """Меняет код на токены, закрепляет аккаунт Garmin и пишет подключение.
    Аккаунт занят другим — GarminAccountInUse (ничего не меняется);
    обмен не удался — GarminError. Прав ещё нет — статус pending.

    Порядок (решение 13.9): закрепить новый аккаунт → токены → подключение →
    и только потом освободить прежний аккаунт: сбой посередине не оставляет
    пользователя без карты на текущий аккаунт."""
    svc = svc or services()
    tokens = svc.client.exchange_code(code, code_verifier, GARMIN_REDIRECT_URI)
    garmin_id = svc.client.user_id(tokens["access_token"])
    permissions = _permissions_or_none(svc, tokens["access_token"])
    claim_garmin_user(bucket, garmin_id, sub)
    previous = read_connection(bucket, sub) or {}
    save_credentials(bucket, sub, {**tokens, "garmin_user_id": garmin_id}, svc.cipher)
    if permissions is None:
        logging.warning("garmin: права ещё не выданы, подключение ждёт их (pending)")
        state, permissions = PENDING, []
    else:
        state = _state_for(permissions)
    conn = write_connection(bucket, sub, state, garmin_id, permissions, author="athlete",
                            reason="подключение", connected_at=_iso(svc.clock()))
    old_id = previous.get("garmin_user_id")
    if old_id and old_id != garmin_id:
        release_garmin_user(bucket, old_id, sub)
    return conn


def _resolve_pending(bucket, sub, conn, svc):
    """pending → connected / paused, если Garmin уже отдаёт права. Иначе
    подключение остаётся как есть (ждём уведомления о смене прав)."""
    try:
        permissions = _permissions_or_none(svc, _access_token(bucket, sub, svc))
    except Exception:
        logging.warning("garmin: права для pending не получены", exc_info=True)
        return read_connection(bucket, sub)
    if permissions is None:
        return conn
    latest = read_connection(bucket, sub) or {}
    if latest.get("status") != PENDING:        # успело уведомление
        return latest
    return write_connection(bucket, sub, _state_for(permissions), conn.get("garmin_user_id"),
                            permissions, author=AUTHOR, reason="права получены")


def _current_account(bucket, sub, garmin_user_id):
    """Подключение пользователя, если уведомление про его текущий аккаунт
    Garmin (решение 13.9); иначе None."""
    conn = read_connection(bucket, sub) or {}
    if garmin_user_id and conn.get("garmin_user_id") not in (None, str(garmin_user_id)):
        return None
    return conn


def _mark_needs_reconnect(bucket, sub):
    conn = read_connection(bucket, sub) or {}
    if conn.get("status") in (CONNECTED, PENDING, PAUSED):
        write_connection(bucket, sub, NEEDS_RECONNECT, conn.get("garmin_user_id"),
                         conn.get("permissions"), author=AUTHOR, reason="доступ истёк")


def _access_token(bucket, sub, svc):
    """Действующий access-токен; истёк — обновляется по refresh-токену.
    Refresh отклонён — статус needs_reconnect и GarminAuthError."""
    tokens = read_credentials(bucket, sub, svc.cipher)
    if not tokens:
        raise GarminAuthError(None, "no garmin credentials")
    if tokens.get("access_expires_at", 0) > svc.clock() + ACCESS_MARGIN_SEC:
        return tokens["access_token"]
    return _refresh(bucket, sub, tokens, svc)["access_token"]


def _refresh(bucket, sub, tokens, svc):
    """Обновление по refresh-токену. Отказ Garmin — сначала перечитываем
    токены: параллельная задача могла уже обновить их, и Garmin отверг
    устаревший refresh-токен (решение 13.8). needs_reconnect — только когда
    отклонён текущий."""
    try:
        fresh = svc.client.refresh(tokens["refresh_token"])
    except GarminAuthError:
        latest = read_credentials(bucket, sub, svc.cipher)
        if latest and latest.get("refresh_token") != tokens.get("refresh_token"):
            return latest
        _mark_needs_reconnect(bucket, sub)
        raise
    fresh = {**tokens, **fresh}
    save_credentials(bucket, sub, fresh, svc.cipher)
    return fresh


def renew_refresh_if_old(bucket, sub, svc=None):
    """Продлевает refresh-токен старше GARMIN_REFRESH_RENEW_DAYS (решение 3).
    True — продлён."""
    svc = svc or services()
    tokens = read_credentials(bucket, sub, svc.cipher)
    if not tokens:
        return False
    age = svc.clock() - tokens.get("refresh_issued_at", 0)
    if age < GARMIN_REFRESH_RENEW_DAYS * 86400:
        return False
    try:
        _refresh(bucket, sub, tokens, svc)
    except GarminError:
        logging.warning("garmin: refresh-токен не продлён")
        return False
    return True


# ── Отключение ───────────────────────────────────────────────────────────────

def _forget(bucket, sub, conn, author, reason):
    """Удалить токены и карту, версия disconnected."""
    garmin_id = (conn or {}).get("garmin_user_id")
    drop_credentials(bucket, sub)
    release_garmin_user(bucket, garmin_id, sub)
    if conn and conn.get("status") != DISCONNECTED:
        write_connection(bucket, sub, DISCONNECTED, garmin_id, [], author=author,
                         reason=reason)


def disconnect(bucket, sub, svc=None, author="athlete"):
    """Снять регистрацию у Garmin, удалить токены, версия disconnected.
    → {"garmin_unreachable": bool}: True — у Garmin снять не вышло, отключено
    только у нас (подсказка убрать приложение в Garmin Connect)."""
    svc = svc or services()
    conn = read_connection(bucket, sub)
    unreachable = False
    if conn and conn.get("status") != DISCONNECTED:
        # Любой сбой — Garmin, KMS (таймаут, битый шифротекст) — не мешает
        # отключиться у нас (решение 13.4)
        try:
            svc.client.delete_registration(_access_token(bucket, sub, svc))
        except Exception:
            logging.warning("garmin: регистрацию у Garmin снять не удалось", exc_info=True)
            unreachable = True
    _forget(bucket, sub, conn, author, "отключение")
    return {"garmin_unreachable": unreachable}


# Провайдеры, которым можно отдавать данные Garmin (спека llm-config): их
# условия API не допускают обучения моделей на запросах.
GARMIN_AI_PROVIDERS = ("anthropic", "openai")


def ai_permission(bucket, sub, provider):
    """(можно ли данные Garmin модели, причина отказа: consent | provider)."""
    if not consent_granted(bucket, sub):
        return False, "consent"
    if provider not in GARMIN_AI_PROVIDERS:
        return False, "provider"
    return True, None


def set_ai_consent(bucket, sub, granted, policy_revision):
    return write_consent(bucket, sub, granted, policy_revision, author="athlete")


# ── Приём уведомлений ────────────────────────────────────────────────────────

def accept_push(bucket, body, svc=None):
    """Сохраняет элементы уведомления в очередь и ставит задачи → их число.
    Задача не поставилась — элемент остаётся: его подберёт следующий приём."""
    svc = svc or services()
    names = []
    for kind in NOTICE_KINDS:
        items = body.get(kind) if isinstance(body, dict) else None
        for item in items if isinstance(items, list) else []:
            if isinstance(item, dict):
                names.append(put_inbox(bucket, {**item, "kind": kind}))
    for name in names + [n for n in stale_inbox(bucket, GARMIN_INBOX_RETRY_SEC)
                         if n not in names]:
        try:
            svc.queue.enqueue(name)
        except Exception:
            logging.exception("garmin: задача на %s не поставлена", name)
    return len(names)


def process(bucket, inbox_name, svc=None, retries=0):
    """Разбор одного уведомления из очереди. Ошибка — исключение: Cloud Tasks
    повторит задачу, объект очереди останется. Успех — объект удаляется.
    retries — сколько раз задачу уже повторяли: после GARMIN_TASK_MAX_RETRIES
    элемент отбрасывается с записью в журнал (решение 13.7)."""
    svc = svc or services()
    item = read_inbox(bucket, inbox_name)
    if item is None:
        return "gone"
    kind = item.get("kind")
    try:
        if kind == "activityFiles":
            outcome = process_activity_file(bucket, item, svc)
        elif kind == "deregistrations":
            outcome = deregistered(bucket, item.get("userId"))
        elif kind == "userPermissionsChange":
            outcome = permissions_changed(bucket, item.get("userId"), item.get("permissions"))
        else:
            outcome = "ignored"
    except Exception:
        if retries < GARMIN_TASK_MAX_RETRIES:
            raise
        logging.warning("garmin: уведомление %s отброшено после %d повторов",
                        kind, retries, exc_info=True)
        _drop_item_files(bucket, item)
        outcome = "gave_up"
    drop_inbox(bucket, inbox_name)
    return outcome


def _drop_item_files(bucket, item):
    """Скачанный FIT отброшенного уведомления — тоже прочь (временные данные)."""
    sub = garmin_user_sub(bucket, item.get("userId"))
    activity_id = str(item.get("activityId") or item.get("summaryId") or "")
    if sub and activity_id:
        drop_staged_fit(bucket, sub, activity_id)


def deregistered(bucket, garmin_user_id):
    """Garmin сообщил о снятии регистрации: то же, что отключение, без
    обращения к Garmin."""
    sub = garmin_user_sub(bucket, garmin_user_id)
    conn = _current_account(bucket, sub, garmin_user_id) if sub else None
    if conn is None:
        return "unknown_user"
    _forget(bucket, sub, conn or None, AUTHOR, "снятие регистрации в Garmin")
    return "disconnected"


def permissions_changed(bucket, garmin_user_id, permissions):
    sub = garmin_user_sub(bucket, garmin_user_id)
    conn = _current_account(bucket, sub, garmin_user_id) if sub else None
    if conn is None:
        return "unknown_user"
    if conn.get("status") not in (CONNECTED, PENDING, PAUSED):
        return "skipped"
    permissions = [p for p in permissions or [] if isinstance(p, str)]
    state = _state_for(permissions)
    write_connection(bucket, sub, state, garmin_user_id, permissions, author=AUTHOR,
                     reason="смена прав в Garmin")
    return state


# ── Файл активности → пробежка ───────────────────────────────────────────────

def _start_seconds(value):
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").timestamp()
    except (TypeError, ValueError):
        return None


def find_duplicate(runs, date, dist, start_time):
    """(id пробежки-дубля, id возможного дубля) среди активных пробежек.

    Дубль — пробежка с временем старта FIT в пределах
    GARMIN_DUPLICATE_START_SEC. Возможный дубль — пробежка без времени старта
    той же даты с дистанцией в пределах GARMIN_DUPLICATE_DIST_SHARE."""
    start = _start_seconds(start_time)
    maybe = None
    for run in runs:
        if not isinstance(run, dict) or run.get("deleted"):
            continue
        other = _start_seconds(run.get("start_time"))
        if other is not None:
            if start is not None and abs(other - start) <= GARMIN_DUPLICATE_START_SEC:
                return run.get("id"), None
            continue
        if maybe is None and run.get("date") == date and dist:
            try:
                theirs = float(run.get("dist") or 0)
            except (TypeError, ValueError):
                continue
            if theirs and abs(theirs - dist) <= GARMIN_DUPLICATE_DIST_SHARE * dist:
                maybe = run.get("id")
    return None, maybe


def _new_run_id(svc):
    return int(svc.clock() * 1000)


DEVICE_MAX_LEN = 80


def source_label(run):
    """Подпись «Garmin [модель]» для пробежки из Garmin (garmin-attribution-
    coach-runs, решение 1): None — не из Garmin; модель неизвестна — «Garmin»;
    модель уже начинается со слова «Garmin» (без учёта регистра) — как есть;
    иначе «Garmin <модель>». Правило то же, что у garminSourceLabel в app.js —
    общий тест ловит расхождение."""
    if not isinstance(run, dict) or run.get("source") != SOURCE_GARMIN:
        return None
    device = run.get("device")
    device = device.strip() if isinstance(device, str) else ""
    if not device:
        return "Garmin"
    if re.match(r"^garmin(\s|$)", device, re.IGNORECASE):
        return device
    return "Garmin " + device


def device_name(item):
    """Модель устройства из уведомления Garmin (deviceName) для атрибуции
    «Garmin [модель]»; пустая или не строка — None (решение 1
    garmin-brand-attribution)."""
    value = item.get("deviceName")
    if not isinstance(value, str):
        return None
    value = " ".join(value.split())[:DEVICE_MAX_LEN].strip()
    return value or None


def process_activity_file(bucket, item, svc):
    """Решение 6 design.md. → что сделано: created / matched / already / skipped_*."""
    sub = garmin_user_sub(bucket, item.get("userId"))
    conn = _current_account(bucket, sub, item.get("userId")) if sub else None
    if conn is None:
        return "unknown_user"
    if conn.get("status") != CONNECTED or ACTIVITY_EXPORT not in (conn.get("permissions") or []):
        return "skipped_status"
    if item.get("activityType") not in RUNNING_TYPES or \
            str(item.get("fileType") or "").upper() != "FIT":
        return "skipped_kind"
    activity_id = str(item.get("activityId") or item.get("summaryId") or "")
    if not activity_id.replace("-", "").isalnum():
        return "skipped_kind"

    link = read_link(bucket, sub, activity_id)
    if link and (link.get("how") == "matched" or _run_exists(bucket, sub, link.get("run_id"))):
        drop_staged_fit(bucket, sub, activity_id)
        return "already"

    fit = read_staged_fit(bucket, sub, activity_id)
    if fit is None:
        url = item.get("callbackURL")
        if not is_garmin_url(url):
            return "skipped_kind"
        try:
            fit = svc.client.download(url, _access_token(bucket, sub, svc))
        except GarminError as exc:
            if exc.status == 410:           # ссылку уже использовали или она истекла
                logging.warning("garmin: файл активности больше недоступен")
                return "file_gone"
            if exc.step == "download" and exc.status in (403, 404):
                # Повтор не поможет — отбрасываем (решение 13.7)
                logging.warning("garmin: Garmin отказал в файле активности: статус=%s",
                                exc.status)
                return "file_unavailable"
            raise
        stage_fit(bucket, sub, activity_id, fit)

    try:
        parsed = parse_fit_file(fit)
    except Exception:
        # Разбор детерминирован: повтор даст ту же ошибку (решение 13.7)
        logging.warning("garmin: FIT активности не разбирается", exc_info=True)
        drop_staged_fit(bucket, sub, activity_id)
        return "skipped_broken"
    summary = parsed.get("summary") or {}
    if not summary.get("dist_km") or not parsed.get("date"):
        drop_staged_fit(bucket, sub, activity_id)
        return "skipped_empty"

    recent = read_runs(bucket, sub)
    duplicate, maybe = find_duplicate(recent, parsed["date"],
                                      summary.get("dist_km"), summary.get("start_time"))
    if link:
        run_id = link["run_id"]             # прошлая попытка закрепила id, но не дописала
    else:
        if duplicate is not None:
            write_link(bucket, sub, activity_id, duplicate, "matched")
            drop_staged_fit(bucket, sub, activity_id)
            return "matched"
        # Связь пишется до пробежки и закрепляет её id: повтор задачи или
        # параллельная обработка того же уведомления пишут ту же пробежку.
        run_id = _new_run_id(svc)
        if not write_link(bucket, sub, activity_id, run_id, "created"):
            run_id = (read_link(bucket, sub, activity_id) or {}).get("run_id", run_id)

    token = write_parsed_fit_to_tmp(bucket, sub, fit, parsed, prefix=GARMIN_TMP_PREFIX)
    index = read_plans_index(bucket, sub)
    try:
        profile = read_athlete_profile(bucket, sub)[0]
        kind = guess_type(parsed, parsed["date"], summary["dist_km"],
                          profile.get("long_run_day"), recent)
    except Exception:
        logging.warning("garmin: не удалось определить тип пробежки", exc_info=True)
        kind = "easy"
    run = {"id": run_id, "date": parsed["date"], "dist": summary.get("dist_km"),
           "type": kind, "feel": None,
           "time": format_duration(summary.get("duration_sec")),
           "pace": _fmt_pace(summary.get("avg_pace_sec_per_km")),
           "hr": summary.get("avg_hr"), "notes": ""}
    try:
        save_run(bucket, sub, run, fit_token=token, change_reason="из Garmin",
                 created_by=AUTHOR, author=AUTHOR,
                 default_plan=lambda day: plan_for_date(bucket, sub, index, day),
                 origin={"source": SOURCE_GARMIN, "garmin_activity_id": activity_id,
                         "possible_duplicate_of": maybe, "device": device_name(item)})
    finally:
        # Копия с GPS-треком не должна пережить сбой (решение 13.5); после
        # удачного save_run её уже нет — перенесена в версию пробежки
        drop_tmp_fit(bucket, sub, token)
    drop_staged_fit(bucket, sub, activity_id)
    if _erased_meanwhile(bucket, sub, item.get("userId")):
        _drop_run_from_garmin(bucket, sub, run_id, activity_id)
        logging.warning("garmin: подключение исчезло во время разбора — пробежка убрана")
        return "erased_meanwhile"
    renew_refresh_if_old(bucket, sub, svc)
    return "created"


def _erased_meanwhile(bucket, sub, garmin_user_id):
    """Пока сохраняли пробежку, удаление (или отключение) успело пройти:
    аккаунт Garmin больше не ведёт к пользователю (решение 13.6а)."""
    return garmin_user_sub(bucket, garmin_user_id) != sub or \
        (read_connection(bucket, sub) or {}).get("status") != CONNECTED


def _drop_run_from_garmin(bucket, sub, run_id, activity_id):
    """Физически убрать только что созданную пробежку из Garmin и её связь."""
    erase_prefix(bucket, f"{p_runs_dir(sub)}{run_id}/")
    forget_runs(bucket, sub, {run_id})
    _garmin_delete(bucket, p_garmin_link(sub, activity_id))


def _run_exists(bucket, sub, run_id):
    return any(isinstance(r, dict) and r.get("id") == run_id for r in read_runs(bucket, sub))


# ── Удаление данных из Garmin (решение 7) ────────────────────────────────────

def erase(bucket, sub, author, svc=None):
    """Отключить и физически удалить всё, что пришло из Garmin → счётчики.

    Пробежки с source garmin — все версии и файлы; ручные пробежки, даже
    связанные с активностью Garmin как дубль, остаются. Затем связи,
    очередь и временный FIT, реплики и факты памяти ИИ-тренера с данными
    Garmin, записи подключения и согласия. Аудит — без данных Garmin.
    Повторный запуск безопасен: удаляет оставшееся."""
    svc = svc or services()
    garmin_ids = {h.get("garmin_user_id") for h in connection_history(bucket, sub)
                  if h.get("garmin_user_id")}
    disconnected = disconnect(bucket, sub, svc, author=author)

    run_ids = {r.get("id") for r in read_runs(bucket, sub)
               if isinstance(r, dict) and r.get("source") == SOURCE_GARMIN}
    run_ids |= {link.get("run_id") for link in list_links(bucket, sub)
                if link.get("how") == "created"}
    run_ids = {rid for rid in run_ids if isinstance(rid, int)}
    run_objects = sum(erase_prefix(bucket, f"{p_runs_dir(sub)}{rid}/") for rid in run_ids)
    forget_runs(bucket, sub, run_ids)

    inbox = 0
    for garmin_id in garmin_ids:
        inbox += sum(drop_inbox(bucket, name) for name in inbox_items_for(bucket, garmin_id))
        release_garmin_user(bucket, garmin_id, sub)
    staged = erase_prefix(bucket, p_garmin_staging_dir(sub))
    staged += erase_prefix(bucket, f"tmp/{sub}/{GARMIN_TMP_PREFIX}")    # решение 13.5
    ai = erase_garmin_ai(bucket, sub, _garmin_delete, run_ids=run_ids)
    records = erase_prefix(bucket, p_garmin_dir(sub))   # подключение, согласие, связи, токены

    stamp = datetime.utcnow().strftime("%Y%m%dT%H%M%S%f")
    counts = {"runs": len(run_ids), "run_objects": run_objects, "inbox": inbox,
              "staged": staged, "garmin_records": records, **ai}
    create_json(bucket, p_garmin_audit(sub, stamp),
                {"event": "garmin_erase", "at": datetime.utcnow().isoformat() + "Z",
                 "by": author, "counts": counts})
    return {"erased": counts, **disconnected}
