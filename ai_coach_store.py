"""ИИ-тренер: разборы (#46), правки плана (#46), память (#80), новый план (#69).

Вынесено из storage.py (#103). Разбор — ветка диалога спортсмена с моделью в
его namespace. Ход модели собирает build_ai_turn: контекст, пробежки в фокусе,
память, прошлые разборы, а для разбора «Новый план» — бриф, оценку цели и
каркас (plan_builder_turn). Сам запрос к модели делает api через llm_client.

Зависит от gcs_store и от storage (планы, пробежки, результаты, контекст LLM);
storage этот модуль не импортирует, его вызывает только api.
"""
import hashlib
import json
import logging
import re
import secrets as secrets_mod
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

from compliance import (DEFAULT as UNDATED, anchor_source, parse_planned_day, planned_for_date,
                        to_date, week_days, week_window)
from config import AI_PLAN_CHUNK_WEEKS, AI_PLAN_PARALLEL
from domain import (MEMORY_FACTS_MAX, MEMORY_KIND_LABELS, MEMORY_OPS_MAX, MEMORY_TEXT_MAX,
                    TYPE_LABELS)
from gcs_store import (VersionStale, _dumps, _load_json_objects, _message_ids,
                       _next_message_id, _read_json, commit_version, create_json,
                       create_unique_json, p_ai_applied, p_ai_applied_prefix, p_ai_archived,
                       p_ai_memory_manifest, p_ai_memory_ver, p_ai_msg, p_ai_msg_prefix,
                       p_ai_root, p_ai_thread, version_chain)
from coach_store import CHAT_TEXT_MAX
from llm_client import parse_llm_json
from llm_prompt import (PLAN_WEEKS_PROMPT, coach_chat_data, coach_chat_instructions,
                        format_brief_block, format_chunk_days, format_context_for_llm,
                        format_goal_assessment, format_memory_block, format_outline_block,
                        format_past_threads, format_plan_window, format_run_focus,
                        format_thread_start, plan_builder_data, plan_builder_instructions,
                        plan_weeks_data)
from plan_builder import (assemble_weeks, brief_calendar, chunk_rows, chunks, clean_brief,
                          clean_chunk, clean_outline, draft_warnings, goal_assessment,
                          outline_warnings, race_day, target_label)
from run_structure import steady
from storage import (PlanStale, _Unchanged, _new_plan_card,
                     _update_plans_index, build_llm_context, clean_plan_weeks,
                     compute_hr_drift, find_plan, garmin_filtered_runs, get_active_plan, run_for_model,
                     half_paces,
                     hr_zone_minutes, plan_author, plan_dating_start, read_plan_manifest,
                     read_plan_version, read_plan_weeks, read_plans_index, read_races,
                     read_run_details, read_runs, save_plan_weeks)


# ── Разборы с ИИ-тренером (#46) ───────────────────────────────────────────────
# Разбор — ветка диалога спортсмена с LLM. Хранится как чат с тренером:
# карточка ветки и каждое сообщение — отдельные неизменяемые объекты. Скрытие
# разбора — объект-событие рядом; сама ветка остаётся в хранилище.

AI_TITLE_MAX = 80
# Переписка разбора уходит модели целиком, пока помещается в столько
# символов; у более длинной начало заменяет его краткое содержание (#82).
AI_HISTORY_CHARS = 40000
AI_FOCUS_WINDOW = 12          # пробежки, прикреплённые к стольким последним репликам, — в фокусе
AI_SUMMARY_MAX = 1000         # краткое содержание разбора, которое пишет модель (#82)
AI_PAST_THREADS = 5           # столько прошлых разборов модель видит кратко (#82)
_AI_ID_TIME = "%Y%m%dT%H%M%S%f"
_AI_THREAD_ID_RE = re.compile(r"^\d{8}T\d{12}-[0-9a-f]{8}$")
_AI_MSG_ID_RE = re.compile(r"^\d{8}T\d{12}-(athlete|ai)-[0-9a-f]{8}$")


class AICoachError(ValueError):
    """Запрос к разбору не принят. Код причины — str(исключения)."""


def clean_ai_text(text):
    text = text.strip() if isinstance(text, str) else ""
    if not text:
        raise AICoachError("empty_message")
    if len(text) > CHAT_TEXT_MAX:
        raise AICoachError("message_too_long")
    return text


def find_own_run(bucket, sub, run_id):
    """Своя не скрытая пробежка по id; None — такой нет.

    Читается только журнал самого пользователя, поэтому чужой id здесь
    просто не находится — отдельной проверки владения не нужно.
    """
    try:
        run_id = int(run_id)
    except (TypeError, ValueError):
        return None
    return next((r for r in read_runs(bucket, sub)
                 if r.get("id") == run_id and not r.get("deleted", False)), None)


def run_title(run):
    """«Длительный 14.2 км · 2026-10-03» — подпись пробежки в разборе."""
    label = TYPE_LABELS.get(run.get("type"), "тренировка").capitalize()
    try:
        dist = f"{float(run.get('dist')):g} км"
    except (TypeError, ValueError):
        dist = ""
    return " · ".join(part for part in (f"{label} {dist}".strip(), run.get("date")) if part)


AI_PLAN_THREAD_TITLE = "Новый план"


def create_ai_thread(bucket, sub, title, run=None, created_by="api", kind=None,
                     channel="web"):
    """Заводит разбор и возвращает его карточку. LLM здесь не вызывается.

    run — пробежка, которой разбор посвящён: она остаётся в фокусе на всём
    его протяжении и даёт заголовок, если своего не задали.

    kind="plan" — разбор нового плана (#69): пробежки разбора у него нет,
    run игнорируется. Другой kind здесь не принимается — его отсекает
    маршрут кодом invalid_kind.

    channel — откуда разбор: "web" (сайт) или "telegram" (бот #43); реплики
    без канала считаются пришедшими с сайта.
    """
    title = " ".join(str(title or "").split())[:AI_TITLE_MAX]
    if kind == "plan":
        run = None
    # Локально: garmin импортирует этот модуль (erase_garmin_ai).
    import garmin

    def make():
        now = datetime.utcnow()
        thread = {
            "id": f"{now.strftime(_AI_ID_TIME)}-{secrets_mod.token_hex(4)}",
            "kind": "plan" if kind == "plan" else ("run" if run else "general"),
            "channel": channel,
            "run_id": run["id"] if run else None,
            "title": title or (AI_PLAN_THREAD_TITLE if kind == "plan"
                               else run_title(run) if run else "Разбор"),
            "status": "active",
            "created_at": now.isoformat() + "Z",
            "created_by": created_by,
        }
        # Подпись «Garmin [модель]» — снимок рядом с названием (решения 2 и 3
        # garmin-attribution-coach-runs): остаётся, когда пробежку скрыли.
        if run:
            attribution = garmin.source_label(run)
            if attribution:
                thread["run_attribution"] = attribution
        return p_ai_thread(sub, thread["id"]), thread

    return create_unique_json(bucket, make)


def read_ai_thread(bucket, sub, thread_id):
    """Карточка разбора; None — такого нет или он скрыт.

    Разборы до #43 канала не хранят — они считаются разборами с сайта."""
    if not _AI_THREAD_ID_RE.match(str(thread_id)):
        return None
    blob = bucket.blob(p_ai_thread(sub, thread_id))
    if not blob.exists() or bucket.blob(p_ai_archived(sub, thread_id)).exists():
        return None
    data = json.loads(blob.download_as_text())
    data.setdefault("channel", "web")
    return data


def _visible_ai_threads(bucket, sub):
    """[(id разбора, id его сообщений)] — не скрытые разборы с репликами,
    сначала с самой свежей. Всё из имён объектов, одним list_blobs."""
    root = p_ai_root(sub)
    found = {}
    for blob in bucket.list_blobs(prefix=root):
        thread_id, _, rest = blob.name[len(root):].partition("/")
        if not _AI_THREAD_ID_RE.match(thread_id):
            continue
        entry = found.setdefault(thread_id, {"ids": [], "card": False, "archived": False})
        if rest == "thread.json":
            entry["card"] = True
        elif rest == "archived.json":
            entry["archived"] = True
        elif rest.startswith("m/") and _AI_MSG_ID_RE.match(rest[2:-len(".json")]):
            entry["ids"].append(rest[2:-len(".json")])

    visible = [(tid, sorted(e["ids"])) for tid, e in found.items()
               if e["card"] and e["ids"] and not e["archived"]]
    return sorted(visible, key=lambda item: item[1][-1], reverse=True)


