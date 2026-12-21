"""Ход диалога с ИИ-тренером — общий для сайта и бота в Telegram (#43).

Вынесен из HTTP-хендлера POST /ai-coach/threads/{id}/messages (design,
решение 8): правила суточного лимита, данных Garmin, памяти и записи реплик
одни на оба канала. HTTP-слой сайта переводит ошибку хода в jresp с прежними
телами, бот — в фразу для пользователя.

Сайт подменяет вызов модели своим ask (api._ask_llm): тесты продолжают
перехватывать его на уровне api.call_llm.
"""
import logging

import httpx

import garmin
from ai_coach_store import (AICoachError, append_ai_message, build_ai_turn, clean_ai_text,
                            clean_memory_ops, clean_plan_reply, clean_proposal,
                            clean_thread_summary, find_own_run, memory_facts,
                            parse_coach_reply, read_ai_messages, run_title, write_ai_memory)
from config import ADMIN_DAILY_AI_COACH_LIMIT, DAILY_AI_COACH_LIMIT
from llm_client import LLMRefused, LLMTruncated, call_llm
from storage import (UsageBusy, llm_api_key, llm_configured, read_llm_config,
                     release_advice_usage, reserve_advice_usage)


class TurnError(Exception):
    """Ход не состоялся: код причины и HTTP-статус, data — в ответ.

    Коды: empty_message, message_too_long, llm_not_configured,
    garmin_ai_not_allowed, usage_busy, daily_limit_reached, llm_refused,
    llm_truncated, llm_provider_error, llm_failed, llm_empty_reply.
    """

    def __init__(self, code, status, data=None):
        super().__init__(code)
        self.code = code
        self.status = status
        self.data = data or {}


def _llm_failure(reason, status, cfg, detail, error=False):
    """Сбой модели: код причины — в ответ, подробности — только в журнал.

    Провайдер описывает отказ своими словами, и в них бывают id организации,
    лимиты и фрагмент ключа (#53). Фразу по коду подбирает вызывающая сторона.
    """
    log = logging.exception if error else logging.warning
    log("LLM %s (%s/%s): %s", reason, cfg.get("provider"), cfg.get("model"), detail)
    raise TurnError(reason, status)


def default_ask(cfg, system_prompt, user_prompt, history=None):
    """Вызов модели с раскладкой сбоев как у сайта (см. run_ai_turn.ask)."""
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


def _thread_on_garmin_run(bucket, sub, thread):
    """Разбор открыт у пробежки из Garmin (#107, 13.3): вопрос в нём без
    разрешения — тот же отказ, что и прикрепление такой пробежки."""
    run_id = thread.get("run_id")
    if run_id is None:
        return False
    run = find_own_run(bucket, sub, run_id)
    return bool(run and run.get("source") == "garmin")


def _remember(bucket, sub, email, thread, turn, raw, write_memory):
    """Изменения памяти из ответа модели → новая версия памяти или None (#80).

    К этому моменту ответ получен и попытка списана, поэтому сбой записи
    памяти ход не роняет: ответ уходит спортсмену без изменений памяти.
    """
    ops = clean_memory_ops(raw, memory_facts(turn["memory"]))
    if not ops:
        return None
    try:
        return write_memory(bucket, sub, ops, "ai", created_by=email,
                            thread_id=thread["id"], garmin=turn.get("garmin_data", False))
    except Exception:
        logging.exception("ai memory: изменения из ответа модели не записаны")
        return None


