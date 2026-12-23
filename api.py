"""HTTP-слой: проверка токена, таблица маршрутов, хендлеры.

Выделено из main.py (#36, фаза 3). Точка входа Cloud Run Function осталась
в main.py — здесь живёт вся её начинка. Модуль зависит от storage, но не
наоборот.
"""
import hmac
import json
import logging
import re
import time
from datetime import datetime

import httpx
from google.auth.transport import requests as google_requests
from google.oauth2 import id_token

from ai_coach_store import (AICoachError, MemoryStale, PlanAlreadyCreated, PlanDraftIncomplete,
                            PlanDraftInvalid, append_ai_message, apply_ai_proposal,
                            archive_ai_thread, build_ai_turn, clean_ai_text, clean_memory_edit,
                            create_ai_thread, create_plan_from_draft,
                            find_own_run, generate_plan_draft, list_ai_threads, plan_draft_garmin,
                            mark_draft_states, mark_proposal_states, memory_view,
                            plan_draft_brief,
                            read_ai_memory, read_ai_memory_history, read_ai_message,
                            read_ai_messages, read_ai_thread, write_ai_memory)
import ai_turn
from coach_store import (ChatError, CoachLinkError, active_coach_sub, append_chat_message,
                         chat_unread, coach_access, coach_plan_edit_allowed, current_coach,
                         list_athletes_of, list_coaches, mark_chat_read, my_coach,
                         notify_plan_change, read_chat, set_coach_flag, set_coach_plan_edit,
                         set_user_coach)
import garmin
import gcp_rest
import telegram_bot
import telegram_client
import telegram_store
from config import (ADMIN_DAILY_AI_COACH_LIMIT, BUCKET_NAME, CLIENT_ID,
                    DAILY_AI_COACH_LIMIT, GARMIN_CLIENT_ID, GARMIN_PUSH_KEY,
                    GARMIN_TASKS_SA, GARMIN_TASKS_URL, LLM_DEFAULT_EFFORT, LLM_EFFORT_LEVELS,
                    MAX_FIT_BODY_BYTES, MAX_JSON_BODY_BYTES, PRIVACY_REVISION,
                    TELEGRAM_BOT_USERNAME, TELEGRAM_GARMIN, TELEGRAM_TASKS_SA,
                    TELEGRAM_TASKS_URL, TELEGRAM_WEBHOOK_SECRET, TERMS_REVISION)
from domain import personal_bests
from fit_parser import _fmt_pace, parse_fit_file
from garmin_client import GarminError
from garmin_store import DISCONNECTED, GarminAccountInUse, read_connection
from gcs_store import StorageBusy, get_storage_client
from llm_client import LLMRefused, LLMTruncated, call_llm, clean_effort
from llm_prompt import format_profile_block
from plan_builder import draft_summary
from run_structure import guess_type
from starts_store import (START_KEY_RE, START_SITE_SOURCES, build_user_news, build_user_starts,
                          read_start_search,
                          search_start_site, start_search_available, start_url_domain,
                          write_catalog_suggestion, write_start_search, write_start_site)
from storage import (EntityDeleted,
                     FitTokenInvalid,
                     PlansIndexBusy, PlanStale, RaceStale,
                     RegistrationClosed, RunStale,
                     UsageBusy, LATE_PROFILE_FIELDS, RACE_FIELDS, RUN_FIELDS,
                     format_duration,
                     archive_plan,
                     build_plan_compliance, build_plan_weather,
                     clean_athlete_profile, clean_change_reason,
                     clean_plan_meta, clean_plan_weeks,
                     clean_race, clean_run,
                     cleanup_old_tmp,
                     athlete_derived, build_training_load, coach_load_view,
                     coach_weather_view,
                     create_plan,
                     delete_race, delete_run,
                     find_plan, get_active_plan,
                     LLMSecretFailed, LLMSecretNotConfigured,
                     llm_api_key, llm_configured, llm_key_mask,
                     migrate_all_entity_history, migrate_legacy_to_user,
                     plan_author,
                     plan_for_date,
                     plan_meta_unchanged,
                     read_advice_usage,
                     read_athlete_history,
                     read_athlete_profile,
                     read_llm_config, read_plan_history, read_plan_state,
                     read_plans_index,
                     read_race_history, read_races, read_registry,
                     read_run_details, read_run_history, read_runs,
                     release_advice_usage, reserve_advice_usage,
                     resolve_user, restore_race, restore_run,
                     save_plan_weeks, save_race, save_run, set_active_plan,
                     set_user_status, update_plan_meta,
                     write_athlete_version, write_llm_config_version,
                     write_parsed_fit_to_tmp)
import terms_store
from weather import clean_geocode_query, geocode


# ── Auth ──────────────────────────────────────────────────────────────────────

def _fresh_for(headers):
    """Сколько секунд ответ ещё свеж по Cache-Control (max-age минус Age)."""
    rules = headers.get("Cache-Control") or ""
    max_age = re.search(r"max-age=(\d+)", rules)
    if not max_age or "no-store" in rules or "no-cache" in rules:
        return 0
    try:
        age = int(headers.get("Age") or 0)
    except ValueError:
        age = 0
    return int(max_age.group(1)) - age


class CachingTransport:
    """Транспорт google-auth, который помнит ответы на GET, пока они свежи.

    google-auth сертификаты не кэширует: verify_oauth2_token на каждом запросе
    к API заново скачивал их у Google — лишний поход в сеть и TLS-рукопожатие.
    Google отдаёт сертификаты с max-age в несколько часов и публикует новый
    ключ заранее, поэтому держать ответ max-age безопасно.
    """

    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._cache = {}          # url → (свеж до, ответ)

    def __call__(self, url, method="GET", **kwargs):
        cached = self._cache.get(url) if method == "GET" else None
        if cached and cached[0] > self._clock():
            return cached[1]
        response = google_requests.Request()(url, method=method, **kwargs)
        if method == "GET" and response.status == 200:
            fresh = _fresh_for(response.headers)
            if fresh > 0:
                self._cache[url] = (self._clock() + fresh, response)
        return response


_GOOGLE_TRANSPORT = CachingTransport()


def verify_token(request):
    """Проверяет подпись Google ID-токена. Возвращает info (sub/email/name) или None.
    Авторизация (кто допущен) решается отдельно через реестр — resolve_user.
    """
    auth = request.headers.get("Authorization", "")
    if not auth.startswith("Bearer "):
        return None
    token = auth[7:]
    try:
        return id_token.verify_oauth2_token(token, _GOOGLE_TRANSPORT, CLIENT_ID)
    except Exception:
        return None


# ── HTTP: ответы и контекст запроса ───────────────────────────────────────────

# Любой запрос фронтенда несёт Authorization, поэтому браузер шлёт перед ним
# предварительный OPTIONS. Max-Age даёт браузеру запомнить ответ на час
# (Chrome держит не дольше двух), а не переспрашивать каждые пять секунд.
CORS_HEADERS = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "GET, POST, DELETE, OPTIONS",
    "Access-Control-Allow-Headers": "Content-Type, Authorization",
    "Access-Control-Max-Age": "3600",
}
JSON_HEADERS = {**CORS_HEADERS, "Content-Type": "application/json"}


def jresp(obj, code, extra_headers=None):
    headers = {**JSON_HEADERS, **extra_headers} if extra_headers else JSON_HEADERS
    return (json.dumps(obj, ensure_ascii=False, default=str), code, headers)


def validation_failed(errors):
    """Ответ на тело, не прошедшее clean_* из storage: {поле: что не так}."""
    return jresp({"error": "validation_failed", "fields": errors}, 400)


class Ctx:
    """Всё, что нужно хендлеру: запрос, бакет, пользователь и группы из пути."""

    def __init__(self, request, bucket, user, args):
        self.request = request
        self.bucket = bucket
        self.user = user
        self.sub = user["sub"]
        self.is_admin = user["role"] == "admin"
        self.email = user.get("email", "api")
        self.args = args          # группы из регулярного выражения пути

    def body(self):
        """JSON-объект из тела; всё остальное (массив, число, не JSON) — {}."""
        data = self.request.get_json(silent=True)
        return data if isinstance(data, dict) else {}

    def query_id(self):
        """(?id= как целое, None) либо (None, готовый ответ 400)."""
        raw = self.request.args.get("id")
        if not raw:
            return None, jresp({"error": "Missing id parameter"}, 400)
        try:
            return int(raw), None
        except (TypeError, ValueError):
            return None, jresp({"error": "Invalid id parameter"}, 400)


# ── Хендлеры ──────────────────────────────────────────────────────────────────

def h_admin_users(c):
    reg = read_registry(c.bucket)
    return jresp({"users": list(reg.get("users", {}).values())}, 200)


def h_admin_user_status(c):
    target = c.body().get("sub")
    if not target:
        return jresp({"error": "Missing sub"}, 400)
    if not isinstance(target, str):
        return jresp({"error": "Invalid sub"}, 400)
    status = "approved" if c.args[0] == "approve" else "rejected"
    rec = set_user_status(c.bucket, target, status, c.sub)
    if not rec:
        return jresp({"error": "user not found"}, 404)
    return jresp({"ok": True, "user": rec}, 200)


def h_admin_user_coach(c):
    body = c.body()
    target = body.get("sub")
    if not target or not isinstance(body.get("is_coach"), bool):
        return jresp({"error": "Missing sub or is_coach"}, 400)
    if not isinstance(target, str):
        return jresp({"error": "Invalid sub"}, 400)
    rec = set_coach_flag(c.bucket, target, body["is_coach"], c.sub)
    if not rec:
        return jresp({"error": "user not found"}, 404)
    return jresp({"ok": True, "user": rec}, 200)


# ── Тренер (#44): выбор тренера спортсменом ───────────────────────────────────

def h_coaches(c):
    # Себя в списке нет: выбрать себя тренером всё равно нельзя.
    coaches = [coach for coach in list_coaches(c.bucket) if coach["sub"] != c.sub]
    return jresp({"coaches": coaches}, 200)


def h_my_coach_get(c):
    coach, can_edit_plans = my_coach(c.bucket, c.sub, fresh=c.request.args.get("fresh") == "1")
    unread = chat_unread(c.bucket, c.sub, coach["sub"], "athlete") if coach else 0
    return jresp({"coach": coach, "unread": unread, "can_edit_plans": can_edit_plans}, 200)