def _message_ts(msg_id):
    return datetime.strptime(msg_id[:21], _AI_ID_TIME).isoformat() + "Z"


def list_ai_threads(bucket, sub):
    """Разборы пользователя, сначала с самой свежей репликой.

    Число сообщений и время последнего берутся из имён объектов, одним
    list_blobs; скачиваются только карточки. Разбор без единого сообщения в
    список не попадает: он остаётся, когда первый ход не дошёл до модели.
    """
    visible = _visible_ai_threads(bucket, sub)
    threads = _load_json_objects(bucket, [p_ai_thread(sub, tid) for tid, _ in visible])
    for thread, (_, ids) in zip(threads, visible):
        if thread:
            thread.setdefault("channel", "web")     # разборы до #43 — с сайта
        thread["messages"] = len(ids)
        thread["last_ts"] = _message_ts(ids[-1])
    return threads


def current_telegram_thread(bucket, sub):
    """Текущий разбор Telegram: самый поздний по времени создания нескрытый
    разбор с каналом telegram (#43, решение 10) → его карточка или None.

    Список разборов (_visible_ai_threads) пустые разборы не видит: разбор
    без реплик был бы там мусором. Здесь пустой «Telegram» нужен — его
    заводит /new, и первый вопрос должен попасть именно в него.

    Поиск идёт по каждому вопросу, поэтому карточки читаются по одной, от
    самого нового, до первой с каналом telegram: у активного пользователя
    карточек десятки, а нужна обычно первая или вторая.
    """
    root = p_ai_root(sub)
    cards, archived = set(), set()
    for blob in bucket.list_blobs(prefix=root):
        thread_id, _, rest = blob.name[len(root):].partition("/")
        if not _AI_THREAD_ID_RE.match(thread_id):
            continue
        if rest == "thread.json":
            cards.add(thread_id)
        elif rest == "archived.json":
            archived.add(thread_id)
    # идентификатор разбора начинается с времени создания — порядок имён
    # и есть порядок «самый поздний по created_at»
    for tid in sorted(cards - archived, reverse=True):
        card = _read_json(bucket, p_ai_thread(sub, tid))
        if isinstance(card, dict) and card.get("channel") == "telegram":
            return card
    return None


def past_ai_threads(bucket, sub, exclude_id=None, limit=AI_PAST_THREADS, garmin_ok=True):
    """Последние limit разборов, кроме exclude_id: название, время и краткое
    содержание (#82). Скрытые не берутся. garmin_ok=False (#107, 13.1) —
    краткое содержание из реплики с данными Garmin не отдаётся.

    Содержание лежит в последней реплике тренера: при записи ответа оно
    переносится из прежней, если модель нового не дала. Поэтому на разбор —
    одно чтение карточки и одно реплики, параллельно.
    """
    picked = [(tid, ids) for tid, ids in _visible_ai_threads(bucket, sub)
              if tid != exclude_id][:limit]
    last_ai = [next((i for i in reversed(ids) if "-ai-" in i), None) for _, ids in picked]
    cards = _load_json_objects(bucket, [p_ai_thread(sub, tid) for tid, _ in picked],
                               skip_broken=True)
    answers = _load_json_objects(bucket, [p_ai_msg(sub, tid, mid)
                                          for (tid, _), mid in zip(picked, last_ai) if mid],
                                 skip_broken=True)
    answers = iter(answers)
    result = []
    for (tid, ids), card, mid in zip(picked, cards, last_ai):
        answer = next(answers) if mid else None
        if not garmin_ok and (answer or {}).get("garmin_data"):
            answer = None
        summary = (answer or {}).get("thread_summary") or ""
        result.append({"id": tid, "title": (card or {}).get("title") or "Разбор",
                       "last_ts": _message_ts(ids[-1]), "summary": summary,
                       "garmin": bool(summary and (answer or {}).get("garmin_data"))})
    return result


def archive_ai_thread(bucket, sub, thread_id, archived_by="api"):
    """Скрывает разбор из списка. False — скрывать нечего. Если параллельный
    запрос успел скрыть первым, его событие остаётся как есть."""
    if not read_ai_thread(bucket, sub, thread_id):
        return False
    create_json(bucket, p_ai_archived(sub, thread_id),
                {"archived_at": datetime.utcnow().isoformat() + "Z",
                 "archived_by": archived_by})
    return True


def append_ai_message(bucket, sub, thread_id, role, text, extra=None):
    """Пишет реплику разбора новым объектом и возвращает её."""
    ids = _message_ids(bucket, p_ai_msg_prefix(sub, thread_id), _AI_MSG_ID_RE)

    def make():
        msg_id, now = _next_message_id(ids, role)
        message = {"id": msg_id, "ts": now.isoformat() + "Z", "role": role,
                   "text": text, **(extra or {})}
        return p_ai_msg(sub, thread_id, msg_id), message

    return create_unique_json(bucket, make)


def read_ai_messages(bucket, sub, thread_id):
    ids = _message_ids(bucket, p_ai_msg_prefix(sub, thread_id), _AI_MSG_ID_RE)
    messages = _load_json_objects(bucket, [p_ai_msg(sub, thread_id, i) for i in ids])
    # Реплики до #43 канала не хранят — они считаются пришедшими с сайта.
    for message in messages:
        if message:
            message.setdefault("channel", "web")
    return messages


def ai_history_start(messages, budget=AI_HISTORY_CHARS):
    """Индекс первой реплики, которая уходит модели (#82).

    Берутся самые свежие реплики, пока их текст помещается в budget. Обычный
    разбор уходит целиком, у длинного начало отбрасывается — его заменяет
    краткое содержание. Диалог для провайдера открывает вопрос, поэтому
    ответ в начале окна тоже отбрасывается. Последний вопрос с ответом на
    него уходят всегда, даже если вдвоём они больше budget.
    """
    start, used = len(messages), 0
    while start > 0 and used + len(messages[start - 1].get("text") or "") <= budget:
        used += len(messages[start - 1].get("text") or "")
        start -= 1
    while start < len(messages) and messages[start]["role"] != "athlete":
        start += 1
    if start == len(messages):
        start = next((i for i in range(len(messages) - 1, -1, -1)
                      if messages[i]["role"] == "athlete"), len(messages))
    return start


def clean_thread_summary(value):
    """Краткое содержание разбора от модели: одна строка, не длиннее
    AI_SUMMARY_MAX; не строка или пусто — ""."""
    return " ".join(value.split())[:AI_SUMMARY_MAX] if isinstance(value, str) else ""


def latest_thread_summary(messages):
    """Самое свежее краткое содержание разбора; "" — его ещё нет."""
    return (_summary_message(messages) or {}).get("thread_summary", "")


def _summary_message(messages):
    return next((m for m in reversed(messages)
                 if m.get("role") == "ai" and m.get("thread_summary")), None)


def ai_history(messages, budget=AI_HISTORY_CHARS):
    """Реплики ветки, которые помещаются в budget, в виде для call_llm.

    Ответы ИИ отдаются тем же JSON-конвертом, в каком модель их писала:
    увидев свои прошлые ответы простым текстом, она начинает отвечать так же
    и ломает JSON-режим. Краткое содержание (#82) есть только у последнего
    ответа: у каждого оно повторяло бы почти то же самое.
    """
    recent = messages[ai_history_start(messages, budget):]
    last_ai = next((i for i in range(len(recent) - 1, -1, -1) if recent[i]["role"] == "ai"), None)

    def envelope(message, last):
        data = {"reply": message["text"]}
        if last and message.get("thread_summary"):
            data["summary"] = message["thread_summary"]
        proposal = message.get("proposal")
        if proposal:        # модель должна помнить, что именно она предлагала
            data["proposal"] = {
                "summary": proposal["summary"],
                "changes": [{k: c[k] for k in ("week", "day", "text", "reason")}
                            for c in proposal["changes"]]}
        memory = _memory_envelope(message.get("memory_changes"))
        if memory:          # и что записала в память (#80)
            data["memory"] = memory
        return json.dumps(data, ensure_ascii=False)

    return [{"role": "user", "content": m["text"]} if m["role"] == "athlete" else
            {"role": "assistant", "content": envelope(m, i == last_ai)}
            for i, m in enumerate(recent)]


