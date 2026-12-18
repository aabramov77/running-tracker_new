"""Нижний слой хранения: клиент GCS, пути объектов, запись с предусловием,
версии, чтение JSON, ветки сообщений.

Ничего не знает о доменах: на вход — bucket, путь или префикс и колбэки, на
выход — данные. Доменный код (storage.py и модули, вынесенные из него по #103)
зависит от этого модуля, а он — только от библиотеки GCS.
"""
import json
import secrets as secrets_mod
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

from google.api_core.exceptions import NotFound, PreconditionFailed
from google.cloud import storage as gcs


def get_storage_client():
    return gcs.Client()


# ── Per-user path builders (единственная точка построения путей) ──────────────
# Правило: ни одна data-функция не обращается к bucket без sub. Все пути — через p_*.

def upfx(sub):                 return f"users/{sub}/"
def p_runs(sub):               return f"{upfx(sub)}runs.json"
def p_races(sub):              return f"{upfx(sub)}races.json"
def p_plans_index(sub):        return f"{upfx(sub)}plans/index.json"
def p_plan_manifest(sub, pid): return f"{upfx(sub)}plans/{pid}/manifest.json"
def p_plan_ver(sub, pid, v):   return f"{upfx(sub)}plans/{pid}/v{v}/plan.json"
# Правка карточки гонки (#60): событие с прежними и новыми значениями
def p_plan_meta_prefix(sub, pid):     return f"{upfx(sub)}plans/{pid}/meta/"
def p_plan_meta_event(sub, pid, eid): return f"{p_plan_meta_prefix(sub, pid)}{eid}.json"
# Одиночный план до #25 — только для ленивой миграции
def p_singleplan_manifest(sub): return f"{upfx(sub)}plan/manifest.json"
def p_singleplan_ver(sub, v):   return f"{upfx(sub)}plan/v{v}/plan.json"
def p_advice_manifest(sub):    return f"{upfx(sub)}advice/manifest.json"
def p_advice_ver(sub, v):      return f"{upfx(sub)}advice/v{v}/recommendation.json"
def p_advice_usage(sub):       return f"{upfx(sub)}advice/usage.json"
def p_profile(sub):            return f"{upfx(sub)}profile.json"   # legacy: гонка до #25
def p_athlete_manifest(sub):   return f"{upfx(sub)}athlete/manifest.json"
def p_athlete_ver(sub, v):     return f"{upfx(sub)}athlete/v{v}/profile.json"
# Пробежка и старт — сущности с версиями (#75); runs.json и races.json —
# производный индекс их текущих версий. Манифест пробежки общий с деталями FIT.
def p_runs_dir(sub):           return f"{upfx(sub)}runs/"
def p_run_manifest(sub, rid):  return f"{p_runs_dir(sub)}{rid}/manifest.json"
def p_run_ver(sub, rid, v):    return f"{p_runs_dir(sub)}{rid}/v{v}/run.json"
def p_run_fit(sub, rid, v=1):     return f"{p_runs_dir(sub)}{rid}/v{v}/activity.fit"
def p_run_details(sub, rid, v=1): return f"{p_runs_dir(sub)}{rid}/v{v}/details.json"
def p_races_dir(sub):          return f"{upfx(sub)}races/"
def p_race_manifest(sub, rid): return f"{p_races_dir(sub)}{rid}/manifest.json"
def p_race_ver(sub, rid, v):   return f"{p_races_dir(sub)}{rid}/v{v}/race.json"
# Кэш гистограмм пульса и скорости по пробежкам (#66): производное от FIT,
# не бизнес-запись — восстанавливается целиком, поэтому перезаписывается.
def p_run_hist(sub):           return f"{upfx(sub)}derived/run_hist.json"
def p_tmp_fit(sub, token):     return f"tmp/{sub}/{token}/activity.fit"
def p_tmp_details(sub, token): return f"tmp/{sub}/{token}/details.json"
# Чат с тренером (#44) — в namespace спортсмена, ветка на каждого тренера
def p_chat_prefix(athlete, coach):      return f"{upfx(athlete)}coach_chat/{coach}/m/"
def p_chat_msg(athlete, coach, msg_id): return f"{p_chat_prefix(athlete, coach)}{msg_id}.json"
def p_chat_read(athlete, coach, role):  return f"{upfx(athlete)}coach_chat/{coach}/read/{role}.json"
# Разборы с ИИ-тренером (#46): ветка и её сообщения — в namespace спортсмена.
def p_ai_root(sub):                return f"{upfx(sub)}ai_coach/t/"
def p_ai_thread(sub, tid):         return f"{p_ai_root(sub)}{tid}/thread.json"
def p_ai_archived(sub, tid):       return f"{p_ai_root(sub)}{tid}/archived.json"
def p_ai_msg_prefix(sub, tid):     return f"{p_ai_root(sub)}{tid}/m/"
def p_ai_msg(sub, tid, msg_id):    return f"{p_ai_msg_prefix(sub, tid)}{msg_id}.json"
def p_ai_applied_prefix(sub, tid): return f"{p_ai_root(sub)}{tid}/applied/"
def p_ai_applied(sub, tid, msg_id): return f"{p_ai_applied_prefix(sub, tid)}{msg_id}.json"
# Память ИИ-тренера (#80): один документ с версиями, общий для всех разборов.
def p_ai_memory_manifest(sub):     return f"{upfx(sub)}ai_coach/memory/manifest.json"
def p_ai_memory_ver(sub, v):       return f"{upfx(sub)}ai_coach/memory/v{v}/memory.json"
# Garmin Connect (#107). Подключение и согласие — версии; токены, карта
# аккаунтов, очередь и временный FIT — служебные объекты, удаляются физически
# (исключение в CLAUDE.md и спеке versioned-storage).
def p_garmin_dir(sub):                  return f"{upfx(sub)}garmin/"
def p_garmin_conn_manifest(sub):        return f"{p_garmin_dir(sub)}connection/manifest.json"
def p_garmin_conn_ver(sub, v):          return f"{p_garmin_dir(sub)}connection/v{v}/connection.json"
def p_garmin_consent_manifest(sub):     return f"{p_garmin_dir(sub)}ai_consent/manifest.json"
def p_garmin_consent_ver(sub, v):       return f"{p_garmin_dir(sub)}ai_consent/v{v}/consent.json"
def p_garmin_credentials(sub):          return f"{p_garmin_dir(sub)}credentials.json"
def p_garmin_links_dir(sub):            return f"{p_garmin_dir(sub)}activities/"
def p_garmin_link(sub, activity_id):    return f"{p_garmin_links_dir(sub)}{activity_id}.json"
def p_garmin_user(garmin_user_id):      return f"garmin/users/{garmin_user_id}.json"
GARMIN_INBOX = "tmp/garmin-inbox/"
def p_garmin_inbox(name):               return f"{GARMIN_INBOX}{name}.json"
def p_garmin_staging_dir(sub):          return f"tmp/garmin/{sub}/"
def p_garmin_staged_fit(sub, activity_id): return f"{p_garmin_staging_dir(sub)}{activity_id}/activity.fit"
def p_garmin_audit(sub, stamp):         return f"{upfx(sub)}audit/garmin-erase-{stamp}.json"