def h_my_coach_post(c):
    body = c.body()
    if "coach_sub" not in body:
        return jresp({"error": "Missing coach_sub"}, 400)
    coach_sub = body["coach_sub"]
    # Отказ от тренера — это null или пустая строка. Ноль, false и пустой
    # список отказом не считаются: снять тренера случайным значением нельзя.
    if coach_sub is not None and not isinstance(coach_sub, str):
        return jresp({"error": "Invalid coach_sub"}, 400)
    try:
        rec = set_user_coach(c.bucket, c.sub, coach_sub)
    except CoachLinkError as e:
        return jresp({"error": str(e)}, 400)
    return jresp({"coach": current_coach(c.bucket, c.sub),
                  "can_edit_plans": coach_plan_edit_allowed(rec)}, 200)


def h_my_coach_plan_edit(c):
    """Переключатель «тренер может менять мои планы» (#60)."""
    allow = c.body().get("allow")
    if not isinstance(allow, bool):
        return jresp({"error": "Missing or invalid allow"}, 400)
    try:
        rec = set_coach_plan_edit(c.bucket, c.sub, allow)
    except CoachLinkError:
        raise NoCoach()
    return jresp({"can_edit_plans": coach_plan_edit_allowed(rec)}, 200)


# ── Тренер (#44): просмотр данных спортсмена ──────────────────────────────────
# Профиль спортсмена сюда не входит намеренно: тренеру открыты планы,
# выполнение и журнал — но не вес, пульс и травмы. Править тренер может только
# планы, и только пока спортсмен это разрешает (#60).

class Forbidden(Exception):
    """Нет права на чужие данные → 403 (см. handle_request)."""


class EditNotAllowed(Exception):
    """Спортсмен выключил тренеру правку планов → 403 edit_not_allowed (#60)."""


def _coached_athlete(c, edit=False):
    """sub спортсмена из пути — если текущий пользователь его тренер.

    Ответ одинаков для чужого спортсмена и для несуществующего sub, поэтому
    перебором идентификаторов ничего не узнать. edit=True — нужна ещё и
    правка планов. Отдельный код у этого отказа ничего не раскрывает: его
    получает только тот, кому спортсмен и так открыл свои данные.
    """
    athlete = c.args[0]
    access = coach_access(c.bucket, c.sub, athlete)
    if access is None:
        raise Forbidden()
    if edit and access != "edit":
        raise EditNotAllowed()
    return athlete


def h_coach_athletes(c):
    athletes = list_athletes_of(c.bucket, c.sub)
    if athletes is None:
        raise Forbidden()
    for athlete in athletes:
        athlete["unread"] = chat_unread(c.bucket, athlete["sub"], c.sub, "coach")
    return jresp({"athletes": athletes}, 200)


def h_coach_plans(c):
    return jresp(read_plans_index(c.bucket, _coached_athlete(c)), 200)


def h_coach_plan_weeks(c):
    athlete, plan_id = _coached_athlete(c), c.args[1]
    if not find_plan(read_plans_index(c.bucket, athlete), plan_id):
        return jresp({"error": "plan not found"}, 404)
    return _plan_weeks_resp(c, plan_id, athlete)


def h_coach_plan_history(c):
    athlete, plan_id = _coached_athlete(c), c.args[1]
    if not find_plan(read_plans_index(c.bucket, athlete), plan_id):
        return jresp({"error": "plan not found"}, 404)
    return jresp(read_plan_history(c.bucket, athlete, plan_id), 200)


def h_coach_plan_compliance(c):
    result = build_plan_compliance(c.bucket, _coached_athlete(c), c.args[1])
    if result is None:
        return jresp({"error": "plan not found"}, 404)
    return jresp(result, 200)


def h_coach_plan_weather(c):
    """Погода к плану спортсмена (#72): хватает права на просмотр. Город —
    без координат, их убирает белый список coach_weather_view."""
    result = build_plan_weather(c.bucket, _coached_athlete(c), c.args[1])
    if result is None:
        return jresp({"error": "plan not found"}, 404)
    return jresp(coach_weather_view(result), 200)


def h_coach_runs(c):
    runs = read_runs(c.bucket, _coached_athlete(c))
    return jresp([r for r in runs if not r.get("deleted", False)], 200)


def h_coach_run_details(c):
    # Скрытую спортсменом пробежку тренер не видит ни в журнале, ни по id.
    return _run_details_response(c.bucket, _coached_athlete(c), int(c.args[1]),
                                 include_deleted=False)


def h_coach_load(c):
    """Нагрузка спортсмена (#66): хватает права на просмотр. Тренер кэш не
    дозаполняет (fill_limit=0) и получает ответ без порога и параметров
    профиля — его собирает белый список coach_load_view."""
    athlete = _coached_athlete(c)
    return jresp(coach_load_view(build_training_load(c.bucket, athlete, fill_limit=0)), 200)


# ── Тренер (#60): правка планов спортсмена ────────────────────────────────────
# Пишется то же, что пишет сам спортсмен: реестр планов и версии недель. Плюс
# автор в каждой записи и сообщение спортсмену в общий чат. Активный план и
# архив остаются за спортсменом — таких маршрутов у тренера нет.

def _coach_writable_plan(c, athlete):
    """План спортсмена из пути, если его можно править: архивный — нельзя."""
    plan = find_plan(read_plans_index(c.bucket, athlete), c.args[1])
    return plan if plan and not plan.get("archived") else None


def _notify_athlete(c, athlete, change, plan, version=None, comment=""):
    """Сообщение спортсмену о правке. План к этому моменту уже записан, поэтому
    сбой чата правку не отменяет: он уходит в лог, а клиент узнаёт о нём из
    notified=false."""
    try:
        notify_plan_change(c.bucket, athlete, c.sub, change, plan, version, comment)
        return True
    except Exception:
        logging.exception("plan change notification failed: athlete=%s plan=%s",
                          athlete, plan.get("id"))
        return False


def h_coach_plan_create(c):
    athlete = _coached_athlete(c, edit=True)
    body = c.body()
    meta, errors = clean_plan_meta(body)
    weeks = []
    if body.get("weeks") is not None:
        weeks, week_errors = clean_plan_weeks(body["weeks"])
        errors.update(week_errors)
    if errors:
        return validation_failed(errors)
    author = plan_author("coach", c.sub)
    # Активным план тренера становится, только если активного нет: какой план
    # сейчас ведёт спортсмен, решает он сам.
    plan = create_plan(c.bucket, athlete, meta, make_active=False, author=author)
    reason = clean_change_reason(body.get("change_reason"))
    version = 0
    if weeks:
        # План только что создан, поэтому основа — «недель ещё нет».
        try:
            version = save_plan_weeks(c.bucket, athlete, plan["id"], weeks,
                                      reason or "Тренер: новый план", c.email,
                                      base_version=0, author=author)["version"]
        except Exception:
            # Недели не записались — пустой план в списке не оставляем, иначе
            # повтор запроса дал бы спортсмену два одноимённых плана. Удаление
            # логическое, как и любое другое (best-effort: сбой уже в логе).
            try:
                archive_plan(c.bucket, athlete, plan["id"])
            except Exception:
                logging.exception("could not archive half-created plan %s", plan["id"])
            raise
    notified = _notify_athlete(c, athlete, "create", plan, version or None, reason)
    return jresp({"plan": plan, "version": version, "notified": notified}, 201)


def h_coach_plan_meta(c):
    athlete = _coached_athlete(c, edit=True)
    meta, errors = clean_plan_meta(c.body())
    if errors:
        return validation_failed(errors)
    current = _coach_writable_plan(c, athlete)
    if not current:
        return jresp({"error": "plan not found"}, 404)
    # Форма шлёт все поля разом: «Сохранить» без правок — не повод писать
    # событие и сообщать спортсмену об изменении, которого нет.
    if plan_meta_unchanged(current, meta):
        return jresp({"plan": current, "notified": False, "changed": False}, 200)
    plan = update_plan_meta(c.bucket, athlete, c.args[1], meta,
                            author=plan_author("coach", c.sub))
    return jresp({"plan": plan, "notified": _notify_athlete(c, athlete, "meta", plan),
                  "changed": True}, 200)


def h_coach_plan_weeks_post(c):
    athlete = _coached_athlete(c, edit=True)
    plan = _coach_writable_plan(c, athlete)
    if not plan:
        return jresp({"error": "plan not found"}, 404)
    body = c.body()
    if "weeks" not in body:
        return jresp({"error": "Missing weeks"}, 400)
    # Старого клиента, который пишет без сверки, у этого маршрута нет: правка
    # тренера всегда опирается на версию, которую он видел (#51).
    if body.get("base_version") is None:
        return jresp({"error": "Missing base_version"}, 400)
    result, error = _save_plan_weeks(c, athlete, plan["id"], body,
                                     plan_author("coach", c.sub))
    if error:
        return error
    reason = clean_change_reason(body.get("change_reason"))
    result["notified"] = _notify_athlete(c, athlete, "weeks", plan, result["version"], reason)
    return jresp(result, 201)


# ── Тренер (#44): чат ─────────────────────────────────────────────────────────
# Ветку задаёт пара (спортсмен, тренер). Обе стороны ходят в одни и те же
# функции; отличается только то, как пара получается из запроса.

class NoCoach(Exception):
    """У спортсмена нет действующего тренера → 409 (см. handle_request)."""


def _my_thread(c):
    """Ветка спортсмена с его нынешним тренером."""
    coach = active_coach_sub(c.bucket, c.sub)
    if not coach:
        raise NoCoach()
    return c.sub, coach, "athlete"


def _athlete_thread(c):
    """Ветка тренера со спортсменом из пути."""
    return _coached_athlete(c), c.sub, "coach"


def _chat_get(c, thread):
    athlete, coach, _ = thread
    args = c.request.args
    try:
        page = read_chat(c.bucket, athlete, coach,
                         after=args.get("after"), before=args.get("before"))
    except ChatError as e:
        return jresp({"error": str(e)}, 400)
    return jresp(page, 200)


def _chat_post(c, thread):
    athlete, coach, role = thread
    try:
        message = append_chat_message(c.bucket, athlete, coach, c.sub, role,
                                      c.body().get("text"))
    except ChatError as e:
        return jresp({"error": str(e)}, 400)
    return jresp({"message": message}, 201)