def parse_coach_reply(text):
    """(ответ, весь конверт) из ответа модели на ход диалога.

    Модель, ответившая вне JSON, не повод терять ход: тогда весь её текст и
    есть ответ. Пустой ответ — ошибка, показывать спортсмену нечего.
    """
    try:
        envelope = parse_llm_json(text)
    except ValueError:
        envelope = None
    if isinstance(envelope, dict):
        reply = envelope.get("reply")
    else:
        envelope, reply = {}, text
    reply = reply.strip() if isinstance(reply, str) else ""
    if not reply:
        raise ValueError("модель вернула пустой ответ")
    return reply, envelope


AI_FOCUS_RUNS_MAX = 3         # подробных блоков по пробежкам на один ход


def ai_focus_run_ids(thread, messages, run_id=None, window=AI_FOCUS_WINDOW):
    """Какие пробежки разбираются на этом ходу, от давно упомянутой к свежей.

    Пробежка разбора, прикреплённые к репликам окна и прикреплённая сейчас.
    Повторное упоминание поднимает пробежку в конец; лишние отбрасываются с
    начала — подробный блок стоит токенов, а разговор уже ушёл дальше.
    """
    mentioned = ([thread.get("run_id")]
                 + [m.get("run_id") for m in messages[-window:]] + [run_id])
    ids = []
    for rid in mentioned:
        if rid is None:
            continue
        if rid in ids:
            ids.remove(rid)
        ids.append(rid)
    return ids[-AI_FOCUS_RUNS_MAX:]


def build_run_focus(bucket, sub, run, ctx, runs_per_day=None):
    """Подробные данные одной пробежки для разбора (форматирует llm_prompt)."""
    focus = {"run": run_for_model(run), "laps": [], "hr_drift_pct": None, "half_paces": None,
             "zones": [], "zones_manual": False,
             "hr_max": None, "hr_max_estimated": False, "planned": None}

    details = None
    if run.get("details_available"):
        try:
            details = read_run_details(bucket, sub, run["id"])
        except Exception:
            details = None          # без деталей разбор идёт по сводке
    if details:
        derived = ctx.get("profile_derived") or {}
        focus["laps"] = details.get("laps") or []
        if steady(details):
            focus["hr_drift_pct"] = compute_hr_drift(details)
            focus["half_paces"] = half_paces(details)
        focus["zones"] = hr_zone_minutes(details, derived.get("hr_zones"))
        focus["zones_manual"] = derived.get("hr_zones_source") == "manual"
        focus["hr_max"] = derived.get("hr_max_effective")
        focus["hr_max_estimated"] = bool(derived.get("hr_max_estimated"))

    # Что стояло в плане на этот день — только по плану самой пробежки.
    # Пробежка без плана (#71) с активным планом не сравнивается: спортсмен
    # сам отметил, что она вне плана, хотя дата могла попасть в его недели.
    # Пробежки до #25 план получили при переносе (migrate_single_plan).
    plan_id = run.get("plan_id")
    focus["unplanned"] = not plan_id
    if plan_id and plan_id == ctx.get("plan_id"):
        weeks, plan_start = ctx.get("plan_weeks") or [], ctx.get("plan_start")
    elif plan_id:
        plan = find_plan(read_plans_index(bucket, sub), plan_id)
        weeks = read_plan_weeks(bucket, sub, plan_id) if plan else []
        plan_start = plan_dating_start(plan, weeks)
    else:
        weeks, plan_start = [], None
    hit = planned_for_date(weeks, run.get("date"), plan_start)
    if hit:
        idx, field, text = hit
        focus["planned"] = {"week": idx + 1, "day": field, "text": text,
                            "phase": weeks[idx].get("type"),
                            "accent": weeks[idx].get("accent", "")}
        day = parse_planned_day(text)
        recent = ctx.get("last_runs") or []
        # На границе последних 14 вторая пробежка дня может остаться за окном.
        count = (runs_per_day[run["date"]] if runs_per_day is not None else
                 sum(r.get("date") == run["date"] for r in recent))
        if (day["exact"] and day["km"] and not run.get("indoor")
                and any(r.get("id") == run.get("id") for r in recent)
                and count == 1):
            focus["planned"]["km"] = day["km"]
    return focus


# ── Разбор «Новый план» (#69) ─────────────────────────────────────────────────
# Бриф и каркас модель возвращает в ответе хода; сервер их проверяет и хранит
# в реплике, как предложение правок. Календарь — функция брифа, его не
# хранят: он пересчитывается из брифа на лету.

USUAL_KM_DAYS = 28
USUAL_KM_MIN_RUNS = 4


def usual_weekly_km(profile, runs, today):
    """Обычный недельный объём: из профиля, иначе средний за 4 недели.

    Пробежек меньше USUAL_KM_MIN_RUNS — сравнивать не с чем, None.
    """
    typical = (profile or {}).get("weekly_km_typical")
    if isinstance(typical, (int, float)) and not isinstance(typical, bool) and typical > 0:
        return float(typical)
    since = today - timedelta(days=USUAL_KM_DAYS)
    recent = []
    for run in runs:
        day = to_date(run.get("date"))
        if day is None or not since < day <= today or run.get("deleted"):
            continue
        try:
            recent.append(float(run.get("dist") or 0))
        except (TypeError, ValueError):
            continue
    if len(recent) < USUAL_KM_MIN_RUNS:
        return None
    return round(sum(recent) / (USUAL_KM_DAYS / 7), 1)


def plan_thread_state(messages):
    """Последний принятый бриф и последний каркас разбора с id их реплик.

    Каркас относится к брифу своей реплики, а без него — к реплике
    outline.brief_message_id.
    """
    def last(field):
        return next((m for m in reversed(messages)
                     if m.get("role") == "ai" and m.get(field)), None)

    brief_msg, outline_msg = last("brief"), last("outline")
    return {"brief": brief_msg and brief_msg["brief"],
            "brief_id": brief_msg and brief_msg["id"],
            "outline": outline_msg and outline_msg["outline"],
            "outline_id": outline_msg and outline_msg["id"]}


def outline_brief_id(message):
    """id реплики, к брифу которой относится каркас этой реплики."""
    if message.get("brief"):
        return message["id"]
    return (message.get("outline") or {}).get("brief_message_id")


def plan_builder_turn(ctx, messages, runs, races, today=None):
    """Бриф, оценка цели и каркас для хода разбора «Новый план».

    Каркас показывается, только если он построен под последний бриф: после
    смены брифа прежний каркас уже о другом плане.
    """
    today = to_date(today) or datetime.utcnow().date()
    state = plan_thread_state(messages)
    brief = state["brief"]
    usual = usual_weekly_km(ctx.get("profile"), runs, today)
    texts = []
    if brief:
        texts.append(format_brief_block(brief, brief_calendar(brief)))
        texts.append(format_goal_assessment(goal_assessment(brief, races, today)))
        outline_msg = next((m for m in messages if m.get("id") == state["outline_id"]), None)
        if outline_msg and outline_brief_id(outline_msg) == state["brief_id"]:
            texts.append(format_outline_block(state["outline"]))
    return {"state": state, "usual_km": usual, "races": races, "today": today,
            "text": plan_builder_data(*texts)}


def clean_plan_reply(envelope, builder):
    """Бриф и каркас из ответа модели → поля ответа разбора «Новый план».

    Принятое ложится полями brief / outline, отклонённое — пометкой
    draft_rejected: ответ тренера сохраняется в любом случае. Каркас
    проверяется по брифу этого же ответа, а без него — по последнему
    принятому брифу разбора.
    """
    state, today = builder["state"], builder["today"]
    extra, rejected = {}, []
    base, base_id = state["brief"], state["brief_id"]
    if envelope.get("brief"):
        brief, reason = clean_brief(envelope["brief"], today)
        if brief:
            extra["brief"] = brief
            base, base_id = brief, None         # бриф этой же реплики
        else:
            rejected.append("brief")
            logging.info("plan builder: бриф отклонён (%s)", reason)
    if envelope.get("outline"):
        calendar = brief_calendar(base) if base else None
        outline, reason = (clean_outline(envelope["outline"], calendar)
                           if base else (None, "no_brief"))
        if outline:
            race = race_day(base)
            outline["warnings"] = outline_warnings(
                outline, builder["usual_km"], goal_assessment(base, builder["races"], today),
                calendar=calendar, race_week=race[0] if race else None)
            if base_id:
                outline["brief_message_id"] = base_id
            extra["outline"] = outline
        else:
            rejected.append("outline")
            logging.info("plan builder: каркас отклонён (%s)", reason)
    if rejected:
        extra["draft_rejected"] = rejected
    return extra