# Legacy (глобальные, до multi-user) — только для миграции/ленивого fallback
LEGACY_RUNS = "runs.json"
LEGACY_RACES = "races.json"
LEGACY_PLAN_MANIFEST = "plan/manifest.json"
LEGACY_ADVICE_MANIFEST = "advice/manifest.json"
def legacy_run_manifest(rid): return f"runs/{rid}/manifest.json"
def legacy_run_fit(rid):      return f"runs/{rid}/v1/activity.fit"


# Пользовательское соглашение (#111): принятие редакции — версии записи.
def p_terms_manifest(sub):              return f"{upfx(sub)}terms/manifest.json"
def p_terms_ver(sub, v):                return f"{upfx(sub)}terms/v{v}/acceptance.json"


# Telegram (#43). Привязка пользователя и обратный индекс аккаунта —
# версионные записи; одноразовые коды привязки лежат по хешу кода и не
# удаляются: открытого кода в них нет, устаревший ничего не даёт.
def p_telegram_link_manifest(sub):       return f"{upfx(sub)}telegram/link/manifest.json"
def p_telegram_link_ver(sub, v):         return f"{upfx(sub)}telegram/link/v{v}/link.json"
def p_telegram_account_manifest(tg):     return f"telegram/accounts/{tg}/manifest.json"
def p_telegram_account_ver(tg, v):       return f"telegram/accounts/{tg}/v{v}/account.json"
def p_telegram_code_dir(code_hash):      return f"telegram/link-codes/{code_hash}/"
def p_telegram_code(code_hash):          return f"{p_telegram_code_dir(code_hash)}code.json"
def p_telegram_code_used(code_hash):     return f"{p_telegram_code_dir(code_hash)}used.json"


# ── Запись в GCS (#35) ────────────────────────────────────────────────────────
#
# Каждая запись идёт с предусловием по поколению объекта (if_generation_match),
# поэтому одновременные запросы не затирают друг друга. Способов три:
#   create_json    — новый неизменяемый объект; если он уже есть, его не трогаем;
#   update_json    — изменяемый объект: «прочитал — поправил — записал», а если
#                    его успели изменить, то заново на свежих данных;
#   commit_version — новая версия сущности: объекты версии и манифест.
# Без предусловия пишутся только временные tmp/ — это проверяет
# tests/test_write_preconditions.py.