def _chat_read(c, thread):
    athlete, coach, role = thread
    try:
        mark_chat_read(c.bucket, athlete, coach, role, c.body().get("last_id"))
    except ChatError as e:
        return jresp({"error": str(e)}, 400)
    return jresp({"unread": chat_unread(c.bucket, athlete, coach, role)}, 200)


def h_my_chat_get(c):       return _chat_get(c, _my_thread(c))
def h_my_chat_post(c):      return _chat_post(c, _my_thread(c))
def h_my_chat_read(c):      return _chat_read(c, _my_thread(c))
def h_coach_chat_get(c):    return _chat_get(c, _athlete_thread(c))
def h_coach_chat_post(c):   return _chat_post(c, _athlete_thread(c))
def h_coach_chat_read(c):   return _chat_read(c, _athlete_thread(c))


def h_admin_migrate_legacy(c):
    return jresp(migrate_legacy_to_user(c.bucket, c.sub), 200)


def h_admin_migrate_history(c):
    # Пробежки и старты всех пользователей — в версии, индексы — заново (#75).
    return jresp(migrate_all_entity_history(c.bucket), 200)


def h_parse_fit(c):
    fit_file = c.request.files.get("fit") if c.request.files else None
    if not fit_file:
        return jresp({"error": "No 'fit' file in multipart upload"}, 400)
    try:
        fit_bytes = fit_file.read()
        parsed = parse_fit_file(fit_bytes)
    except Exception as e:
        return jresp({"error": f"FIT parse failed: {str(e)[:300]}"}, 400)

    if not parsed.get("summary", {}).get("dist_km"):
        return jresp({"error": "FIT file has no session/distance data — not a valid activity?"}, 400)

    try:
        cleanup_old_tmp(c.bucket, c.sub, max_age_hours=24)
    except Exception:
        pass  # best-effort

    token = write_parsed_fit_to_tmp(c.bucket, c.sub, fit_bytes, parsed)
    summary = parsed.get("summary", {})
    try:
        profile = read_athlete_profile(c.bucket, c.sub)[0]
        kind = guess_type(parsed, parsed.get("date"), summary["dist_km"],
                          profile.get("long_run_day"), read_runs(c.bucket, c.sub))
    except Exception:
        logging.warning("parse-fit: не удалось определить тип пробежки", exc_info=True)
        kind = "easy"
    return jresp({
        "fit_token": token,
        "type": kind,
        "date": parsed.get("date"),
        "dist": summary.get("dist_km"),
        "time": format_duration(summary.get("duration_sec")),
        "pace": _fmt_pace(summary.get("avg_pace_sec_per_km")),
        "hr": summary.get("avg_hr"),
        "max_hr": summary.get("max_hr"),
        "avg_cadence": summary.get("avg_cadence"),
        "total_ascent_m": summary.get("total_ascent_m"),
        "calories": summary.get("calories"),
    }, 200)


def _run_details_response(bucket, sub, run_id, include_deleted=True):
    # Ownership: run_id должен быть в runs.json пользователя (иначе ленивый
    # fallback мог бы утащить чужие/legacy данные в чужой namespace).
    own_ids = {r.get("id") for r in read_runs(bucket, sub)
               if include_deleted or not r.get("deleted", False)}
    if run_id not in own_ids:
        return jresp({"error": "Run details not found"}, 404)
    details = read_run_details(bucket, sub, run_id)
    if not details:
        return jresp({"error": "Run details not found"}, 404)
    return jresp(details, 200)


def h_run_details(c):
    return _run_details_response(c.bucket, c.sub, int(c.args[0]))


def h_llm_config_get(c):
    cfg = read_llm_config(c.bucket)
    if not cfg:
        return jresp({"configured": False}, 200)
    return jresp({
        "configured": True,
        "version": cfg["version"],
        "provider": cfg["provider"],
        "model": cfg["model"],
        "api_key_masked": llm_key_mask(cfg),   # к Secret Manager не ходит (#55)
        "effort": clean_effort(cfg.get("effort")),   # конфиг мог быть записан до #38
        "effort_levels": list(LLM_EFFORT_LEVELS),
        "default_effort": LLM_DEFAULT_EFFORT,
        "updated_at": cfg.get("created_at"),
    }, 200)


def h_llm_config_post(c):
    body = c.body()
    provider = body.get("provider")
    model = body.get("model")
    api_key = body.get("api_key")
    if provider not in ("anthropic", "openai", "deepseek"):
        return jresp({"error": "Invalid provider"}, 400)
    # Модель и ключ уходят провайдеру как есть: в конфиг пишется только текст.
    for field, value in (("model", model), ("api_key", api_key)):
        if value is not None and not isinstance(value, str):
            return jresp({"error": f"Invalid {field}"}, 400)
    api_key = (api_key or "").strip()
    if not model:
        return jresp({"error": "Missing model"}, 400)
    if not api_key:
        return jresp({"error": "Missing api_key"}, 400)
    effort = body.get("effort") or LLM_DEFAULT_EFFORT
    if effort not in LLM_EFFORT_LEVELS:
        return jresp({"error": "Invalid effort", "allowed": list(LLM_EFFORT_LEVELS)}, 400)
    # Ключ — в Secret Manager (#55). Нет секрета или запись не удалась —
    # версии конфига нет, и ключ в бакет не уходит.
    try:
        result = write_llm_config_version(c.bucket, provider, model, api_key,
                                          effort=effort, created_by=c.email)
    except LLMSecretNotConfigured:
        return jresp({"error": "llm_secret_not_configured"}, 503)
    except LLMSecretFailed:
        return jresp({"error": "llm_secret_failed"}, 502)
    return jresp(result, 201)


def h_llm_config_test(c):
    cfg = read_llm_config(c.bucket)
    if not cfg:
        return jresp({"ok": False, "error": "LLM config not set"}, 400)
    try:
        t0 = datetime.utcnow()
        res = call_llm(
            cfg["provider"], cfg["model"], llm_api_key(cfg),
            "Ты помощник. Отвечай строго: {\"ok\":true}",
            "Верни строго JSON {\"ok\":true}",
            effort=cfg.get("effort")
        )
        latency_ms = int((datetime.utcnow() - t0).total_seconds() * 1000)
        return jresp({
            "ok": True, "latency_ms": latency_ms,
            "input_tokens": res["input_tokens"],
            "output_tokens": res["output_tokens"],
            "sample_response": res["text"][:200],
        }, 200)
    except LLMRefused as e:
        return jresp({"ok": False, "error": f"Модель отклонила запрос: {str(e)[:200]}"}, 200)
    except httpx.HTTPStatusError as e:
        return jresp({"ok": False, "error": f"Provider {e.response.status_code}: {e.response.text[:200]}"}, 200)
    except Exception as e:
        return jresp({"ok": False, "error": str(e)[:200]}, 200)


def _llm_failure(reason, status, cfg, detail, error=False):
    """Сбой модели → TurnError с кодом причины; подробности — в лог (#53).

    Провайдер описывает отказ своими словами, и в них бывают id организации,
    лимиты и фрагмент ключа. Фразу по коду подбирает фронтенд (aiErrorText);
    админ видит текст провайдера по кнопке «Проверить ключ».
    """
    log = logging.exception if error else logging.warning
    log("LLM %s (%s/%s): %s", reason, cfg.get("provider"), cfg.get("model"), detail)
    raise ai_turn.TurnError(reason, status)


def _ask_llm(cfg, system_prompt, user_prompt, history=None):
    """Ответ LLM. Сбой — TurnError с кодом причины и статусом; раскладка по
    кодам одна на всех, кто зовёт модель.

    Эту же функцию сайт передаёт в ai_turn.run_ai_turn как ask: тесты
    продолжают подменять вызов модели на уровне api.call_llm.
    """
    try:
        return call_llm(cfg["provider"], cfg["model"], llm_api_key(cfg),
                        system_prompt, user_prompt, effort=cfg.get("effort"),
                        history=history)
    except LLMRefused as e:
        _llm_failure("llm_refused", 422, cfg, e)
    except LLMTruncated as e:
        _llm_failure("llm_truncated", 502, cfg, e)
    except httpx.HTTPStatusError as e:
        detail = f"HTTP {e.response.status_code}: {e.response.text[:1000]}"
        _llm_failure("llm_provider_error", 502, cfg, detail, error=True)
    except Exception as e:
        _llm_failure("llm_failed", 502, cfg, e, error=True)


def turn_error_response(err):
    """Ошибка хода → ответ сайта с прежними кодами и телами (#43)."""
    if err.code == "llm_not_configured":
        return jresp({"error": "LLM config not set. Обратитесь к администратору."}, 400)
    return jresp({"error": err.code, **err.data}, err.status)


def h_advise_preview(c):
    """Данные, которые ИИ-тренер получает на каждый ход, — без самого
    вопроса и без тренировок, выбранных для разбора. Путь остался от
    разовых рекомендаций: на него смотрит кнопка в Профиле."""
    cfg = read_llm_config(c.bucket) or {}
    garmin_ok, _ = garmin.ai_permission(c.bucket, c.sub, cfg.get("provider"))
    turn = build_ai_turn(c.bucket, c.sub, {"run_id": None}, [], garmin_ok=garmin_ok)
    return jresp({"prompt": turn["data"],
                  "system_prompt": turn["instructions"]}, 200)


# ── ИИ-тренер (#46): разборы ──────────────────────────────────────────────────
# Все маршруты работают только с c.sub: чужой разбор недостижим по построению
# пути, отдельной проверки доступа здесь нет и быть не должно.

def _ai_limit(c):
    return ADMIN_DAILY_AI_COACH_LIMIT if c.is_admin else DAILY_AI_COACH_LIMIT


def _ai_usage(c):
    """Израсходовано и разрешено сообщений за сутки."""
    return {"count": read_advice_usage(c.bucket, c.sub).get("count", 0),
            "limit": _ai_limit(c)}


def h_ai_threads_get(c):
    return jresp({"threads": list_ai_threads(c.bucket, c.sub),
                  "usage": _ai_usage(c)}, 200)


class RunNotFound(Exception):
    """К разбору прикладывают пробежку, которой у пользователя нет → 404."""


def _attached_run(c):
    """Пробежка из тела запроса (run_id) или None, если её не прикладывали."""
    run_id = c.body().get("run_id")
    if run_id is None:
        return None
    run = find_own_run(c.bucket, c.sub, run_id)
    if not run:
        raise RunNotFound()
    return run