class PlanDraftIncomplete(Exception):
    """Модель не дала всех недель куска и после повтора (llm_bad_draft)."""


def plan_draft_garmin(bucket, sub, thread_id, message):
    """Каркас или бриф черновика получены в ходе с данными Garmin (13.2):
    реплика с черновиком тоже несёт garmin_data."""
    if message.get("garmin_data"):
        return True
    ref = outline_brief_id(message)
    source = read_ai_message(bucket, sub, thread_id, ref) if ref else None
    return bool((source or {}).get("garmin_data"))


def plan_draft_brief(bucket, sub, thread_id, message):
    """Бриф, к которому относится каркас реплики; None — его нет."""
    if message.get("brief"):
        return message["brief"]
    ref = outline_brief_id(message)
    source = read_ai_message(bucket, sub, thread_id, ref) if ref else None
    return (source or {}).get("brief")


def generate_plan_draft(brief, outline, ask, profile_lines=(),
                        chunk_size=AI_PLAN_CHUNK_WEEKS, parallel=AI_PLAN_PARALLEL):
    """Недели плана по каркасу: куски параллельными вызовами модели.

    ask(system, user) → ответ модели {text, input_tokens, output_tokens}; сбой
    модели ask поднимает сам — маршрут переводит его в свой код. Кусок, в
    ответе на который нет каких-то недель, переспрашивается один раз только
    о них; не дали и тогда — PlanDraftIncomplete. Ничего не пишет.
    """
    calendar = brief_calendar(brief)
    brief_text = format_brief_block(brief, calendar)
    outline_text = format_outline_block(outline, "Каркас плана")

    def call(numbers):
        system = PLAN_WEEKS_PROMPT + "\n\n" + plan_weeks_data(
            profile_lines, brief_text, outline_text,
            format_chunk_days(chunk_rows(brief, calendar, outline, numbers)))
        res = ask(system, f"Распиши недели {numbers[0]}–{numbers[-1]} по каркасу."
                  if len(numbers) > 1 else f"Распиши неделю {numbers[0]} по каркасу.")
        try:
            raw = parse_llm_json(res["text"])
        except (ValueError, TypeError):
            raw = None
        return res, raw

    def chunk(numbers):
        cells, tokens = {}, [0, 0, 0]
        wanted = numbers
        for _ in range(2):
            res, raw = call(wanted)
            tokens = [tokens[0] + 1, tokens[1] + res.get("input_tokens", 0),
                      tokens[2] + res.get("output_tokens", 0)]
            got, wanted = clean_chunk(raw, wanted)
            cells.update(got)
            if not wanted:
                return cells, tokens
        raise PlanDraftIncomplete(f"недели {wanted} без ответа")

    parts = chunks(calendar, chunk_size)
    with ThreadPoolExecutor(max_workers=max(1, min(parallel, len(parts)))) as pool:
        results = list(pool.map(chunk, parts))
    cells = {n: days for got, _ in results for n, days in got.items()}
    weeks = assemble_weeks(brief, calendar, outline, cells)
    warnings = draft_warnings(brief, calendar, outline, weeks)
    return {"weeks": weeks, "warnings": warnings,
            "calls": sum(t[0] for _, t in results),
            "input_tokens": sum(t[1] for _, t in results),
            "output_tokens": sum(t[2] for _, t in results)}


# ── План из черновика (#69) ───────────────────────────────────────────────────
# Черновик становится планом только по действию спортсмена. Один черновик —
# не больше одного плана: признак — ai_source в карточке плана, а проверка и
# добавление идут одной условной записью реестра.

AI_PLAN_REASON = "ИИ-тренер: новый план"
AI_PLAN_EDIT_REASON = "Правка черновика ИИ-тренера"


class PlanAlreadyCreated(Exception):
    """Из этого черновика план уже создан (already_created)."""

    def __init__(self, plan_id):
        super().__init__(plan_id)
        self.plan_id = plan_id


class PlanDraftInvalid(ValueError):
    """Правленые недели черновика не прошли проверку (validation_failed)."""

    def __init__(self, errors):
        super().__init__("validation_failed")
        self.errors = errors


def plan_card_from_brief(brief):
    """Карточка плана по брифу: у общего плана нет даты старта и цели."""
    card = {"race_name": brief["title"], "race_date": "", "target_time": "",
            "plan_start": brief["start_date"]}
    if brief.get("type") == "race":
        card.update(race_date=brief["race_date"],
                    target_time=target_label(brief.get("target_time") or ""))
    return card


def _draft_plan(index, thread_id, msg_id):
    return next((p for p in index.get("plans", [])
                 if (p.get("ai_source") or {}).get("message_id") == msg_id
                 and (p.get("ai_source") or {}).get("thread_id") == thread_id), None)


def create_plan_from_draft(bucket, sub, thread_id, msg_id, make_active, weeks=None,
                           created_by="api"):
    """План из черновика реплики: версия 1 — черновик ИИ, версия 2 — правки
    спортсмена, если он прислал недели, отличные от черновика.

    None — реплики нет. AICoachError("no_plan_draft") — в реплике нет
    черновика; PlanDraftInvalid — правленые недели не прошли проверку
    (тогда ничего не создано); PlanAlreadyCreated — план из этого черновика
    уже есть.

    План мог появиться в реестре без недель (сбой между двумя записями):
    тогда повтор не отвечает already_created, а дописывает недели.
    """
    message = read_ai_message(bucket, sub, thread_id, msg_id)
    if not message:
        return None
    draft = message.get("plan_draft")
    if not draft:
        raise AICoachError("no_plan_draft")
    draft_weeks, _ = clean_plan_weeks(draft["weeks"])
    edited = None
    if weeks is not None:
        edited, errors = clean_plan_weeks(weeks)
        if errors:
            raise PlanDraftInvalid(errors)
        if edited == draft_weeks:
            edited = None

    card = plan_card_from_brief(draft["brief"])
    source = {"thread_id": thread_id, "message_id": msg_id}

    def add(index):
        existing = _draft_plan(index, thread_id, msg_id)
        if existing:
            raise PlanAlreadyCreated(existing["id"])
        plan = {**_new_plan_card(card, plan_author("ai", sub)), "ai_source": source}
        index["plans"].append(plan)
        if make_active or not index.get("active_plan_id"):
            index["active_plan_id"] = plan["id"]
        return plan

    try:
        plan = _update_plans_index(bucket, sub, add)
    except PlanAlreadyCreated as e:
        if read_plan_manifest(bucket, sub, e.plan_id):
            raise
        plan = find_plan(read_plans_index(bucket, sub), e.plan_id)
    try:
        saved = save_plan_weeks(bucket, sub, plan["id"], draft_weeks, AI_PLAN_REASON,
                                created_by, base_version=0, author=plan_author("ai", sub))
        if edited:
            saved = save_plan_weeks(bucket, sub, plan["id"], edited, AI_PLAN_EDIT_REASON,
                                    created_by, base_version=saved["version"],
                                    author=plan_author("athlete", sub))
    except PlanStale:
        # Недели успел дописать параллельный запрос того же черновика.
        raise PlanAlreadyCreated(plan["id"])
    return {"plan": plan, "version": saved["version"],
            "active_plan_id": read_plans_index(bucket, sub).get("active_plan_id")}


def mark_draft_states(bucket, sub, thread_id, messages):
    """Проставляет репликам с черновиком plan_draft_state: created (с plan_id)
    или open. Состояние — свойство реестра планов, в реплике не хранится."""
    drafts = [m for m in messages if m.get("plan_draft")]
    if not drafts:
        return messages
    index = read_plans_index(bucket, sub)
    for message in drafts:
        plan = _draft_plan(index, thread_id, message["id"])
        message["plan_draft_state"] = "created" if plan else "open"
        if plan:
            message["plan_id"] = plan["id"]
    return messages


def without_garmin_replies(messages):
    """Переписка без реплик модели с данными Garmin (#107, 13.1) и без
    вопросов, на которые они отвечали: вопрос без ответа модели не нужен, а
    реплики должны чередоваться. Краткое содержание из таких реплик тоже
    выпадает — его ищут в оставшихся."""
    kept = []
    for message in messages:
        if message.get("role") == "ai" and message.get("garmin_data"):
            if kept and kept[-1].get("role") == "athlete":
                kept.pop()
            continue
        kept.append(message)
    return kept