WRITE_ATTEMPTS = 8
VERSION_SLOT_ATTEMPTS = 16   # столько занятых номеров подряд пропускает commit_version


class StorageBusy(Exception):
    """Объект не удалось записать: его всё время меняют параллельные запросы."""


class VersionStale(Exception):
    """Правка сделана поверх версии, которая уже не текущая."""


class GuardRefused(Exception):
    """guard(prev) не прошла: запись прервана, ничего не записано (#43).

    prev — версия, которую новая должна была заменить (None — записи не
    было): проверка «не занято другим» смотрит именно на неё."""

    def __init__(self, prev=None):
        super().__init__("state guard refused")
        self.prev = prev


def _dumps(obj):
    return json.dumps(obj, ensure_ascii=False, indent=2, default=str)


def create_json(bucket, path, obj):
    """Пишет объект, только если его ещё нет. False — он уже есть: его не
    трогаем, а что это значит (повтор, чужая запись), решает вызывающий."""
    try:
        bucket.blob(path).upload_from_string(
            _dumps(obj), content_type="application/json", if_generation_match=0)
    except PreconditionFailed:
        return False
    return True


def create_unique_json(bucket, make):
    """create_json для объекта со случайной частью в имени. make() даёт
    (путь, объект); имя совпало с уже существующим — make() зовётся заново."""
    for _ in range(WRITE_ATTEMPTS):
        path, obj = make()
        if create_json(bucket, path, obj):
            return obj
    raise StorageBusy()


def copy_once(bucket, src_blob, dst_path):
    """Копия объекта, только если по dst_path ещё ничего нет. False — уже есть."""
    try:
        bucket.copy_blob(src_blob, bucket, dst_path, if_generation_match=0)
    except PreconditionFailed:
        return False
    return True


def update_json(bucket, path, change, empty, busy=StorageBusy):
    """Меняет изменяемый объект атомарно и возвращает результат change.

    change(data) правит data на месте и возвращает результат; None — писать
    нечего, тогда и update_json вернёт None. Объекта нет — change получает
    empty(). Если объект изменили между чтением и записью, change зовётся
    заново на свежих данных, поэтому побочных эффектов у него быть не должно:
    события аудита вызывающий пишет после успешной записи, один раз.
    Не удалось за WRITE_ATTEMPTS попыток — busy().
    """
    for _ in range(WRITE_ATTEMPTS):
        try:
            blob = bucket.get_blob(path)            # вместе с номером поколения
            data = json.loads(blob.download_as_text()) if blob else empty()
            result = change(data)
            if result is None:
                return None
            bucket.blob(path).upload_from_string(
                _dumps(data), content_type="application/json",
                if_generation_match=blob.generation if blob else 0)
            return result
        except (PreconditionFailed, NotFound):
            continue        # объект успели изменить — берём свежий
    raise busy()


def commit_version(bucket, manifest_path, claim, base_version=None, stale=VersionStale):
    """Выпускает новую версию сущности. Возвращает результат claim.

    claim(version, current) создаёт объекты версии version через create_json
    и возвращает (манифест, результат) либо None, если номер уже занят.
    current — версия, поверх которой пишем: её claim ставит в
    supersedes_version.

    1. Манифест читается вместе с поколением. base_version задан и не совпал
       с текущей версией → stale().
    2. Номер — первый свободный после текущей. Занятый номер значит, что его
       пишет параллельный запрос или он остался от сбоя.
    3. Манифест пишется с предусловием. Не прошло — версию успели выпустить
       параллельно: с base_version это stale(), без неё — всё заново.

    Объект версии, не попавший в манифест, остаётся в хранилище
    незафиксированным: он не удаляется и в историю не входит (version_chain).
    Поэтому номера растут, но могут идти с пропусками.
    """
    for _ in range(WRITE_ATTEMPTS):
        try:
            man_blob = bucket.get_blob(manifest_path)
            manifest = json.loads(man_blob.download_as_text()) if man_blob else None
        except NotFound:
            continue        # манифест сменился между чтением поколения и содержимого
        current = manifest["current_version"] if manifest else 0
        if base_version is not None and base_version != current:
            raise stale()
        for version in range(current + 1, current + 1 + VERSION_SLOT_ATTEMPTS):
            claimed = claim(version, current)
            if claimed:
                break
        else:
            raise StorageBusy()
        new_manifest, result = claimed
        try:
            bucket.blob(manifest_path).upload_from_string(
                _dumps(new_manifest), content_type="application/json",
                if_generation_match=man_blob.generation if man_blob else 0)
        except PreconditionFailed:
            if base_version is not None:
                raise stale()
            continue
        return result
    raise StorageBusy()