def h_ai_threads_post(c):
    # kind (#69): нет — обычный разбор, "plan" — разбор нового плана. У него
    # пробежки разбора нет, поэтому run_id даже не ищется.
    kind = c.body().get("kind")
    if kind is not None and kind != "plan":
        return jresp({"error": "invalid_kind"}, 400)
    run = None if kind == "plan" else _attached_run(c)
    if run and run.get("source") == "garmin":
        # Разбор у пробежки из Garmin без разрешения не завести (#107, 13.3)
        cfg = read_llm_config(c.bucket) or {}
        garmin_ok, garmin_reason = garmin.ai_permission(c.bucket, c.sub, cfg.get("provider"))
        if not garmin_ok:
            return jresp({"error": "garmin_ai_not_allowed", "reason": garmin_reason}, 409)
    thread = create_ai_thread(c.bucket, c.sub, c.body().get("title"), run=run,
                              created_by=c.email, kind=kind)
    return jresp({"thread": thread}, 201)


def h_ai_thread_get(c):
    thread = read_ai_thread(c.bucket, c.sub, c.args[0])
    if not thread:
        return jresp({"error": "thread not found"}, 404)
    messages = mark_proposal_states(c.bucket, c.sub, thread["id"],
                                    read_ai_messages(c.bucket, c.sub, thread["id"]))
    messages = mark_draft_states(c.bucket, c.sub, thread["id"], messages)
    return jresp({"thread": thread, "messages": messages, "usage": _ai_usage(c)}, 200)


def h_ai_thread_archive(c):
    if not archive_ai_thread(c.bucket, c.sub, c.args[0], archived_by=c.email):
        return jresp({"error": "thread not found"}, 404)
    return jresp({"ok": True}, 200)


def h_ai_message_post(c):
    thread = read_ai_thread(c.bucket, c.sub, c.args[0])
    if not thread:
        return jresp({"error": "thread not found"}, 404)
    try:
        clean_ai_text(c.body().get("text"))
    except AICoachError as e:
        return jresp({"error": str(e)}, 400)
    run = _attached_run(c)
    # Ход — общая функция для сайта и бота (#43): правила лимита, Garmin,
    # памяти и записи реплик не расходятся. Сайт переводит её результат в
    # jresp с прежними телами ответов и передаёт свои вызовы модели, сборки
    # контекста и записи памяти, чтобы их подменяли на уровне api.
    try:
        result = ai_turn.run_ai_turn(
            c.bucket, {"sub": c.sub, "email": c.email,
                       "role": "admin" if c.is_admin else "user"},
            thread, c.body().get("text"), run=run, channel="web",
            ask=_ask_llm, build_turn=build_ai_turn, write_memory=write_ai_memory,
            limit=_ai_limit(c))
    except ai_turn.TurnError as e:
        return turn_error_response(e)
    return jresp(result, 201)


def h_ai_proposal_apply(c):
    thread = read_ai_thread(c.bucket, c.sub, c.args[0])
    if not thread:
        return jresp({"error": "thread not found"}, 404)
    try:
        applied = apply_ai_proposal(c.bucket, c.sub, thread["id"], c.args[1],
                                    applied_by=c.email)
    except AICoachError as e:
        # Нечего применять — ошибка запроса; уже применено или устарело —
        # конфликт с текущим состоянием плана.
        return jresp({"error": str(e)}, 400 if str(e) == "no_proposal" else 409)
    if not applied:
        return jresp({"error": "message not found"}, 404)
    return jresp({"applied": applied}, 201)


# ── Новый план с ИИ: генерация недель (#69) ───────────────────────────────────

PLAN_WEEKS_REQUEST_TEXT = "Расписать план по неделям"


class _DraftAskFailed(Exception):
    """Сбой модели на одном из кусков: несёт готовый ответ с кодом."""

    def __init__(self, failure):
        super().__init__("llm failure")
        self.failure = failure


def h_ai_plan_weeks(c):
    """Недели плана по каркасу реплики: одна попытка лимита на всю генерацию.

    Куски идут параллельными вызовами модели. Любой сбой — ни запроса, ни
    ответа в разборе, попытка возвращается; иначе как у хода диалога.
    """
    thread = read_ai_thread(c.bucket, c.sub, c.args[0])
    if not thread:
        return jresp({"error": "thread not found"}, 404)
    message = read_ai_message(c.bucket, c.sub, thread["id"], c.args[1])
    if not message:
        return jresp({"error": "message not found"}, 404)
    brief = plan_draft_brief(c.bucket, c.sub, thread["id"], message) \
        if message.get("outline") else None
    if not brief:
        return jresp({"error": "no_outline"}, 400)
    cfg = read_llm_config(c.bucket)
    if not llm_configured(cfg):
        return jresp({"error": "LLM config not set. Обратитесь к администратору."}, 400)
    # Бриф или каркас из хода с данными Garmin — тоже данные Garmin (14.3):
    # без разрешения недель не строим, попытку не занимаем
    draft_garmin = plan_draft_garmin(c.bucket, c.sub, thread["id"], message)
    if draft_garmin:
        garmin_ok, garmin_reason = garmin.ai_permission(c.bucket, c.sub, cfg.get("provider"))
        if not garmin_ok:
            return jresp({"error": "garmin_ai_not_allowed", "reason": garmin_reason}, 409)
    limit = _ai_limit(c)
    try:
        reserved = reserve_advice_usage(c.bucket, c.sub, limit)
    except UsageBusy:
        return jresp({"error": "usage_busy"}, 429)
    if reserved is None:
        return jresp({"error": "daily_limit_reached", "limit": limit}, 429)
    usage = {"count": reserved["count"], "limit": limit}

    def ask(system, user):
        try:
            return _ask_llm(cfg, system, user)
        except ai_turn.TurnError as e:
            raise _DraftAskFailed(e) from None

    try:
        profile, profile_version, _ = read_athlete_profile(c.bucket, c.sub)
        races = [r for r in read_races(c.bucket, c.sub) if not r.get("deleted")]
        profile_lines = format_profile_block(profile, athlete_derived(profile, races),
                                             personal_bests(races))
        draft = generate_plan_draft(brief, message["outline"], ask, profile_lines)
    except _DraftAskFailed as e:
        release_advice_usage(c.bucket, c.sub)
        return turn_error_response(e.failure)
    except PlanDraftIncomplete as e:
        release_advice_usage(c.bucket, c.sub)
        _llm_failure("llm_bad_draft", 502, cfg, e)
    except Exception:
        release_advice_usage(c.bucket, c.sub)
        raise

    question = append_ai_message(c.bucket, c.sub, thread["id"], "athlete",
                                 PLAN_WEEKS_REQUEST_TEXT,
                                 {"created_by": c.email, "plan_weeks_for": message["id"]})
    plan_draft = {"brief": brief, "outline": message["outline"], "weeks": draft["weeks"],
                  "warnings": draft["warnings"], "outline_message_id": message["id"]}
    answer = append_ai_message(c.bucket, c.sub, thread["id"], "ai",
                               draft_summary(brief, draft["weeks"], message["outline"],
                                             draft["warnings"]), {
        "plan_draft": plan_draft,
        "provider": cfg["provider"], "model": cfg["model"],
        "llm_calls": draft["calls"],
        "input_tokens": draft["input_tokens"], "output_tokens": draft["output_tokens"],
        "based_on_llm_config_version": cfg["version"],
        "based_on_profile_version": profile_version,
        "garmin_data": draft_garmin,
    })
    return jresp({"messages": [question, {**answer, "plan_draft_state": "open"}],
                  "usage": usage}, 201)


def h_ai_create_plan(c):
    """План из черновика — только по действию спортсмена (#69).

    make_active — сделать новый план активным; без активного плана он
    становится активным и так. weeks — недели, поправленные в конструкторе:
    ложатся второй версией поверх черновика.
    """
    thread = read_ai_thread(c.bucket, c.sub, c.args[0])
    if not thread:
        return jresp({"error": "thread not found"}, 404)
    body = c.body()
    try:
        created = create_plan_from_draft(c.bucket, c.sub, thread["id"], c.args[1],
                                         make_active=body.get("make_active") is True,
                                         weeks=body.get("weeks"), created_by=c.email)
    except AICoachError as e:
        return jresp({"error": str(e)}, 400)
    except PlanDraftInvalid as e:
        return validation_failed(e.errors)
    except PlanAlreadyCreated as e:
        return jresp({"error": "already_created", "plan_id": e.plan_id}, 409)
    if not created:
        return jresp({"error": "message not found"}, 404)
    return jresp(created, 201)


# ── Память ИИ-тренера (#80) ───────────────────────────────────────────────────
# Только своя память: путь строится от c.sub, тренеру-человеку маршрутов нет.

def h_ai_memory_get(c):
    return jresp(memory_view(*read_ai_memory(c.bucket, c.sub)), 200)


def h_ai_memory_post(c):
    """Правка памяти спортсменом: add / edit / hide / restore поверх
    base_version. Каждая — новая версия памяти, прежние остаются."""
    body = c.body()
    base_version, bad = _base_version(body)
    if bad:
        return bad
    if base_version is None:
        return jresp({"error": "Missing base_version"}, 400)
    doc, version = read_ai_memory(c.bucket, c.sub)
    if base_version != version:
        return jresp({"error": "memory_stale"}, 409)
    try:
        op = clean_memory_edit(body, doc)
    except AICoachError as e:
        return jresp({"error": str(e)}, 404 if str(e) == "fact_not_found" else 400)
    try:
        written = write_ai_memory(c.bucket, c.sub, [op], "athlete", created_by=c.email,
                                  base_version=base_version)
    except MemoryStale:
        return jresp({"error": "memory_stale"}, 409)
    if not written:             # правка ничего не поменяла — версии нет
        return jresp(memory_view(doc, version), 200)
    return jresp(memory_view(written, written["version"]), 201)


def h_ai_memory_history(c):
    return jresp({"versions": read_ai_memory_history(c.bucket, c.sub)}, 200)


def h_profile_history(c):
    return jresp(read_athlete_history(c.bucket, c.sub), 200)


def profile_response(bucket, sub, profile, version, updated_at):
    races = read_races(bucket, sub)
    return {"profile": profile,
            "derived": athlete_derived(profile, races),
            "personal_bests": personal_bests(races),
            "version": version,
            "updated_at": updated_at}


def h_profile_get(c):
    return jresp(profile_response(c.bucket, c.sub, *read_athlete_profile(c.bucket, c.sub)), 200)