GARMIN_MEMORY_NOTE = (
    "\n\nВ данных этого хода есть тренировки из Garmin. В память (memory) записывай "
    "только то, что спортсмен сказал сам: здоровье, обстоятельства, предпочтения, "
    "договорённости. Цифры и выводы из тренировочных данных в память не пиши.")


def build_ai_turn(bucket, sub, thread, messages, run=None, garmin_ok=True):
    """Всё, что уходит модели на очередной ход, кроме самого вопроса.

    Контекст пересобирается на каждый ход: между репликами спортсмен мог
    добавить пробежку или поправить план. run — пробежка, прикреплённая к
    новому вопросу. Память (#80) общая для всех разборов и тоже читается
    заново: её могли поправить в другом разборе или руками.

    Память диалогов (#82): переписка разбора уходит целиком, пока помещается
    в AI_HISTORY_CHARS; отброшенное начало заменяет краткое содержание
    разбора. Прошлые разборы модель видит по их кратким содержаниям.

    garmin_ok=False (#107) — пробежки из Garmin не уходят модели ни в
    контексте, ни в фокусе, ни в построении плана. garmin_data в ответе —
    данные Garmin в этом ходе есть: такую реплику стирает удаление данных из
    Garmin, а память в таком ходе пополняется только сказанным спортсменом.
    """
    ctx = build_llm_context(bucket, sub, garmin_ok=garmin_ok)
    if not garmin_ok:
        messages = without_garmin_replies(messages)
    active = [r for r in read_runs(bucket, sub) if not r.get("deleted")]
    # Скрытая пробежка исключает сравнение с объёмом дня. Сам счётчик
    # остаётся на сервере, в контекст и фокус попадают только разрешённые данные.
    runs_per_day = Counter(r.get("date") for r in active)
    visible, _ = garmin_filtered_runs(active, garmin_ok)
    own = {r.get("id"): r for r in visible}
    focus_ids = [rid for rid in ai_focus_run_ids(thread, messages, run and run["id"])
                 if rid in own]       # скрытая после разбора пробежка выпадает молча
    blocks = [format_run_focus(build_run_focus(bucket, sub, own[rid], ctx, runs_per_day))
              for rid in focus_ids]
    memory, memory_version = read_ai_memory(bucket, sub)
    summary = latest_thread_summary(messages)
    cut = ai_history_start(messages, AI_HISTORY_CHARS) > 0
    builder = None
    if thread.get("kind") == "plan":
        # Разбор нового плана (#69): окна правок текущего плана нет — предмет
        # разговора черновик нового. Вместо окна — бриф, оценка цели и каркас.
        window = []
        builder = plan_builder_turn(ctx, messages, list(own.values()),
                                    [r for r in read_races(bucket, sub) if not r.get("deleted")],
                                    today=ctx["today"])
        instructions = plan_builder_instructions()
        side_text = builder["text"]
    else:
        window = ai_plan_window(ctx["plan_weeks"], ctx["plan_start"], ctx["week_idx"], today=ctx["today"])
        instructions = coach_chat_instructions(with_proposals=bool(window))
        side_text = format_plan_window(window) if window else ""
    past = past_ai_threads(bucket, sub, thread.get("id"), garmin_ok=garmin_ok)
    # В ход ушло полученное из Garmin (решение 14.2): прошлые реплики с
    # признаком в окне истории, краткое содержание из такой реплики, краткие
    # содержания прошлых разборов из таких реплик. У разбора нового плана
    # бриф и каркас собираются из всей переписки — смотрим всю. Факты памяти
    # признак не передают: в них только сказанное спортсменом.
    sent = messages if thread.get("kind") == "plan" else \
        messages[ai_history_start(messages, AI_HISTORY_CHARS):]
    derived = (any(m.get("role") == "ai" and m.get("garmin_data") for m in sent)
               or (cut and bool((_summary_message(messages) or {}).get("garmin_data")))
               or any(t.get("garmin") for t in past))
    garmin_data = bool(ctx["garmin_included"] or derived)
    if garmin_data:
        instructions += GARMIN_MEMORY_NOTE
    data = coach_chat_data(format_context_for_llm(ctx), blocks, side_text,
                           format_memory_block([f for f in memory_facts(memory)
                                                if garmin_ok or not f.get("garmin")]),
                           format_past_threads(past),
                           format_thread_start(summary) if cut else "")
    return {
        "ctx": ctx,
        "plan_builder": builder,
        "memory": memory,
        "memory_version": memory_version,
        "thread_summary": summary,
        # Краткое содержание из реплики с данными Garmin: перенесённое в новую
        # реплику, оно переносит и признак (13.2)
        "thread_summary_garmin": bool((_summary_message(messages) or {}).get("garmin_data")),
        "focus_run_ids": focus_ids,
        "plan_window": window,
        "instructions": instructions,
        "data": data,
        "system": instructions + "\n\n" + data,
        "history": ai_history(messages, AI_HISTORY_CHARS),
        "garmin_data": garmin_data,
        "garmin_excluded": bool(ctx["garmin_runs"] and not garmin_ok),
    }


# ── Правки плана от ИИ-тренера (#46) ──────────────────────────────────────────
# Модель план не меняет: она возвращает предложение, сервер сверяет его с
# планом и хранит в реплике, а применяет спортсмен — отдельным запросом,
# который пишет обычную новую версию плана.

AI_PLAN_WINDOW_WEEKS = 4      # текущая неделя и три следующие открыты для правок
AI_PROPOSAL_MAX_CHANGES = 14
AI_PROPOSAL_TEXT_MAX = 200


def ai_plan_window(weeks, plan_start, week_idx, today=None, count=AI_PLAN_WINDOW_WEEKS):
    """Недели плана, которые ИИ может править, с датой и текстом каждого дня.

    [] — плана нет или он ничем не датирован: править ячейку, не зная её
    даты, значит гадать. Недели, закончившиеся до сегодня, в окно не входят,
    прошедшие дни текущей помечены и правке не подлежат.
    """
    today = to_date(today) or datetime.utcnow().date()
    if not weeks or anchor_source(plan_start, weeks) == UNDATED:
        return []
    window = []
    for idx in range(max(week_idx, 0), min(len(weeks), week_idx + count)):
        start, end = week_window(weeks, idx, plan_start)
        if end < today:
            continue
        days = week_days(start, end)
        window.append({
            "week": idx + 1,
            "current": start <= today <= end,
            "start": start.isoformat(), "end": end.isoformat(),
            "phase": weeks[idx].get("type"),
            "days": [{"field": field, "date": day.isoformat(),
                      "text": str(weeks[idx].get(field) or "").strip(),
                      "past": day < today}
                     for day, field in days],
        })
    return window


def _one_line(value, limit=AI_PROPOSAL_TEXT_MAX):
    return " ".join(value.split())[:limit] if isinstance(value, str) else ""


def clean_proposal(raw, window):
    """Предложение модели, сверенное с окном плана; None — применять нечего.

    Модель может ошибиться номером недели, выдумать день, тронуть прошедший
    или вернуть то, что и так стоит в плане. Такая правка отбрасывается
    молча — текстовый ответ тренера от этого не страдает. У каждой принятой
    правки сохраняется, что было в ячейке: карточку «было → стало» можно
    показать и после того, как план ушёл вперёд.
    """
    if not isinstance(raw, dict) or not isinstance(raw.get("changes"), list):
        return None
    cells = {(week["week"], day["field"]): day for week in window for day in week["days"]}
    changes = {}
    for item in raw["changes"]:
        if not isinstance(item, dict):
            continue
        week, field, text = item.get("week"), item.get("day"), item.get("text")
        if isinstance(week, bool) or not isinstance(week, int) \
                or not isinstance(field, str) or not isinstance(text, str):
            continue
        cell = cells.get((week, field))
        text = _one_line(text)
        if cell is None or cell["past"] or text == cell["text"]:
            continue
        changes.pop((week, field), None)        # ячейка повторилась — в силе последняя правка
        changes[(week, field)] = {"week": week, "day": field, "date": cell["date"],
                                  "old": cell["text"], "text": text,
                                  "reason": _one_line(item.get("reason"))}
    if not changes:
        return None
    ordered = sorted(changes.values(), key=lambda change: change["date"])
    return {"summary": _one_line(raw.get("summary")) or "Корректировка плана",
            "changes": ordered[:AI_PROPOSAL_MAX_CHANGES]}