def run_ai_turn(bucket, user, thread, text, run=None, channel="web",
                garmin_allowed=True, extra=None, ask=None, build_turn=None,
                write_memory=None, limit=None):
    """Один ход диалога: вопрос и ответ пишутся вместе или не пишутся вовсе.

    user — {"sub", "email", "role"}; role решает суточный лимит, если limit
    не передан явно (сайт передаёт вычисленный _ai_limit — тесты подменяют
    константы на уровне api). run — прикреплённая к вопросу пробежка
    (владение проверяет вызывающий). channel — откуда ход ("web" |
    "telegram"); пишется в карточку обеих реплик. garmin_allowed — данные
    Garmin разрешены каналом: сайт всегда разрешает, у Telegram это флаг
    стенда TELEGRAM_GARMIN (#43, решение 9). extra — поля вопроса сверх
    стандартных (бот пишет telegram_update_id).

    ask, build_turn и write_memory — вызовы модели, сборки контекста и
    записи памяти. Сайт передаёт свои (api._ask_llm, api.build_ai_turn,
    api.write_ai_memory): тесты продолжают подменять их на уровне api.

    Возвращает {"messages": [вопрос, ответ], "usage"} и, когда пробежки
    Garmin в ход не вошли, "garmin_excluded". Сбой — TurnError с кодом
    причины и HTTP-статусом.
    """
    ask = ask or default_ask
    build_turn = build_turn or build_ai_turn
    write_memory = write_memory or write_ai_memory
    sub, email = user["sub"], user["email"]
    if limit is None:
        limit = ADMIN_DAILY_AI_COACH_LIMIT if user.get("role") == "admin" \
            else DAILY_AI_COACH_LIMIT
    try:
        text = clean_ai_text(text)
    except AICoachError as e:
        raise TurnError(str(e), 400)
    cfg = read_llm_config(bucket)
    if not llm_configured(cfg):
        raise TurnError("llm_not_configured", 400)
    # Данные Garmin модели (#107) — только с согласием и к допущенному
    # провайдеру, а в Telegram ещё и при включённом TELEGRAM_GARMIN: без
    # флага ход идёт как без разрешения, с причиной telegram. Пробежку из
    # Garmin без этого прикрепить нельзя; попытка из лимита при этом не
    # тратится.
    garmin_ok, garmin_reason = garmin.ai_permission(bucket, sub, cfg.get("provider"))
    if not garmin_allowed:
        garmin_ok, garmin_reason = False, "telegram"
    if not garmin_ok and ((run and run.get("source") == "garmin")
                          or _thread_on_garmin_run(bucket, sub, thread)):
        raise TurnError("garmin_ai_not_allowed", 409, {"reason": garmin_reason})
    # Попытка занимается до обращения к модели (#53). «Лимит не исчерпан» и
    # прибавление — одна атомарная запись: при проверке до вызова и прибавлении
    # после одновременные запросы проходили проверку все разом.
    try:
        reserved = reserve_advice_usage(bucket, sub, limit)
    except UsageBusy:
        raise TurnError("usage_busy", 429)
    if reserved is None:
        raise TurnError("daily_limit_reached", 429, {"limit": limit})
    usage = {"count": reserved["count"], "limit": limit}

    # Ответа нет — попытка возвращается: сбой модели пользователю не в счёт.
    try:
        turn = build_turn(bucket, sub, thread,
                          read_ai_messages(bucket, sub, thread["id"]), run=run,
                          garmin_ok=garmin_ok)
        llm_res = ask(cfg, turn["system"], text, history=turn["history"])
        try:
            reply, envelope = parse_coach_reply(llm_res["text"])
        except ValueError as e:
            _llm_failure("llm_empty_reply", 502, cfg, e)
    except Exception:
        release_advice_usage(bucket, sub)
        raise
    memory = _remember(bucket, sub, email, thread, turn, envelope.get("memory"),
                       write_memory)
    # Краткое содержание разбора (#82): модель не дала нового — переносим
    # прежнее, чтобы последняя реплика тренера всегда несла свежее.
    new_summary = clean_thread_summary(envelope.get("summary"))
    summary = new_summary or turn["thread_summary"]
    garmin_data = turn["garmin_data"] or (not new_summary and turn["thread_summary_garmin"])

    # Вопрос пишется только вместе с ответом: сбой модели не оставляет в
    # разборе реплику, на которую никто не ответил.
    ctx = turn["ctx"]
    # Разбор нового плана (#69): вместо правок текущего плана — бриф и
    # каркас; proposal там не предлагается, и пришедший отбрасывается.
    draft = clean_plan_reply(envelope, turn["plan_builder"]) if turn["plan_builder"] else {}
    proposal = None if turn["plan_builder"] else \
        clean_proposal(envelope.get("proposal"), turn["plan_window"])
    if proposal:
        # К какой версии плана относится «было» — по ней apply решает,
        # применимо ли ещё предложение.
        proposal.update(plan_id=ctx["plan_id"], plan_version=ctx["plan_version"])
    asked = {"created_by": email, "channel": channel, **(extra or {})}
    if run:
        # Подпись хранится снимком: позже пробежку могут скрыть или поправить,
        # а в разборе должно остаться, о чём шла речь.
        asked.update(run_id=run["id"], run_title=run_title(run))
        # «Garmin [модель]» (garmin-attribution-coach-runs, решение 2) — только
        # у пробежки из Garmin; в контекст модели подпись не входит.
        attribution = garmin.source_label(run)
        if attribution:
            asked["run_attribution"] = attribution
    question = append_ai_message(bucket, sub, thread["id"], "athlete", text, asked)
    answer = append_ai_message(bucket, sub, thread["id"], "ai", reply, {
        "channel": channel,
        "run_ids": turn["focus_run_ids"],
        "provider": cfg["provider"], "model": cfg["model"],
        "input_tokens": llm_res["input_tokens"],
        "output_tokens": llm_res["output_tokens"],
        "based_on_llm_config_version": cfg["version"],
        "based_on_plan_id": ctx.get("plan_id"),
        "based_on_plan_version": ctx.get("plan_version"),
        "based_on_profile_version": ctx.get("profile_version", 0),
        "based_on_runs": [r.get("id") for r in ctx["last_runs"]],
        "based_on_memory_version": turn["memory_version"],
        **({"thread_summary": summary} if summary else {}),
        **({"proposal": proposal} if proposal else {}),
        **draft,
        **({"memory_changes": memory["changes"], "memory_version": memory["version"]}
           if memory else {}),
        "garmin_data": bool(garmin_data),
        # Пробежки Garmin не вошли в ход — причина остаётся в реплике, и
        # пометка под ответом видна и после перезагрузки.
        **({"garmin_excluded": garmin_reason} if turn["garmin_excluded"] else {}),
    })
    if proposal:
        answer = {**answer, "proposal_state": "open"}
    result = {"messages": [question, answer], "usage": usage}
    if turn["garmin_excluded"]:
        result["garmin_excluded"] = {"reason": garmin_reason}
    return result