def h_profile_post(c):
    body = c.body()
    # Профиль приходит в поле profile либо плоским телом. Что-то кроме объекта
    # в profile — ошибка, а не повод взять вместо него тело.
    raw = body.get("profile")
    source = body if raw is None else raw
    profile, errors = clean_athlete_profile(source)
    if errors:
        return validation_failed(errors)
    # Клиент до #66 не знает поля порога, до #72 — полей погоды, а POST
    # заменяет профиль целиком: без этого сохранение из старой вкладки молча
    # стёрло бы их. Явный null или пустое значение по-прежнему сбрасывают.
    missing = [f for f in LATE_PROFILE_FIELDS if f not in source]
    if missing:
        current = read_athlete_profile(c.bucket, c.sub)[0]
        profile.update({f: current.get(f) for f in missing})
    payload = write_athlete_version(
        c.bucket, c.sub, profile,
        change_reason=clean_change_reason(body.get("change_reason")),
        created_by=c.email)
    return jresp(profile_response(c.bucket, c.sub, profile,
                                  payload["version"], payload["created_at"]), 201)


def h_weather_geocode(c):
    """Поиск места для прогноза (#72) — через сервер, чтобы браузер не ходил
    к стороннему сервису сам и не светил ему адрес пользователя."""
    query, error = clean_geocode_query(c.request.args.get("q"))
    if error:
        return validation_failed({"q": error})
    found = geocode(query)
    if found is None:
        return jresp({"error": "geocoder_unavailable"}, 502)
    return jresp({"results": found}, 200)


def h_races_get(c):
    active = [r for r in read_races(c.bucket, c.sub) if not r.get("deleted", False)]
    return jresp(active, 200)


def _new_id():
    return int(datetime.now().timestamp() * 1000)


def h_races_post(c):
    body = c.body()
    if not body:
        return jresp({"error": "Invalid JSON"}, 400)
    for field in ["name", "date", "dist_label", "time"]:
        if field not in body:
            return jresp({"error": f"Missing field: {field}"}, 400)
    clean, errors = clean_race(body)
    if errors:
        return validation_failed(errors)
    base_version, bad = _base_version(body)
    if bad:
        return bad
    race = {"id": clean["id"] or _new_id(), **{f: clean[f] for f in RACE_FIELDS}}
    try:
        entry = save_race(c.bucket, c.sub, race, base_version=base_version,
                          change_reason=clean_change_reason(body.get("change_reason")),
                          created_by=c.email)
    except RaceStale:
        return jresp({"error": "race_stale"}, 409)
    except EntityDeleted:
        return jresp({"error": "race_deleted"}, 409)
    return jresp(entry, 201)


def h_races_delete(c):
    race_id, bad = c.query_id()
    if bad:
        return bad
    target = delete_race(c.bucket, c.sub, race_id, deleted_by=c.email)
    if not target:
        return jresp({"error": "Race not found"}, 404)
    return jresp({"soft_deleted": race_id, "deleted_at": target["deleted_at"]}, 200)


def _hidden(entries):
    """Скрытые записи индекса, последние скрытые сверху (#76). Чтение по
    умолчанию их не отдаёт — это явный запрос, как и история."""
    hidden = [e for e in entries if isinstance(e, dict) and e.get("deleted")]
    return sorted(hidden, key=lambda e: str(e.get("deleted_at") or ""), reverse=True)


def h_races_hidden(c):
    return jresp(_hidden(read_races(c.bucket, c.sub)), 200)


def h_race_restore(c):
    race = restore_race(c.bucket, c.sub, int(c.args[0]), restored_by=c.email)
    if not race:
        return jresp({"error": "Race not found"}, 404)
    return jresp(race, 200)


def h_race_history(c):
    history = read_race_history(c.bucket, c.sub, int(c.args[0]))
    if history is None:
        return jresp({"error": "Race not found"}, 404)
    return jresp(history, 200)


def h_plans_get(c):
    # первый вызов запускает ленивую миграцию одиночного плана
    return jresp(read_plans_index(c.bucket, c.sub), 200)


def h_plans_post(c):
    meta, errors = clean_plan_meta(c.body())
    if errors:
        return validation_failed(errors)
    return jresp(create_plan(c.bucket, c.sub, meta,
                             author=plan_author("athlete", c.sub)), 201)


def h_plan_activate(c):
    plan = set_active_plan(c.bucket, c.sub, c.body().get("plan_id"))
    if not plan:
        return jresp({"error": "plan not found"}, 404)
    return jresp({"ok": True, "active_plan_id": plan["id"]}, 200)


def h_plan_meta(c):
    meta, errors = clean_plan_meta(c.body())
    if errors:
        return validation_failed(errors)
    plan = update_plan_meta(c.bucket, c.sub, c.args[0], meta,
                            author=plan_author("athlete", c.sub))
    if not plan:
        return jresp({"error": "plan not found"}, 404)
    return jresp(plan, 200)


def h_plan_archive(c):
    plan = archive_plan(c.bucket, c.sub, c.args[0])
    if not plan:
        return jresp({"error": "plan not found"}, 404)
    return jresp({"ok": True, "plan": plan}, 200)


def _plan_weeks_resp(c, plan_id, sub=None):
    """Недели плана (своего или, для тренера, спортсмена sub). С ?meta=1 —
    вместе с plan_id и версией, которую клиент вернёт в base_version; без
    параметра — голый массив, как его ждёт фронтенд, загруженный до #51."""
    state = read_plan_state(c.bucket, sub or c.sub, plan_id)
    return jresp(state if c.request.args.get("meta") == "1" else state["weeks"], 200)


def _plan_stale():
    # Как proposal_stale у ИИ-тренера: правка опирается на план, которого уже нет.
    return jresp({"error": "plan_stale"}, 409)


def _base_version(body):
    """Версия, поверх которой сделана правка (#51, #75) → (версия, None) или
    (None, ответ с ошибкой). None — без сверки."""
    base_version = body.get("base_version")
    if base_version is not None and (type(base_version) is not int or base_version < 0):
        return None, jresp({"error": "invalid base_version"}, 400)
    return base_version, None


def _save_plan_weeks(c, sub, plan_id, body, author):
    """Новая версия недель плана sub → (результат, None) или (None, ответ с ошибкой)."""
    base_version, bad = _base_version(body)
    if bad:
        return None, bad
    weeks, errors = clean_plan_weeks(body["weeks"])
    if errors:
        return None, validation_failed(errors)
    try:
        return save_plan_weeks(c.bucket, sub, plan_id, weeks,
                               clean_change_reason(body.get("change_reason")), c.email,
                               base_version=base_version, author=author), None
    except PlanStale:
        return None, _plan_stale()


def _save_own_plan_weeks(c, plan_id, body):
    result, error = _save_plan_weeks(c, c.sub, plan_id, body, plan_author("athlete", c.sub))
    return error or jresp(result, 201)


def h_plan_weeks_get(c):
    plan_id = c.args[0]
    if not find_plan(read_plans_index(c.bucket, c.sub), plan_id):
        return jresp({"error": "plan not found"}, 404)
    return _plan_weeks_resp(c, plan_id)


def h_plan_history(c):
    plan_id = c.args[0]
    if not find_plan(read_plans_index(c.bucket, c.sub), plan_id):
        return jresp({"error": "plan not found"}, 404)
    return jresp(read_plan_history(c.bucket, c.sub, plan_id), 200)


def h_plan_compliance(c):
    result = build_plan_compliance(c.bucket, c.sub, c.args[0])
    if result is None:
        return jresp({"error": "plan not found"}, 404)
    return jresp(result, 200)


def h_plan_weather(c):
    result = build_plan_weather(c.bucket, c.sub, c.args[0])
    if result is None:
        return jresp({"error": "plan not found"}, 404)
    return jresp(result, 200)


def h_plan_weeks_post(c):
    plan_id = c.args[0]
    if not find_plan(read_plans_index(c.bucket, c.sub), plan_id):
        return jresp({"error": "plan not found"}, 404)
    body = c.body()
    if "weeks" not in body:
        return jresp({"error": "Missing weeks"}, 400)
    return _save_own_plan_weeks(c, plan_id, body)


def h_active_plan_weeks_get(c):
    active = get_active_plan(c.bucket, c.sub)
    # планов нет — пустые недели, план строится через конструктор
    return _plan_weeks_resp(c, active["id"] if active else None)


def h_active_plan_weeks_post(c):
    body = c.body()
    if "weeks" not in body:
        return jresp({"error": "Missing weeks"}, 400)
    active = get_active_plan(c.bucket, c.sub)
    if not active:
        return jresp({"error": "no active plan"}, 400)
    if body.get("base_plan_id") not in (None, active["id"]):
        # Активным успели сделать другой план, а номера версий у планов свои.
        return _plan_stale()
    return _save_own_plan_weeks(c, active["id"], body)


def h_runs_get(c):
    active = [r for r in read_runs(c.bucket, c.sub) if not r.get("deleted", False)]
    return jresp(active, 200)


# ── Старты и сайт старта (#30) ───────────────────────────────────────────────
# Старты собираются из планов самого пользователя: чужой ключ старта не
# найдётся в его списке — 404, отдельной проверки доступа не нужно.

START_ACTIONS = {"confirm": "confirmed", "manual": "confirmed", "reject": "rejected", "clear": "cleared"}


def _starts_view(c, cfg=None):
    available = start_search_available(cfg if cfg is not None else read_llm_config(c.bucket))
    return build_user_starts(c.bucket, c.sub, search_available=available), available


def _find_start(c, key, cfg=None):
    if not START_KEY_RE.match(key or ""):
        return None
    starts, _ = _starts_view(c, cfg)
    return next((s for s in starts if s["key"] == key), None)


def h_news_get(c):
    return jresp({"items": build_user_news(c.bucket, c.sub)}, 200)


def h_starts_get(c):
    starts, available = _starts_view(c)
    return jresp({"starts": starts, "search_available": available}, 200)