def read_ai_message(bucket, sub, thread_id, msg_id):
    if not _AI_MSG_ID_RE.match(str(msg_id)):
        return None
    blob = bucket.blob(p_ai_msg(sub, thread_id, msg_id))
    return json.loads(blob.download_as_text()) if blob.exists() else None


def _active_plan_version(bucket, sub):
    """(id активного плана, номер его текущей версии, манифест) или тройка None."""
    active = get_active_plan(bucket, sub)
    manifest = read_plan_manifest(bucket, sub, active["id"]) if active else None
    if not manifest:
        return None, None, None
    return active["id"], manifest["current_version"], manifest


def _proposal_is_current(proposal, plan_id, version, today):
    """Предложение ещё применимо: план тот же, той же версии, и ни один из
    затронутых дней не успел пройти."""
    return (plan_id is not None
            and proposal.get("plan_id") == plan_id
            and proposal.get("plan_version") == version
            and all((to_date(c.get("date")) or today) >= today
                    for c in proposal.get("changes", [])))


def mark_proposal_states(bucket, sub, thread_id, messages, today=None):
    """Проставляет репликам с предложением proposal_state: applied / stale / open.

    Состояние считается на чтении и нигде не хранится: «устарело» — это
    свойство текущего плана, а не реплики.
    """
    proposed = [m for m in messages if m.get("proposal")]
    if not proposed:
        return messages
    today = to_date(today) or datetime.utcnow().date()
    prefix = p_ai_applied_prefix(sub, thread_id)
    applied = {blob.name[len(prefix):-len(".json")]
               for blob in bucket.list_blobs(prefix=prefix)}
    plan_id, version, _ = _active_plan_version(bucket, sub)
    for message in proposed:
        if message["id"] in applied:
            message["proposal_state"] = "applied"
        elif _proposal_is_current(message["proposal"], plan_id, version, today):
            message["proposal_state"] = "open"
        else:
            message["proposal_state"] = "stale"
    return messages


def apply_ai_proposal(bucket, sub, thread_id, msg_id, applied_by="api", today=None):
    """Применяет предложение из реплики: новая версия плана и событие применения.

    None — реплики нет. AICoachError: no_proposal, already_applied,
    proposal_stale. Прежняя версия плана остаётся в хранилище, вернуться к
    ней можно обычной правкой.

    Версия плана пишется поверх той, на которую смотрело предложение
    (base_version), поэтому из двух одновременных запросов план меняет один;
    второй получает proposal_stale, а фронтенд, перечитав разбор, видит
    «применено» (#35).
    """
    message = read_ai_message(bucket, sub, thread_id, msg_id)
    if not message:
        return None
    proposal = message.get("proposal")
    if not proposal:
        raise AICoachError("no_proposal")
    marker_blob = bucket.blob(p_ai_applied(sub, thread_id, msg_id))
    if marker_blob.exists():
        raise AICoachError("already_applied")

    today = to_date(today) or datetime.utcnow().date()
    plan_id, version, manifest = _active_plan_version(bucket, sub)
    if not _proposal_is_current(proposal, plan_id, version, today):
        raise AICoachError("proposal_stale")
    current = read_plan_version(bucket, manifest["gcs_object_path"]) or {}
    weeks = [dict(week) for week in current.get("weeks", [])]
    if any(not 1 <= change["week"] <= len(weeks) for change in proposal["changes"]):
        raise AICoachError("proposal_stale")
    for change in proposal["changes"]:
        weeks[change["week"] - 1][change["day"]] = change["text"]

    try:
        saved = save_plan_weeks(bucket, sub, plan_id, weeks,
                                f"ИИ-тренер: {proposal['summary']}", applied_by,
                                base_version=version, author=plan_author("ai", sub))
    except PlanStale:
        # План переписали между сверкой выше и записью.
        raise AICoachError("proposal_stale")
    marker = {
        "thread_id": thread_id, "message_id": msg_id,
        "applied_at": datetime.utcnow().isoformat() + "Z", "applied_by": applied_by,
        "plan_id": plan_id, "from_version": version, "to_version": saved["version"],
    }
    create_json(bucket, p_ai_applied(sub, thread_id, msg_id), marker)
    return marker


# ── Память ИИ-тренера (#80) ───────────────────────────────────────────────────
# Факты, которые тренер выносит из разборов: что спортсмен рассказал сам и о
# чём договорились. Документ один на спортсмена и общий для всех разборов.
# Хранится версиями, как профиль: любое изменение — новый объект версии,
# прошлые не трогаются. Скрытый факт остаётся в документе со status hidden;
# в текущей версии держим последние AI_MEMORY_HIDDEN_KEEP скрытых, более
# старые остаются в прошлых версиях.

AI_MEMORY_HIDDEN_KEEP = 50
AI_MEMORY_HISTORY_LIMIT = 50
MEMORY_EDIT_OPS = ("add", "edit", "hide", "restore")
_MEMORY_FACT_ID_RE = re.compile(r"^m[1-9][0-9]{0,5}$")
_MEMORY_OP_WORDS = {"add": "добавлено", "edit": "изменено", "hide": "скрыто",
                    "restore": "возвращено"}


class MemoryStale(VersionStale):
    """Правка памяти сделана поверх версии, которая уже не текущая."""


def _memory_doc(payload):
    """Документ памяти {next_id, facts} из payload версии; нет или битый — пустой."""
    payload = payload if isinstance(payload, dict) else {}
    facts = [dict(f) for f in payload.get("facts") or []
             if isinstance(f, dict) and _MEMORY_FACT_ID_RE.match(str(f.get("id")))
             and isinstance(f.get("text"), str) and _memory_kind(f.get("kind"))]
    taken = max((int(f["id"][1:]) for f in facts), default=0)
    next_id = payload.get("next_id")
    if type(next_id) is not int or next_id <= taken:
        next_id = taken + 1
    return {"next_id": next_id, "facts": facts}


def memory_facts(doc, status="active"):
    return [f for f in doc["facts"] if f.get("status") == status]


def read_ai_memory(bucket, sub):
    """(документ памяти, номер текущей версии). Памяти ещё нет — пустая и 0."""
    manifest = _read_json(bucket, p_ai_memory_manifest(sub))
    if not manifest:
        return _memory_doc(None), 0
    return (_memory_doc(_read_json(bucket, manifest["gcs_object_path"])),
            manifest["current_version"])


def _memory_kind(value):
    return value if isinstance(value, str) and value in MEMORY_KIND_LABELS else None


def _memory_items(value):
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _memory_ref(value):
    """id факта, как его вернула модель: «m3» или «[m3]»."""
    return value.strip().strip("[]").strip() if isinstance(value, str) else None


def clean_memory_ops(raw, facts):
    """Изменения памяти из ответа модели, сверенные с фактами; [] — менять нечего.

    raw — {"add": [{kind, text}], "edit": [{id, text}], "forget": [{id}]},
    facts — активные факты. Модель может сослаться на факт, которого нет,
    вернуть пустой текст, чужой вид или то, что уже записано. Такое
    отбрасывается молча: ответ тренера от этого не страдает. Факт меняется
    одной операцией за ход, всего их не больше MEMORY_OPS_MAX. Забытое идёт
    первым: оно освобождает место под новое.
    """
    if not isinstance(raw, dict):
        return []
    active = {f["id"]: f for f in facts}
    known = {f["text"].casefold() for f in facts}
    ops, touched = [], set()
    for item in _memory_items(raw.get("forget")):
        fact_id = _memory_ref(item.get("id"))
        if fact_id in active and fact_id not in touched:
            touched.add(fact_id)
            ops.append({"op": "hide", "id": fact_id})
    for item in _memory_items(raw.get("edit")):
        fact_id, text = _memory_ref(item.get("id")), _one_line(item.get("text"), MEMORY_TEXT_MAX)
        fact = active.get(fact_id)
        if not fact or fact_id in touched or not text:
            continue
        kind = _memory_kind(item.get("kind")) or fact["kind"]
        if (text, kind) == (fact["text"], fact["kind"]):
            continue
        touched.add(fact_id)
        ops.append({"op": "edit", "id": fact_id, "kind": kind, "text": text})
    for item in _memory_items(raw.get("add")):
        text, kind = _one_line(item.get("text"), MEMORY_TEXT_MAX), _memory_kind(item.get("kind"))
        if not text or not kind or text.casefold() in known:
            continue
        known.add(text.casefold())
        ops.append({"op": "add", "kind": kind, "text": text})
    return ops[:MEMORY_OPS_MAX]