def version_chain(payloads, current):
    """Номера зафиксированных версий, от текущей к старым.

    payloads — {номер: payload} загруженных версий; нечитаемая версия — None.
    Цепочка идёт по supersedes_version от текущей, поэтому версия, не попавшая
    в манифест (commit_version), в неё не входит. Без supersedes_version
    (нечитаемая версия) предыдущей считается номер на единицу меньше; номер,
    объекта которого нет, пропускается. Цепочка обрывается там, где кончаются
    загруженные версии.
    """
    chain, version = [], current
    lowest = min(payloads, default=0)
    while version >= max(lowest, 1):
        if version not in payloads:
            version -= 1
            continue
        chain.append(version)
        payload = payloads[version]
        prev = payload.get("supersedes_version") if isinstance(payload, dict) else None
        version = prev if isinstance(prev, int) and 0 <= prev < version else version - 1
    return chain


# ── Чтение JSON ───────────────────────────────────────────────────────────────

def _read_json(bucket, path):
    blob = bucket.blob(path)
    return json.loads(blob.download_as_text()) if blob.exists() else None


def _load_json_objects(bucket, paths, skip_broken=False):
    """Объект на сообщение — это запрос на сообщение; читаем параллельно.
    skip_broken — нечитаемый объект даёт None вместо исключения."""
    def load(path):
        try:
            return json.loads(bucket.blob(path).download_as_text())
        except Exception:
            if not skip_broken:
                raise
            return None

    if len(paths) > 1:
        with ThreadPoolExecutor(max_workers=8) as pool:
            return list(pool.map(load, paths))
    return [load(path) for path in paths]


# ── Версионные записи состояния ─────────────────────────────────────────────
# Маленькие записи «текущее состояние + история»: подключение и согласие Garmin
# (#107), принятие пользовательского соглашения (#111). Манифест указывает на
# текущую неизменяемую версию; одинаковое состояние новой версии не создаёт.

STATE_HISTORY_LIMIT = 50


def write_state_record(bucket, manifest_path, ver_path, state, author, reason, guard=None):
    """Новая версия записи со state → payload. Если текущая версия уже
    такая же, новая не пишется (повтор запроса) и возвращается текущая.

    guard(prev) вызывается внутри захвата версии с записью, которую новая
    заменяет (None — записи ещё нет); False — запись прерывается
    исключением GuardRefused, ничего не меняется (#43, решение 6). При
    гонке захват повторяется на свежей версии, и guard видит победителя.
    """
    def claim(version, current):
        prev = _read_json(bucket, ver_path(current)) if current else None
        if guard and not guard(prev):
            raise GuardRefused(prev)
        if prev and all(prev.get(k) == v for k, v in state.items()):
            return {"current_version": current, "gcs_object_path": ver_path(current),
                    "updated_at": prev.get("created_at")}, prev
        now = datetime.utcnow().isoformat() + "Z"
        payload = {"version": version, "is_current": True, "created_at": now,
                   "created_by": author, "change_reason": reason,
                   "supersedes_version": current or None, **state}
        if not create_json(bucket, ver_path(version), payload):
            return None
        return {"current_version": version, "gcs_object_path": ver_path(version),
                "updated_at": now}, payload

    return commit_version(bucket, manifest_path, claim)


def read_state_record(bucket, manifest_path):
    """Текущая версия записи или None."""
    manifest = _read_json(bucket, manifest_path)
    return _read_json(bucket, manifest["gcs_object_path"]) if manifest else None


def state_record_history(bucket, manifest_path, ver_path, limit=STATE_HISTORY_LIMIT):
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


# ── Ветки сообщений ───────────────────────────────────────────────────────────
# Нижний слой общий для чата с тренером и разборов с ИИ (#46): и там, и там
# ветка — это префикс, под которым лежат сообщения-объекты.

def _message_ids(bucket, prefix, id_re):
    """Идентификаторы сообщений под префиксом, от старых к новым."""
    ids = (blob.name[len(prefix):-len(".json")]
           for blob in bucket.list_blobs(prefix=prefix) if blob.name.endswith(".json"))
    return sorted(i for i in ids if id_re.match(i))


def _next_message_id(ids, role):
    """(id, время) для нового сообщения ветки, в которой уже лежат ids.

    Время в идентификаторе строго растёт внутри ветки: иначе при грубых или
    разошедшихся часах инстансов новое сообщение встало бы раньше уже
    показанного, и опрос по курсору after его бы пропустил.
    """
    now = datetime.utcnow()
    if ids:
        last = datetime.strptime(ids[-1][:21], "%Y%m%dT%H%M%S%f")
        if now <= last:
            now = last + timedelta(microseconds=1)
    return f"{now.strftime('%Y%m%dT%H%M%S%f')}-{role}-{secrets_mod.token_hex(4)}", now