def h_start_site_post(c):
    start = _find_start(c, c.args[0])
    if not start:
        return jresp({"error": "start not found"}, 404)
    body = c.body()
    action, url = body.get("action"), body.get("url")
    if action not in START_ACTIONS:
        return validation_failed({"action": "одно из: " + ", ".join(START_ACTIONS)})
    if action != "clear" and not start_url_domain(url):
        return validation_failed({"url": "нужен адрес http:// или https:// не длиннее 500 символов"})
    source = "manual" if action == "manual" else (
        body.get("source") if body.get("source") in START_SITE_SOURCES else "search")
    status = START_ACTIONS[action]
    ref = {"name": start["name"], "date": start["date"]}
    write_start_site(c.bucket, c.sub, start["key"], status, url, source, ref, c.sub,
                     clean_change_reason(body.get("reason")) or "")
    # Сайт, которого нет в каталоге, — предложение администратору (#29)
    if status == "confirmed" and not start["catalog_id"]:
        write_catalog_suggestion(c.bucket, c.sub, {**ref, "city": start["city"]}, url.strip(), source)
    return jresp({"start": _find_start(c, start["key"])}, 201)


def h_start_site_search(c):
    cfg = read_llm_config(c.bucket)
    start = _find_start(c, c.args[0], cfg)
    if not start:
        return jresp({"error": "start not found"}, 404)
    if not start_search_available(cfg):
        return jresp({"error": "search_unavailable"}, 400)
    # Сайт уже есть или поиск уже был — повторно не ищем и попытку не тратим
    if start["site"] or start["search"]["done"]:
        return jresp({"start": start}, 200)
    limit = _ai_limit(c)
    try:
        reserved = reserve_advice_usage(c.bucket, c.sub, limit)
    except UsageBusy:
        return jresp({"error": "usage_busy"}, 429)
    if reserved is None:
        return jresp({"error": "daily_limit_reached", "limit": limit}, 429)
    try:
        found = search_start_site(cfg, {"name": start["name"], "date": start["date"]},
                                  start["city"], start["rejected"])
    except Exception as e:
        release_advice_usage(c.bucket, c.sub)
        logging.warning("start site search failed: %s", e)
        return jresp({"error": "search_failed"}, 502)
    write_start_search(c.bucket, c.sub, start["key"], found)
    return jresp({"start": _find_start(c, start["key"], cfg),
                  "usage": {"count": reserved["count"], "limit": limit}}, 200)


def h_load(c):
    # Нагрузка по двум осям (#66) — только своя: пользователь из токена,
    # параметров, меняющих, чьи данные читать, у маршрута нет.
    return jresp(build_training_load(c.bucket, c.sub), 200)


def h_runs_post(c):
    body = c.body()
    if not body:
        return jresp({"error": "Invalid JSON"}, 400)
    for field in ["date", "dist"]:
        if field not in body:
            return jresp({"error": f"Missing field: {field}"}, 400)
    index = read_plans_index(c.bucket, c.sub)
    clean, errors = clean_run(body, index)
    if errors:
        return validation_failed(errors)
    base_version, bad = _base_version(body)
    if bad:
        return bad
    # Привязка к плану (#25, #71): ключ plan_id пришёл — пишется он (null —
    # без плана); ключа нет — при правке прежний план, у новой пробежки — план
    # по её дате. Поэтому в run переносятся только пришедшие поля.
    run = {"id": clean["id"] or _new_id(), **{f: clean[f] for f in RUN_FIELDS if f in clean}}
    try:
        entry = save_run(c.bucket, c.sub, run, fit_token=clean["fit_token"],
                         base_version=base_version,
                         change_reason=clean_change_reason(body.get("change_reason")),
                         created_by=c.email,
                         default_plan=lambda day: plan_for_date(c.bucket, c.sub, index, day))
    except FitTokenInvalid:
        # Токена нет или он просрочен. Прочие сбои — не ошибка запроса:
        # они уходят в лог и отдаются как internal_error.
        return jresp({"error": "Failed to attach FIT details: "
                               "token expired or invalid"}, 400)
    except RunStale:
        return jresp({"error": "run_stale"}, 409)
    except EntityDeleted:
        return jresp({"error": "run_deleted"}, 409)
    return jresp(entry, 201)


def h_runs_delete(c):
    run_id, bad = c.query_id()
    if bad:
        return bad
    target = delete_run(c.bucket, c.sub, run_id, deleted_by=c.email)
    if not target:
        return jresp({"error": "Run not found"}, 404)
    return jresp({"soft_deleted": run_id, "deleted_at": target["deleted_at"]}, 200)


def h_runs_hidden(c):
    return jresp(_hidden(read_runs(c.bucket, c.sub)), 200)


def h_run_restore(c):
    run = restore_run(c.bucket, c.sub, int(c.args[0]), restored_by=c.email)
    if not run:
        return jresp({"error": "Run not found"}, 404)
    return jresp(run, 200)


def h_run_history(c):
    history = read_run_history(c.bucket, c.sub, int(c.args[0]))
    if history is None:
        return jresp({"error": "Run not found"}, 404)
    return jresp(history, 200)


# ── Garmin Connect (#107) ─────────────────────────────────────────────────────
#
# Режим выпуска (GARMIN_MODE): off — маршрутов будто нет (404); admin —
# подключаться может только администратор; all — все одобренные. Статус,
# отключение, согласие и удаление работают в admin и all для всех, у кого
# есть подключение: откат на admin не отнимает у них контроль над данными.

GARMIN_ERASE_CONFIRM = "erase"
_PKCE_VERIFIER = re.compile(r"^[A-Za-z0-9\-._~]{43,128}$")


def garmin_visible(bucket, user):
    """Показывать ли блок Garmin (флаг в /me)."""
    if garmin.available_to(user):
        return True
    if garmin.mode() == "off":
        return False
    conn = read_connection(bucket, user["sub"]) or {}
    return bool(conn) and conn.get("status") != DISCONNECTED


def _garmin_off():
    return jresp({"error": "Not found"}, 404) if garmin.mode() == "off" else None


def h_garmin_get(c):
    return _garmin_off() or jresp(garmin.status(c.bucket, c.sub), 200)


def h_garmin_connect(c):
    if not garmin.available_to(c.user):
        return jresp({"error": "Not found"}, 404)
    body = c.body()
    code, verifier = body.get("code"), body.get("code_verifier")
    if not isinstance(code, str) or not 0 < len(code) <= 512:
        return jresp({"error": "Invalid code"}, 400)
    if not isinstance(verifier, str) or not _PKCE_VERIFIER.match(verifier):
        return jresp({"error": "Invalid code_verifier"}, 400)
    try:
        garmin.connect(c.bucket, c.sub, code, verifier)
    except GarminAccountInUse:
        return jresp({"error": "garmin_account_in_use"}, 409)
    except GarminError as exc:
        # Шаг, статус и код ошибки Garmin — без кода, code_verifier и токенов
        logging.warning("garmin: подключение не удалось: шаг=%s статус=%s error=%s "
                        "описание=%s (%s)", exc.step, exc.status, exc.error,
                        exc.description, exc)
        return jresp({"error": "garmin_exchange_failed"}, 502)
    # Только что спросили права — в pending не переспрашиваем сразу же
    return jresp(garmin.status(c.bucket, c.sub, resolve=False), 200)


def h_garmin_disconnect(c):
    off = _garmin_off()
    if off:
        return off
    result = garmin.disconnect(c.bucket, c.sub)
    return jresp({**garmin.status(c.bucket, c.sub, resolve=False), **result}, 200)


def h_garmin_ai_consent(c):
    off = _garmin_off()
    if off:
        return off
    granted = c.body().get("granted")
    if not isinstance(granted, bool):
        return jresp({"error": "Invalid granted"}, 400)
    garmin.set_ai_consent(c.bucket, c.sub, granted, PRIVACY_REVISION)
    return jresp(garmin.status(c.bucket, c.sub, resolve=False), 200)


def h_garmin_erase(c):
    off = _garmin_off()
    if off:
        return off
    if c.body().get("confirm") != GARMIN_ERASE_CONFIRM:
        return jresp({"error": "confirmation_required"}, 400)
    return _garmin_erase(c, c.sub)


def h_admin_garmin_erase(c):
    body = c.body()
    target = body.get("sub")
    if not isinstance(target, str) or not target:
        return jresp({"error": "Invalid sub"}, 400)
    if body.get("confirm") != GARMIN_ERASE_CONFIRM:
        return jresp({"error": "confirmation_required"}, 400)
    return _garmin_erase(c, target)


def _garmin_erase(c, sub):
    # Память ИИ-тренера меняли параллельно трижды подряд (решение 13.6б):
    # удаление безопасно повторить — сделанное не теряется
    try:
        return jresp(garmin.erase(c.bucket, sub, author=c.email), 200)
    except AICoachError as e:
        if str(e) != "memory_busy":
            raise
        return jresp({"error": "memory_busy"}, 409)


TERMS_ACCEPT_PATH = "/terms/accept"


def h_terms_accept(c):
    """POST /terms/accept {revision} — принять текущую редакцию соглашения (#111)."""
    revision = c.body().get("revision")
    if revision != TERMS_REVISION:
        return jresp({"error": "terms_revision_mismatch", "terms_revision": TERMS_REVISION}, 409)
    terms_store.accept(c.bucket, c.sub, c.user.get("email"), revision)
    return jresp({"ok": True, "terms": {"current": TERMS_REVISION, "accepted": revision}}, 200)


GARMIN_PUSH_RE = re.compile(r"^/garmin/push/([A-Za-z0-9_-]{16,256})$")
GARMIN_TASK_PATH = "/garmin/tasks/process"

TELEGRAM_WEBHOOK_PATH = "/telegram/webhook"
TELEGRAM_TASK_PATH = "/telegram/tasks/turn"


def is_garmin_service_path(path):
    """Служебные маршруты Garmin: без Google-токена пользователя."""
    return path == GARMIN_TASK_PATH or path.startswith("/garmin/push/")


def is_telegram_service_path(path):
    """Служебные маршруты Telegram (#43): без Google-токена пользователя —
    их зовут Telegram (секрет в заголовке) и Cloud Tasks (OIDC-токен)."""
    return path in (TELEGRAM_WEBHOOK_PATH, TELEGRAM_TASK_PATH)


def _not_found():
    return jresp({"error": "Not found"}, 404)


def verify_task_token(request):
    """OIDC-токен задачи Cloud Tasks очереди Garmin: подпись Google,
    аудитория — адрес функции, почта — сервисный аккаунт очереди.

    Проверка общая с очередью Telegram (#43, решение 3) и живёт в
    gcp_rest.verify_task_token; здесь — только значения Garmin."""
    return gcp_rest.verify_task_token(request, GARMIN_TASKS_SA, GARMIN_TASKS_URL,
                                      _GOOGLE_TRANSPORT)