def clean_memory_edit(body, doc):
    """Правка памяти спортсменом → операция для apply_memory_ops.

    AICoachError: invalid_fact — нет такой операции, пустой или длинный
    текст, чужой вид; fact_not_found — факта нет или он не в том состоянии;
    memory_full — места под ещё один активный факт нет.
    """
    op, kind = body.get("op"), body.get("kind")
    if op not in MEMORY_EDIT_OPS or (kind is not None and not _memory_kind(kind)):
        raise AICoachError("invalid_fact")
    full = len(memory_facts(doc)) >= MEMORY_FACTS_MAX
    if op in ("add", "edit"):
        text = body.get("text")
        text = " ".join(text.split()) if isinstance(text, str) else ""
        if not text or len(text) > MEMORY_TEXT_MAX:
            raise AICoachError("invalid_fact")
    if op == "add":
        if kind is None:
            raise AICoachError("invalid_fact")
        if full:
            raise AICoachError("memory_full")
        return {"op": "add", "kind": kind, "text": text}

    fact = next((f for f in doc["facts"] if f["id"] == body.get("id")), None)
    if not fact or fact.get("status") != ("hidden" if op == "restore" else "active"):
        raise AICoachError("fact_not_found")
    if op == "edit":
        return {"op": "edit", "id": fact["id"], "kind": kind or fact["kind"], "text": text}
    if op == "restore" and full:
        raise AICoachError("memory_full")
    return {"op": op, "id": fact["id"]}


def apply_memory_ops(doc, ops, role, now, thread_id=None, garmin=False):
    """(новый документ, изменения) — чистая функция; изменений нет — [].

    Изменения считаются по тому документу, поверх которого пишем: пока
    модель думала, факт могли скрыть, а память — заполнить. Операция,
    которая к документу уже не подходит, пропускается. garmin=True — ход с
    данными Garmin (#107): добавленные и изменённые факты получают пометку
    garmin, по ней их находит удаление данных из Garmin.
    """
    facts = [dict(f) for f in doc["facts"]]
    by_id = {f["id"]: f for f in facts}
    next_id = doc["next_id"]
    changes = []

    def has_room():
        return sum(1 for f in facts if f.get("status") == "active") < MEMORY_FACTS_MAX

    def note(op, fact, **extra):
        changes.append({"op": op, "id": fact["id"], "kind": fact["kind"],
                        "text": fact["text"], **extra})

    for op in ops:
        fact = by_id.get(op.get("id"))
        status = fact.get("status") if fact else None
        if op["op"] == "add" and has_room():
            fact = {"id": f"m{next_id}", "kind": op["kind"], "text": op["text"],
                    "status": "active", "source": role, "source_thread_id": thread_id,
                    "created_at": now, "updated_at": now}
            if garmin:
                fact["garmin"] = True
            next_id += 1
            facts.append(fact)
            by_id[fact["id"]] = fact
            note("add", fact)
        elif op["op"] == "edit" and status == "active" \
                and (op["text"], op["kind"]) != (fact["text"], fact["kind"]):
            old = fact["text"]
            fact.update(kind=op["kind"], text=op["text"], updated_at=now, updated_by=role)
            if garmin:
                fact["garmin"] = True
            note("edit", fact, old=old)
        elif op["op"] == "hide" and status == "active":
            fact.update(status="hidden", hidden_at=now, hidden_by=role)
            note("hide", fact)
        elif op["op"] == "restore" and status == "hidden" and has_room():
            fact.update(status="active", restored_at=now)
            fact.pop("hidden_at", None)
            fact.pop("hidden_by", None)
            note("restore", fact)

    hidden = sorted((f for f in facts if f.get("status") == "hidden"),
                    key=lambda f: f.get("hidden_at") or "")
    dropped = {f["id"] for f in hidden[:-AI_MEMORY_HIDDEN_KEEP]}
    return {"next_id": next_id, "facts": [f for f in facts if f["id"] not in dropped]}, changes


def _memory_reason(role, changes):
    """«ИИ-тренер: добавлено 2, скрыто 1» — change_reason версии памяти."""
    counts = [f"{word} {n}" for op, word in _MEMORY_OP_WORDS.items()
              if (n := sum(1 for c in changes if c["op"] == op))]
    return ("ИИ-тренер" if role == "ai" else "Спортсмен") + ": " + ", ".join(counts)


def write_ai_memory(bucket, sub, ops, role, created_by="api", base_version=None,
                    thread_id=None, garmin=False):
    """Новая версия памяти с изменениями ops → её payload; None — писать нечего.

    Без base_version изменения ложатся на версию, текущую в момент записи:
    claim перечитывает её сам, поэтому повтор commit_version после чужой
    записи не теряет ни её, ни наших изменений. Так пишет модель. Правка
    спортсмена идёт с base_version, и поверх устаревшей версии это
    MemoryStale. В payload лежат и сами изменения — по ним история
    показывает, что именно поменялось.
    """
    now = datetime.utcnow().isoformat() + "Z"

    def claim(version, current):
        prev = _read_json(bucket, p_ai_memory_ver(sub, current)) if current else None
        doc, changes = apply_memory_ops(_memory_doc(prev), ops, role, now, thread_id, garmin)
        if not changes:
            raise _Unchanged(prev)
        path = p_ai_memory_ver(sub, version)
        payload = {"version": version, "is_current": True, "created_at": now,
                   "created_by": created_by, "author": role,
                   "change_reason": _memory_reason(role, changes),
                   "supersedes_version": current or None,
                   "source_thread_id": thread_id, "changes": changes, **doc}
        if not create_json(bucket, path, payload):
            return None
        manifest = {"current_version": version, "gcs_object_path": path,
                    "updated_at": now, "created_by": created_by, "author": role,
                    "checksum": hashlib.sha256(_dumps(payload).encode()).hexdigest()}
        return manifest, payload

    try:
        return commit_version(bucket, p_ai_memory_manifest(sub), claim,
                              base_version=base_version, stale=MemoryStale)
    except _Unchanged:
        return None


def memory_view(doc, version):
    """Память для спортсмена: активные и скрытые факты, виды и пределы."""
    hidden = sorted(memory_facts(doc, "hidden"), key=lambda f: f.get("hidden_at") or "",
                    reverse=True)
    return {"version": version, "facts": memory_facts(doc), "hidden": hidden,
            "kinds": [{"id": kind, "label": label} for kind, label in MEMORY_KIND_LABELS.items()],
            "limits": {"facts": MEMORY_FACTS_MAX, "text": MEMORY_TEXT_MAX}}


def read_ai_memory_history(bucket, sub, limit=AI_MEMORY_HISTORY_LIMIT):
    """Версии памяти от новых к старым: кто, когда и что поменял.

    Как у профиля, читается окно последних версий; версии, не попавшие в
    манифест (#35), в историю не входят.
    """
    manifest = _read_json(bucket, p_ai_memory_manifest(sub))
    if not manifest:
        return []
    current = manifest["current_version"]
    numbers = list(range(max(1, current - limit + 1), current + 1))
    payloads = dict(zip(numbers, _load_json_objects(
        bucket, [p_ai_memory_ver(sub, v) for v in numbers], skip_broken=True)))
    history = []
    for version in version_chain(payloads, current):
        data = payloads[version]
        if not isinstance(data, dict):
            continue
        history.append({
            "version": data.get("version", version),
            "created_at": data.get("created_at"),
            "author": data.get("author"),
            "change_reason": data.get("change_reason", ""),
            "source_thread_id": data.get("source_thread_id"),
            "changes": data.get("changes") or [],
            "facts": len(memory_facts(_memory_doc(data))),
        })
    return history


def _memory_envelope(changes):
    """Изменения памяти в том виде, в каком их пишет модель (для ai_history)."""
    memory = {}
    for change in changes or []:
        if change.get("op") == "add":
            memory.setdefault("add", []).append({"kind": change["kind"], "text": change["text"]})
        elif change.get("op") == "edit":
            memory.setdefault("edit", []).append({"id": change["id"], "text": change["text"]})
        elif change.get("op") == "hide":
            memory.setdefault("forget", []).append({"id": change["id"]})
    return memory


# ── Удаление данных из Garmin (#107) ──────────────────────────────────────────
# Реплики ИИ-тренера, в контекст которых входили данные Garmin (garmin_data),
# и факты памяти с пометкой garmin удаляются физически — исключение из
# append-only (CLAUDE.md, спека versioned-storage). Удаляет garmin_store.