def handle_garmin_service(request, path):
    """POST /garmin/push/<ключ> — приём уведомлений Garmin; POST
    /garmin/tasks/process — разбор одного из них задачей Cloud Tasks. Чужие
    запросы получают 404, как несуществующий путь."""
    if garmin.mode() == "off" or request.method != "POST":
        return _not_found()
    bucket = get_storage_client().bucket(BUCKET_NAME)
    if path == GARMIN_TASK_PATH:
        if not verify_task_token(request):
            return _not_found()
        name = (request.get_json(silent=True) or {}).get("inbox")
        if not isinstance(name, str) or not re.match(r"^[0-9T]+-[0-9a-f]+$", name):
            return jresp({"error": "Invalid inbox"}, 400)
        try:
            retries = int(request.headers.get("X-CloudTasks-TaskRetryCount") or 0)
        except ValueError:
            retries = 0
        outcome = garmin.process(bucket, name, retries=retries)  # сбой — 500, повтор
        return jresp({"ok": True, "outcome": outcome}, 200)
    key = GARMIN_PUSH_RE.match(path)
    client_id = request.headers.get("garmin-client-id") or ""
    if not (key and GARMIN_PUSH_KEY and GARMIN_CLIENT_ID
            and hmac.compare_digest(key.group(1), GARMIN_PUSH_KEY)
            and hmac.compare_digest(client_id, GARMIN_CLIENT_ID)):
        return _not_found()
    count = garmin.accept_push(bucket, request.get_json(silent=True) or {})
    return jresp({"ok": True, "accepted": count}, 200)


# ── Telegram (#43): привязка в профиле ────────────────────────────────────────
# Как у Garmin: маршруты отвечают 404 при выключенном боте и недоступном
# пользователю режиме — перебором существование привязки не узнать.

def _telegram_unavailable(c):
    """Ответ 404, когда ботом пользоваться нельзя: выключен или режим admin
    для не-администратора. None — маршруты открыты."""
    if not telegram_bot.available_to(c.user):
        return jresp({"error": "Not found"}, 404)
    return None


def h_telegram_get(c):
    off = _telegram_unavailable(c)
    if off:
        return off
    link = telegram_store.read_link(c.bucket, c.sub) or {}
    linked = link.get("status") == telegram_store.LINKED
    return jresp({
        "linked": linked,
        "username": f"@{link['username']}" if linked and link.get("username") else None,
        "linked_at": link.get("linked_at") if linked else None,
        "bot": TELEGRAM_BOT_USERNAME or None,
        # включены ли данные Garmin в ходах бота (спека «Состояние привязки»):
        # о флаге стенда сайт знает только отсюда
        "garmin": TELEGRAM_GARMIN == "on",
    }, 200)


def h_telegram_link_post(c):
    """Одноразовая ссылка привязки: код — 32 символа, действует 10 минут,
    срабатывает один раз. В бакете — только хеш кода."""
    off = _telegram_unavailable(c)
    if off:
        return off
    if not TELEGRAM_BOT_USERNAME:
        return jresp({"error": "telegram_bot_not_configured"}, 503)
    code, expires_at = telegram_store.issue_link_code(c.bucket, c.sub, c.email)
    return jresp({"url": f"https://t.me/{TELEGRAM_BOT_USERNAME}?start={code}",
                  "expires_at": expires_at}, 201)


def h_telegram_unlink_post(c):
    """Отвязка из профиля: логическая, сообщение в чат — отвязку не отменяет."""
    off = _telegram_unavailable(c)
    if off:
        return off
    link = telegram_store.unlink_account(c.bucket, c.sub, created_by=c.email)
    if link and link.get("telegram_user_id"):
        try:
            telegram_client.send_message(link["telegram_user_id"],
                                         telegram_bot.UNLINKED_TEXT)
        except telegram_client.TelegramError as exc:
            logging.warning("telegram: сообщение об отвязке в чат %s не ушло: %s",
                            link["telegram_user_id"], exc)
    return jresp({"linked": False}, 200)


def handle_telegram_service(request, path):
    """POST /telegram/webhook — приём обновлений Telegram (секрет стенда в
    заголовке X-Telegram-Bot-Api-Secret-Token); POST /telegram/tasks/turn —
    ход по вопросу из бота (токен сервисного аккаунта очереди Telegram).
    Чужие запросы и любой запрос при выключенном боте — 404, как
    несуществующий путь (design, решения 1–2).

    Ход, сборку контекста, запись памяти и проверку «почему закрыт API»
    модуль бота получает от api: тесты подменяют их на этом уровне."""
    if telegram_bot.mode() == "off" or request.method != "POST":
        return _not_found()
    bucket = get_storage_client().bucket(BUCKET_NAME)
    if path == TELEGRAM_WEBHOOK_PATH:
        secret = request.headers.get("X-Telegram-Bot-Api-Secret-Token") or ""
        if not (TELEGRAM_WEBHOOK_SECRET
                and hmac.compare_digest(secret, TELEGRAM_WEBHOOK_SECRET)):
            return _not_found()
        status = telegram_bot.handle_update(
            bucket, request.get_json(silent=True) or {}, closed_reason=api_closed_reason)
        return jresp({"ok": True}, status)
    if not gcp_rest.verify_task_token(request, TELEGRAM_TASKS_SA, TELEGRAM_TASKS_URL,
                                      _GOOGLE_TRANSPORT):
        return _not_found()
    try:
        retries = int(request.headers.get("X-CloudTasks-TaskRetryCount") or 0)
    except ValueError:
        retries = 0
    status = telegram_bot.handle_turn_task(
        bucket, request.get_json(silent=True) or {}, closed_reason=api_closed_reason,
        ask=_ask_llm, build_turn=build_ai_turn, write_memory=write_ai_memory,
        retries=retries)
    return jresp({"ok": status == 200}, status)


# ── Таблица маршрутов (#36) ───────────────────────────────────────────────────
#
# (метод, шаблон пути, хендлер, только для админа). Раньше это была цепочка
# if-ов, где корректность держалась на порядке строк: /advise/preview обязан
# был стоять выше /advise, /profile/history — выше /profile. Здесь шаблоны
# заякорены, поэтому порядок объявления ни на что не влияет.

ROUTES = [
    ("GET",    r"^/admin/users$",                h_admin_users,          True),
    ("POST",   r"^/admin/users/(approve|reject)$", h_admin_user_status,  True),
    ("POST",   r"^/admin/users/coach$",          h_admin_user_coach,     True),
    ("POST",   r"^/admin/migrate-legacy$",       h_admin_migrate_legacy, True),
    ("POST",   r"^/admin/migrate-history$",      h_admin_migrate_history, True),
    ("POST",   r"^/admin/users/garmin-erase$",   h_admin_garmin_erase,   True),

    ("GET",    r"^/garmin$",                     h_garmin_get,           False),
    ("POST",   r"^/garmin/connect$",             h_garmin_connect,       False),
    ("POST",   r"^/garmin/disconnect$",          h_garmin_disconnect,    False),
    ("POST",   r"^/garmin/ai-consent$",          h_garmin_ai_consent,    False),
    ("POST",   r"^/garmin/erase$",               h_garmin_erase,         False),

    ("GET",    r"^/telegram$",                    h_telegram_get,         False),
    ("POST",   r"^/telegram/link$",               h_telegram_link_post,   False),
    ("POST",   r"^/telegram/unlink$",             h_telegram_unlink_post, False),

    ("GET",    r"^/coaches$",                    h_coaches,              False),
    ("GET",    r"^/my/coach$",                   h_my_coach_get,         False),
    ("POST",   r"^/my/coach$",                   h_my_coach_post,        False),
    ("GET",    r"^/my/coach/chat$",              h_my_chat_get,          False),
    ("POST",   r"^/my/coach/chat$",              h_my_chat_post,         False),
    ("POST",   r"^/my/coach/chat/read$",         h_my_chat_read,         False),
    ("POST",   r"^/my/coach/plan-edit$",         h_my_coach_plan_edit,   False),

    ("GET",    r"^/coach/athletes$",                                    h_coach_athletes,        False),
    ("GET",    r"^/coach/athletes/([\w-]+)/plans$",                     h_coach_plans,           False),
    ("POST",   r"^/coach/athletes/([\w-]+)/plans$",                     h_coach_plan_create,     False),
    ("POST",   r"^/coach/athletes/([\w-]+)/plans/([\w-]+)/meta$",       h_coach_plan_meta,       False),
    ("GET",    r"^/coach/athletes/([\w-]+)/plans/([\w-]+)/weeks$",      h_coach_plan_weeks,      False),
    ("POST",   r"^/coach/athletes/([\w-]+)/plans/([\w-]+)/weeks$",      h_coach_plan_weeks_post, False),
    ("GET",    r"^/coach/athletes/([\w-]+)/plans/([\w-]+)/history$",    h_coach_plan_history,    False),
    ("GET",    r"^/coach/athletes/([\w-]+)/plans/([\w-]+)/compliance$", h_coach_plan_compliance, False),
    ("GET",    r"^/coach/athletes/([\w-]+)/plans/([\w-]+)/weather$",    h_coach_plan_weather,    False),
    ("GET",    r"^/coach/athletes/([\w-]+)/runs$",                      h_coach_runs,            False),
    ("GET",    r"^/coach/athletes/([\w-]+)/runs/(\d+)/details$",        h_coach_run_details,     False),
    ("GET",    r"^/coach/athletes/([\w-]+)/load$",                      h_coach_load,            False),
    ("GET",    r"^/coach/athletes/([\w-]+)/chat$",                      h_coach_chat_get,        False),
    ("POST",   r"^/coach/athletes/([\w-]+)/chat$",                      h_coach_chat_post,       False),
    ("POST",   r"^/coach/athletes/([\w-]+)/chat/read$",                 h_coach_chat_read,       False),

    ("POST",   r"^/runs/parse-fit$",             h_parse_fit,            False),
    ("GET",    r"^/runs/(\d+)/details$",         h_run_details,          False),
    ("GET",    r"^/runs/hidden$",                h_runs_hidden,          False),
    ("GET",    r"^/runs/(\d+)/history$",         h_run_history,          False),
    ("POST",   r"^/runs/(\d+)/restore$",         h_run_restore,          False),
    ("GET",    r"^/load$",                       h_load,                 False),
    ("GET",    r"^/starts$",                     h_starts_get,           False),
    ("GET",    r"^/news$",                       h_news_get,             False),
    ("POST",   r"^/starts/([0-9a-z-]+)/site$",   h_start_site_post,      False),
    ("POST",   r"^/starts/([0-9a-z-]+)/site/search$", h_start_site_search, False),

    ("GET",    r"^/config/llm$",                 h_llm_config_get,       True),
    ("POST",   r"^/config/llm$",                 h_llm_config_post,      True),
    ("POST",   r"^/config/llm/test$",            h_llm_config_test,      True),

    ("GET",    r"^/advise/preview$",             h_advise_preview,       False),

    ("GET",    r"^/ai-coach/threads$",                     h_ai_threads_get,    False),
    ("POST",   r"^/ai-coach/threads$",                     h_ai_threads_post,   False),
    ("GET",    r"^/ai-coach/threads/([\w-]+)$",            h_ai_thread_get,     False),
    ("POST",   r"^/ai-coach/threads/([\w-]+)/archive$",    h_ai_thread_archive, False),
    ("POST",   r"^/ai-coach/threads/([\w-]+)/messages$",   h_ai_message_post,   False),
    ("POST",   r"^/ai-coach/threads/([\w-]+)/messages/([\w-]+)/apply$", h_ai_proposal_apply, False),
    ("POST",   r"^/ai-coach/threads/([\w-]+)/messages/([\w-]+)/weeks$", h_ai_plan_weeks, False),
    ("POST",   r"^/ai-coach/threads/([\w-]+)/messages/([\w-]+)/create-plan$", h_ai_create_plan, False),
    ("GET",    r"^/ai-coach/memory$",                      h_ai_memory_get,     False),
    ("POST",   r"^/ai-coach/memory$",                      h_ai_memory_post,    False),
    ("GET",    r"^/ai-coach/memory/history$",              h_ai_memory_history, False),

    ("GET",    r"^/profile$",                    h_profile_get,          False),
    ("POST",   r"^/profile$",                    h_profile_post,         False),
    ("GET",    r"^/profile/history$",            h_profile_history,      False),
    ("GET",    r"^/weather/geocode$",            h_weather_geocode,      False),

    ("GET",    r"^/races$",                      h_races_get,            False),
    ("POST",   r"^/races$",                      h_races_post,           False),
    ("DELETE", r"^/races$",                      h_races_delete,         False),
    ("GET",    r"^/races/hidden$",               h_races_hidden,         False),
    ("GET",    r"^/races/(\d+)/history$",        h_race_history,         False),
    ("POST",   r"^/races/(\d+)/restore$",        h_race_restore,         False),

    ("GET",    r"^/plans$",                      h_plans_get,            False),
    ("POST",   r"^/plans$",                      h_plans_post,           False),
    ("POST",   r"^/plans/active$",               h_plan_activate,        False),
    ("POST",   r"^/plans/([\w-]+)/meta$",        h_plan_meta,            False),
    ("POST",   r"^/plans/([\w-]+)/archive$",     h_plan_archive,         False),
    ("GET",    r"^/plans/([\w-]+)/weeks$",       h_plan_weeks_get,       False),
    ("POST",   r"^/plans/([\w-]+)/weeks$",       h_plan_weeks_post,      False),
    ("GET",    r"^/plans/([\w-]+)/history$",     h_plan_history,         False),
    ("GET",    r"^/plans/([\w-]+)/compliance$",  h_plan_compliance,      False),
    ("GET",    r"^/plans/([\w-]+)/weather$",     h_plan_weather,         False),

    ("GET",    r"^/plan$",                       h_active_plan_weeks_get,  False),
    ("POST",   r"^/plan$",                       h_active_plan_weeks_post, False),

    ("GET",    r"^/$",                           h_runs_get,             False),
    ("POST",   r"^/$",                           h_runs_post,            False),
    ("DELETE", r"^/$",                           h_runs_delete,          False),
]


def match_route(path, method):
    """(маршрут, совпадение, разрешённые методы).

    Сначала собираем все маршруты с совпавшим путём, потом выбираем по методу —
    поэтому неизвестный метод на известном пути даёт единообразный 405 с Allow,
    а не проваливается в другую ветку.
    """
    matched = [(route, m) for route in ROUTES
               if (m := re.match(route[1], path))]
    if not matched:
        return None, None, None
    for route, m in matched:
        if route[0] == method:
            return route, m, None
    return None, None, sorted({r[0] for r, _ in matched} | {"OPTIONS"})


# ── HTTP handler ──────────────────────────────────────────────────────────────

def _body_limit(path):
    return MAX_FIT_BODY_BYTES if path == "/runs/parse-fit" else MAX_JSON_BODY_BYTES


def _too_large(limit):
    return jresp({"error": "payload_too_large", "limit_bytes": limit}, 413)


def api_closed_reason(bucket, user):
    """Почему пользователю закрыто API: terms_not_accepted | pending_approval
    | rejected | None (#43, решение 7).

    Одна проверка для сайта и бота: сайт переводит причину в коды ответа,
    бот — в фразу «Доступ приостановлен». None — API открыт.
    """
    if not terms_store.has_accepted_current(bucket, user["sub"]):
        return "terms_not_accepted"
    if user["status"] != "approved":
        return "pending_approval" if user["status"] == "pending" else "rejected"
    return None


def handle_request(request):
    if request.method == "OPTIONS":
        return ("", 204, CORS_HEADERS)

    path = request.path.rstrip("/") or "/"

    # Предел размера тела (#53) — до всего остального: объявленная длина
    # известна сразу. content_length есть не у всякого запроса, поэтому getattr.
    limit = _body_limit(path)
    if (getattr(request, "content_length", None) or 0) > limit:
        return _too_large(limit)
    # Тело без объявленной длины (chunked) так не поймать. Тот же предел
    # отдаём фреймворку: он оборвёт чтение и поднимет ошибку с кодом 413 —
    # её разбирает except внизу. Там, где атрибут только для чтения, остаётся
    # проверка выше.
    try:
        request.max_content_length = limit
    except AttributeError:
        pass

    # Служебные маршруты Garmin (#107) — до Google-аутентификации: их зовут
    # Garmin (ключ в адресе) и Cloud Tasks (OIDC-токен), а не пользователь.
    if is_garmin_service_path(path):
        return handle_garmin_service(request, path)

    # Служебные маршруты Telegram (#43) — по той же причине: вебхук зовёт
    # Telegram (секрет в заголовке), задачу — Cloud Tasks.
    if is_telegram_service_path(path):
        return handle_telegram_service(request, path)

    token_info = verify_token(request)
    if not token_info:
        return jresp({"error": "Unauthorized"}, 401)

    client = get_storage_client()
    bucket = client.bucket(BUCKET_NAME)

    try:
        user = resolve_user(bucket, token_info)
    except RegistrationClosed:
        return jresp({"error": "registration_closed"}, 403)
    except StorageBusy:
        return jresp({"error": "storage_busy"}, 503)

    # /me вне таблицы намеренно: он обязан отвечать до проверки одобрения —
    # именно из него фронт узнаёт, что заявка ещё на рассмотрении.
    if path == "/me":
        return jresp({"status": user["status"], "role": user["role"],
                      "email": user.get("email"), "name": user.get("name"),
                      "is_coach": bool(user.get("is_coach")),
                      "coach": current_coach(bucket, user["sub"]),
                      "garmin": user["status"] == "approved" and garmin_visible(bucket, user),
                      "telegram": user["status"] == "approved"
                                  and telegram_bot.available_to(user),
                      "terms": terms_store.terms_status(bucket, user["sub"])},
                     200)

    # Принятие соглашения (#111) тоже вне таблицы: принимать нужно и с заявкой
    # на рассмотрении, и до принятия, когда остальное API закрыто.
    if path == TERMS_ACCEPT_PATH:
        if request.method != "POST":
            return jresp({"error": "Method not allowed"}, 405, {"Allow": "POST"})
        try:
            return h_terms_accept(Ctx(request, bucket, user, ()))
        except StorageBusy:
            return jresp({"error": "storage_busy"}, 503)

    # Без принятия текущей редакции соглашения закрыто всё остальное — при любом
    # статусе и роли, до проверки одобрения и до разбора пути (#111). Не одобрен
    # → 403 на всё остальное, ещё до разбора маршрута: иначе по коду ответа
    # можно было бы перебирать существующие пути. Причину проверяет одна
    # функция для сайта и бота (#43, решение 7).
    closed = api_closed_reason(bucket, user)
    if closed == "terms_not_accepted":
        return jresp({"error": "terms_not_accepted", "terms_revision": TERMS_REVISION}, 403)
    if closed:
        return jresp({"error": closed, "status": user["status"]}, 403)

    route, match, allow = match_route(path, request.method)
    if allow:
        return jresp({"error": "Method not allowed"}, 405, {"Allow": ", ".join(allow)})
    if not route:
        return jresp({"error": "Not found"}, 404)

    _, _, handler, admin_only = route
    if admin_only and user["role"] != "admin":
        return jresp({"error": "forbidden"}, 403)

    try:
        return handler(Ctx(request, bucket, user, match.groups()))
    except ai_turn.TurnError as e:
        # Ход (или генерация недель) не состоялся: код причины и статус —
        # из TurnError, тела ответов — как до выноса хода (#43).
        return turn_error_response(e)
    except Forbidden:
        return jresp({"error": "forbidden"}, 403)
    except EditNotAllowed:
        return jresp({"error": "edit_not_allowed"}, 403)
    except PlansIndexBusy:
        # Реестр планов всё время меняют параллельно (#60): повтор поможет,
        # поэтому это не ошибка сервера.
        return jresp({"error": "plans_busy"}, 503)
    except StorageBusy:
        # Объект всё время меняют параллельно (#35) — повтор поможет.
        return jresp({"error": "storage_busy"}, 503)
    except RunNotFound:
        return jresp({"error": "run not found"}, 404)
    except NoCoach:
        return jresp({"error": "no_coach"}, 409)
    except Exception as e:
        if getattr(e, "code", None) == 413:     # тело больше max_content_length
            return _too_large(limit)
        # Текст исключения клиенту не отдаём (#53): в нём бывают пути объектов
        # и ответы провайдера. Он уходит в лог вместе с трассировкой.
        logging.exception("Unhandled error: %s %s", request.method, path)
        return jresp({"error": "internal_error"}, 500)