GARMIN_ERASE_AUTHOR = "garmin-erase"


def _garmin_reply_paths(bucket, sub):
    """Пути реплик модели с garmin_data во всех разборах (и скрытых)."""
    root = p_ai_root(sub)
    candidates = []
    for blob in bucket.list_blobs(prefix=root):
        thread_id, _, rest = blob.name[len(root):].partition("/")
        if _AI_THREAD_ID_RE.match(thread_id) and rest.startswith("m/") \
                and "-ai-" in rest:
            candidates.append(blob.name)
    loaded = _load_json_objects(bucket, candidates, skip_broken=True)
    return [path for path, msg in zip(candidates, loaded)
            if isinstance(msg, dict) and msg.get("garmin_data")]


def _neutralize_garmin_threads(bucket, sub, run_ids):
    """Карточки разборов у пробежек из Garmin → «Разбор» без run_id, вид
    general (13.2). Заголовок и привязка взяты из пробежки Garmin; перезапись
    на месте — часть стирания по исключению versioned-storage, прежний вид
    не хранится. Реплики спортсмена остаются. → сколько карточек
    перезаписано."""
    if not run_ids:
        return 0
    root = p_ai_root(sub)
    paths = [b.name for b in bucket.list_blobs(prefix=root)
             if b.name.endswith("/thread.json")
             and _AI_THREAD_ID_RE.match(b.name[len(root):].partition("/")[0])]
    done = 0
    for path in paths:
        blob = bucket.get_blob(path)
        card = json.loads(blob.download_as_text()) if blob else None
        if isinstance(card, dict) and card.get("run_id") in run_ids:
            card.update(title="Разбор", run_id=None, kind="general")
            card.pop("run_attribution", None)   # модель устройства — данные Garmin
            # Карточка после создания не меняется; предусловие — на случай
            # параллельного удаления того же пользователя (повтор безопасен)
            blob.upload_from_string(_dumps(card), content_type="application/json",
                                    if_generation_match=blob.generation)
            done += 1
    return done


def _unlink_garmin_run_questions(bucket, sub, run_ids):
    """Вопросы спортсмена с прикреплённой стираемой пробежкой → без run_id и
    run_title (решение 14.1): подпись — снимок пробежки Garmin, текст — слова
    спортсмена и остаётся. Перезапись — часть стирания по исключению
    versioned-storage. → сколько вопросов перезаписано."""
    if not run_ids:
        return 0
    root = p_ai_root(sub)
    paths = [b.name for b in bucket.list_blobs(prefix=root)
             if "/m/" in b.name and "-athlete-" in b.name
             and _AI_THREAD_ID_RE.match(b.name[len(root):].partition("/")[0])]
    done = 0
    for path in paths:
        blob = bucket.get_blob(path)
        message = json.loads(blob.download_as_text()) if blob else None
        if isinstance(message, dict) and message.get("run_id") in run_ids:
            message.pop("run_title", None)
            message.pop("run_attribution", None)  # модель устройства — данные Garmin
            message["run_id"] = None
            blob.upload_from_string(_dumps(message), content_type="application/json",
                                    if_generation_match=blob.generation)
            done += 1
    return done


def _has_garmin_fact(payload):
    return isinstance(payload, dict) and any(
        isinstance(f, dict) and f.get("garmin") for f in payload.get("facts") or [])


def erase_garmin_ai(bucket, sub, delete, run_ids=()):
    """Стирает данные Garmin из ИИ-тренера → {"ai_replies": n,
    "ai_threads": k, "ai_questions": q, "memory_versions": m}.

    delete(bucket, path) — физическое удаление (garmin_store._garmin_delete).
    run_ids — стираемые пробежки из Garmin: карточки разборов, открытых у
    них, перезаписываются как обычный «Разбор» (решение 13.2).
    Память: новая версия с текущими фактами без пометки garmin (автор
    garmin-erase), затем удаляются все версии, где такие факты есть. История
    памяти дальше читается без удалённых версий (version_chain их пропускает).
    Повторный запуск безопасен."""
    replies = sum(bool(delete(bucket, path)) for path in _garmin_reply_paths(bucket, sub))
    threads = _neutralize_garmin_threads(bucket, sub, set(run_ids))
    questions = _unlink_garmin_run_questions(bucket, sub, set(run_ids))
    erased = set()
    # Параллельный ход может выпустить новую версию памяти с фактами Garmin,
    # пока идёт удаление (решение 13.6б). Поэтому удаляются только версии
    # СТАРШЕ чистой текущей: более новая может оказаться в манифесте в любой
    # момент, и её удаление оставило бы манифест без объекта. Если за это
    # время появилась новая версия — шаг повторяется поверх неё.
    for _ in range(GARMIN_ERASE_MEMORY_ATTEMPTS):
        manifest = _read_json(bucket, p_ai_memory_manifest(sub))
        if not manifest:
            return {"ai_replies": replies, "ai_threads": threads, "ai_questions": questions, "memory_versions": len(erased)}
        if _has_garmin_fact(_read_json(bucket, manifest["gcs_object_path"])):
            manifest = _commit_memory_without_garmin(bucket, sub)
        clean = manifest["current_version"]
        # Версии, не попавшие в манифест, тоже: их объекты содержат те же факты.
        prefix = p_ai_memory_ver(sub, 0).rsplit("/v0/", 1)[0] + "/v"
        for blob in bucket.list_blobs(prefix=prefix):
            number = _memory_version_number(blob.name, prefix)
            if number is None or number == clean or blob.name in erased:
                continue
            if number < clean:
                if _has_garmin_fact(_read_json(bucket, blob.name)) \
                        and delete(bucket, blob.name):
                    erased.add(blob.name)
            elif _strip_garmin_facts(bucket, blob.name):
                # Выше текущей — не удаляем, а чистим (решение 14.4): такую
                # версию в любой момент может зафиксировать параллельная запись
                erased.add(blob.name)
        latest = _read_json(bucket, p_ai_memory_manifest(sub)) or {}
        if latest.get("current_version") == clean:
            return {"ai_replies": replies, "ai_threads": threads, "ai_questions": questions, "memory_versions": len(erased)}
    raise AICoachError("memory_busy")


def _strip_garmin_facts(bucket, path):
    """Версия памяти без фактов с пометкой Garmin — на том же месте, с
    предусловием поколения. → True, если что-то убрано."""
    blob = bucket.get_blob(path)
    payload = json.loads(blob.download_as_text()) if blob else None
    if not _has_garmin_fact(payload):
        return False
    payload["facts"] = [f for f in payload["facts"]
                        if not (isinstance(f, dict) and f.get("garmin"))]
    blob.upload_from_string(_dumps(payload), content_type="application/json",
                            if_generation_match=blob.generation)
    return True


def _memory_version_number(name, prefix):
    """…/memory/v{n}/memory.json → n; чужой объект → None."""
    head = name[len(prefix):].split("/", 1)[0]
    return int(head) if head.isdigit() else None


GARMIN_ERASE_MEMORY_ATTEMPTS = 3


def _commit_memory_without_garmin(bucket, sub):
    """Новая версия памяти с текущими фактами без пометки garmin (автор
    garmin-erase) → манифест."""
    now = datetime.utcnow().isoformat() + "Z"

    def claim(version, base):
        prev = _memory_doc(_read_json(bucket, p_ai_memory_ver(sub, base)) if base else None)
        facts = [f for f in prev["facts"] if not f.get("garmin")]
        path = p_ai_memory_ver(sub, version)
        payload = {"version": version, "is_current": True, "created_at": now,
                   "created_by": GARMIN_ERASE_AUTHOR, "author": GARMIN_ERASE_AUTHOR,
                   "change_reason": "удаление данных из Garmin",
                   "supersedes_version": base or None, "source_thread_id": None,
                   "changes": [], "next_id": prev["next_id"], "facts": facts}
        if not create_json(bucket, path, payload):
            return None
        manifest = {"current_version": version, "gcs_object_path": path, "updated_at": now,
                    "created_by": GARMIN_ERASE_AUTHOR, "author": GARMIN_ERASE_AUTHOR,
                    "checksum": hashlib.sha256(_dumps(payload).encode()).hexdigest()}
        return manifest, manifest

    return commit_version(bucket, p_ai_memory_manifest(sub), claim)
