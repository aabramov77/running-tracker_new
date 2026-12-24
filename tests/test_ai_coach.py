"""ИИ-тренер (#46): разборы — хранилище, ход диалога и маршруты.

Модель не вызывается: `call_llm` подменён и отвечает из очереди, поэтому
проверяется то, что уходит провайдеру и что остаётся в хранилище после хода.
"""
import json
from collections import Counter

import pytest

from conftest import FakeRequest, interleave, put_json

SUB, OTHER = "u1", "u2"
ADMIN = {"sub": "admin-sub", "email": "aabramov77@gmail.com"}
STRANGER = {"sub": OTHER, "email": "other@example.com"}


def _reply(text="Неделя прошла ровно.", **extra):
    return {"text": json.dumps({"reply": text, **extra}, ensure_ascii=False),
            "input_tokens": 900, "output_tokens": 60}


@pytest.fixture
def llm(patched_api, fake_bucket, monkeypatch):
    """Подменяет модель: записывает вызовы и отвечает из очереди `replies`.
    Исключение в очереди поднимается вместо ответа."""
    patched_api.write_llm_config_version(fake_bucket, "openai", "gpt-test", "sk-test")
    calls, replies = [], []

    def fake(provider, model, api_key, system_prompt, user_prompt, effort=None, history=None):
        calls.append({"system": system_prompt, "user": user_prompt, "history": history})
        reply = replies.pop(0) if replies else _reply()
        if isinstance(reply, Exception):
            raise reply
        return reply

    monkeypatch.setattr(patched_api, "call_llm", fake)
    return {"calls": calls, "replies": replies}


def _json(response):
    return json.loads(response[0])


def _new_thread(api, title="Итоги недели", **who):
    body, code, _ = api(FakeRequest("POST", "/ai-coach/threads", {"title": title}), **who)
    assert code == 201
    return json.loads(body)["thread"]


def _say(api, thread_id, text="Как прошла неделя?", **who):
    return api(FakeRequest("POST", f"/ai-coach/threads/{thread_id}/messages",
                           {"text": text}), **who)


def _ai_objects(bucket, sub=SUB):
    return {k: v for k, v in bucket._store.items() if k.startswith(f"users/{sub}/ai_coach/")}


# ── хранилище: ветки ──────────────────────────────────────────────────────────

def test_thread_card_roundtrip(ai_coach_store_module, fake_bucket):
    thread = ai_coach_store_module.create_ai_thread(fake_bucket, SUB, "  Итоги \n недели  ",
                                             created_by="runner@example.com")
    assert thread["title"] == "Итоги недели"
    assert thread["created_by"] == "runner@example.com"
    assert thread["created_at"].endswith("Z")
    assert ai_coach_store_module.read_ai_thread(fake_bucket, SUB, thread["id"]) == thread


@pytest.mark.parametrize("title", [None, "", "   ", 42])
def test_thread_without_a_usable_title_still_gets_one(ai_coach_store_module, fake_bucket, title):
    assert ai_coach_store_module.create_ai_thread(fake_bucket, SUB, title)["title"]


def test_thread_title_is_capped(ai_coach_store_module, fake_bucket):
    thread = ai_coach_store_module.create_ai_thread(fake_bucket, SUB, "ы" * 500)
    assert len(thread["title"]) == ai_coach_store_module.AI_TITLE_MAX


@pytest.mark.parametrize("bad", ["", "nope", "../../registry", "20260101T000000000000-zzzzzzzz"])
def test_malformed_thread_id_is_not_found(ai_coach_store_module, fake_bucket, bad):
    assert ai_coach_store_module.read_ai_thread(fake_bucket, SUB, bad) is None


def test_list_shows_freshest_thread_first_with_counts(ai_coach_store_module, fake_bucket):
    first = ai_coach_store_module.create_ai_thread(fake_bucket, SUB, "первый")
    second = ai_coach_store_module.create_ai_thread(fake_bucket, SUB, "второй")
    ai_coach_store_module.append_ai_message(fake_bucket, SUB, second["id"], "athlete", "в")
    ai_coach_store_module.append_ai_message(fake_bucket, SUB, first["id"], "athlete", "а")
    last = ai_coach_store_module.append_ai_message(fake_bucket, SUB, first["id"], "ai", "б")

    listed = ai_coach_store_module.list_ai_threads(fake_bucket, SUB)
    assert [t["title"] for t in listed] == ["первый", "второй"]
    assert [t["messages"] for t in listed] == [2, 1]
    assert listed[0]["last_ts"] == last["ts"]


def test_list_skips_a_thread_nobody_spoke_in(ai_coach_store_module, fake_bucket):
    """Первый ход не дошёл до модели — пустой разбор в списке был бы мусором."""
    ai_coach_store_module.create_ai_thread(fake_bucket, SUB, "пустой")
    assert ai_coach_store_module.list_ai_threads(fake_bucket, SUB) == []


def test_archive_hides_the_thread_but_keeps_every_object(ai_coach_store_module, fake_bucket):
    thread = ai_coach_store_module.create_ai_thread(fake_bucket, SUB, "скрываемый")
    ai_coach_store_module.append_ai_message(fake_bucket, SUB, thread["id"], "athlete", "вопрос")
    before = _ai_objects(fake_bucket)

    assert ai_coach_store_module.archive_ai_thread(fake_bucket, SUB, thread["id"], "me") is True

    assert ai_coach_store_module.list_ai_threads(fake_bucket, SUB) == []
    assert ai_coach_store_module.read_ai_thread(fake_bucket, SUB, thread["id"]) is None
    after = _ai_objects(fake_bucket)
    assert before.items() <= after.items()            # ничего не изменено и не удалено
    (marker,) = set(after) - set(before)
    assert marker.endswith("/archived.json")
    assert json.loads(after[marker])["archived_by"] == "me"


def test_archive_of_unknown_thread_reports_nothing_to_hide(ai_coach_store_module, fake_bucket):
    assert ai_coach_store_module.archive_ai_thread(fake_bucket, SUB, "nope") is False
    thread = ai_coach_store_module.create_ai_thread(fake_bucket, SUB, "т")
    assert ai_coach_store_module.archive_ai_thread(fake_bucket, SUB, thread["id"]) is True
    assert ai_coach_store_module.archive_ai_thread(fake_bucket, SUB, thread["id"]) is False


# ── хранилище: реплики ────────────────────────────────────────────────────────

def test_messages_keep_their_order_and_are_never_rewritten(ai_coach_store_module, fake_bucket):
    thread = ai_coach_store_module.create_ai_thread(fake_bucket, SUB, "т")
    first = ai_coach_store_module.append_ai_message(fake_bucket, SUB, thread["id"], "athlete", "раз")
    path = ai_coach_store_module.p_ai_msg(SUB, thread["id"], first["id"])
    stored = fake_bucket._store[path]

    for i, role in enumerate(["ai", "athlete", "ai"]):
        ai_coach_store_module.append_ai_message(fake_bucket, SUB, thread["id"], role, f"m{i}")

    messages = ai_coach_store_module.read_ai_messages(fake_bucket, SUB, thread["id"])
    assert [m["text"] for m in messages] == ["раз", "m0", "m1", "m2"]
    assert [m["role"] for m in messages] == ["athlete", "ai", "athlete", "ai"]
    assert fake_bucket._store[path] == stored


def test_message_extra_fields_are_stored_with_it(ai_coach_store_module, fake_bucket):
    thread = ai_coach_store_module.create_ai_thread(fake_bucket, SUB, "т")
    ai_coach_store_module.append_ai_message(fake_bucket, SUB, thread["id"], "ai", "ответ",
                                     {"model": "gpt-test", "input_tokens": 7})
    (message,) = ai_coach_store_module.read_ai_messages(fake_bucket, SUB, thread["id"])
    assert message["model"] == "gpt-test" and message["input_tokens"] == 7


@pytest.mark.parametrize("text,code", [("", "empty_message"), ("   ", "empty_message"),
                                       (None, "empty_message"), (17, "empty_message"),
                                       ("я" * 2001, "message_too_long")])
def test_message_text_is_validated(ai_coach_store_module, text, code):
    with pytest.raises(ai_coach_store_module.AICoachError, match=code):
        ai_coach_store_module.clean_ai_text(text)


def test_message_text_is_trimmed(ai_coach_store_module):
    assert ai_coach_store_module.clean_ai_text("  вопрос \n") == "вопрос"


# ── история для модели ────────────────────────────────────────────────────────

def _dialogue(n):
    return [{"role": "athlete" if i % 2 == 0 else "ai", "text": f"m{i}"} for i in range(n)]


def test_history_maps_roles_and_wraps_answers_in_the_reply_envelope(ai_coach_store_module):
    history = ai_coach_store_module.ai_history(_dialogue(2))
    assert history[0] == {"role": "user", "content": "m0"}
    assert history[1]["role"] == "assistant"
    assert json.loads(history[1]["content"]) == {"reply": "m1"}


def test_a_usual_thread_goes_to_the_model_whole(ai_coach_store_module):
    """Память диалогов (#82): не последние 12 реплик, а весь разбор."""
    history = ai_coach_store_module.ai_history(_dialogue(40))
    assert len(history) == 40
    assert json.loads(history[-1]["content"]) == {"reply": "m39"}


def test_a_long_thread_keeps_the_latest_turns_that_fit(ai_coach_store_module):
    dialogue = [{**m, "text": m["text"].ljust(100)} for m in _dialogue(40)]
    history = ai_coach_store_module.ai_history(dialogue, budget=1000)
    assert len(history) == 10
    assert json.loads(history[-1]["content"])["reply"].strip() == "m39"
    assert ai_coach_store_module.ai_history_start(dialogue, budget=1000) == 30


def test_history_never_opens_with_an_answer(ai_coach_store_module):
    """Лимит мог разрезать пару; провайдеры ждут первым ход пользователя."""
    dialogue = [{**m, "text": m["text"].ljust(100)} for m in _dialogue(40)]
    history = ai_coach_store_module.ai_history(dialogue, budget=500)
    assert history[0]["role"] == "user"
    assert len(history) == 4


def test_the_last_exchange_goes_even_when_it_is_over_the_budget(ai_coach_store_module):
    dialogue = _dialogue(4) + [{"role": "ai", "text": "ответ" * 100}]
    dialogue[3]["role"] = "athlete"                     # m0 m1 m2 вопрос → длинный ответ
    assert ai_coach_store_module.ai_history_start(dialogue, budget=10) == 3
    assert [h["role"] for h in ai_coach_store_module.ai_history(dialogue, budget=10)] == ["user", "assistant"]
    assert ai_coach_store_module.ai_history_start([{"role": "ai", "text": "x"}], budget=0) == 1


def test_history_of_a_new_thread_is_empty(ai_coach_store_module):
    assert ai_coach_store_module.ai_history([]) == []


# ── разбор ответа модели ──────────────────────────────────────────────────────

def test_reply_is_taken_from_the_envelope(ai_coach_store_module):
    reply, envelope = ai_coach_store_module.parse_coach_reply('{"reply": " Всё хорошо. ", "x": 1}')
    assert reply == "Всё хорошо." and envelope["x"] == 1


def test_reply_survives_text_around_the_json(ai_coach_store_module):
    reply, _ = ai_coach_store_module.parse_coach_reply('Вот ответ:\n{"reply": "Ок"}\nУдачи!')
    assert reply == "Ок"


def test_plain_text_answer_is_used_as_is(ai_coach_store_module):
    """Модель вышла из JSON-режима — ход всё равно состоялся."""
    reply, envelope = ai_coach_store_module.parse_coach_reply("Просто текст без скобок.")
    assert reply == "Просто текст без скобок." and envelope == {}


@pytest.mark.parametrize("text", ["", "   ", '{"reply": ""}', '{"reply": null}',
                                  '{"answer": "не тот ключ"}', '{"reply": 5}'])
def test_empty_reply_is_an_error(ai_coach_store_module, text):
    with pytest.raises(ValueError):
        ai_coach_store_module.parse_coach_reply(text)


# ── вид разбора: новый план (#69) ─────────────────────────────────────────────

def test_plan_thread_gets_its_kind_and_default_title(api, fake_bucket, ai_coach_store_module):
    body, code, _ = api(FakeRequest("POST", "/ai-coach/threads", {"kind": "plan"}))
    thread = json.loads(body)["thread"]
    assert code == 201
    assert thread["kind"] == "plan" and thread["title"] == "Новый план"
    assert thread["run_id"] is None
    assert ai_coach_store_module.read_ai_thread(fake_bucket, SUB, thread["id"]) == thread


def test_plan_thread_keeps_its_own_title_and_ignores_the_run(api, fake_bucket):
    """run_id при kind=plan не ищется: несуществующая пробежка не даёт 404."""
    body, code, _ = api(FakeRequest("POST", "/ai-coach/threads",
                                    {"kind": "plan", "title": "Марафон весной", "run_id": 999}))
    thread = json.loads(body)["thread"]
    assert code == 201
    assert thread["title"] == "Марафон весной" and thread["run_id"] is None


@pytest.mark.parametrize("kind", ["x", "general", "run", 1, ""])
def test_unknown_thread_kind_is_rejected(api, fake_bucket, kind):
    body, code, _ = api(FakeRequest("POST", "/ai-coach/threads", {"kind": kind}))
    assert code == 400 and json.loads(body)["error"] == "invalid_kind"
    assert not _ai_objects(fake_bucket)


def test_thread_without_kind_is_as_before(api):
    thread = _new_thread(api)
    assert thread["kind"] == "general" and thread["title"] == "Итоги недели"


# ── ход диалога через HTTP ────────────────────────────────────────────────────

def test_turn_stores_question_and_answer(api, llm, fake_bucket, ai_coach_store_module):
    thread = _new_thread(api)
    body, code, _ = _say(api, thread["id"], "  Как прошла неделя?  ")
    assert code == 201
    question, answer = json.loads(body)["messages"]

    assert question["role"] == "athlete" and question["text"] == "Как прошла неделя?"
    assert answer["role"] == "ai" and answer["text"] == "Неделя прошла ровно."
    assert question["id"] < answer["id"]
    assert ai_coach_store_module.read_ai_messages(fake_bucket, SUB, thread["id"]) == [question, answer]


def test_answer_records_what_it_was_based_on(api, llm):
    thread = _new_thread(api)
    _, answer = _json(_say(api, thread["id"]))["messages"]
    assert (answer["provider"], answer["model"]) == ("openai", "gpt-test")
    assert (answer["input_tokens"], answer["output_tokens"]) == (900, 60)
    assert answer["based_on_llm_config_version"] == 1
    for field in ("based_on_plan_id", "based_on_plan_version",
                  "based_on_profile_version", "based_on_runs"):
        assert field in answer


def test_model_gets_the_question_fresh_context_and_no_history_at_first(api, llm):
    api(FakeRequest("POST", "/", json_body={"id": 1, "date": "2026-08-16", "dist": 12.5}))
    thread = _new_thread(api)
    _say(api, thread["id"], "Что с объёмом?")

    (call,) = llm["calls"]
    assert call["user"] == "Что с объёмом?"
    assert call["history"] == []
    assert "беговой тренер" in call["system"]
    assert "JSON" in call["system"]                 # без слова провайдер отвергнет JSON-режим
    assert "2026-08-16" in call["system"] and "12.5км" in call["system"]


def test_follow_up_carries_the_earlier_turns(api, llm):
    thread = _new_thread(api)
    llm["replies"].append(_reply("Первый ответ."))
    _say(api, thread["id"], "Первый вопрос")
    _say(api, thread["id"], "А почему?")

    history = llm["calls"][1]["history"]
    assert [h["role"] for h in history] == ["user", "assistant"]
    assert history[0]["content"] == "Первый вопрос"
    assert json.loads(history[1]["content"]) == {"reply": "Первый ответ."}
    assert llm["calls"][1]["user"] == "А почему?"


def test_context_is_rebuilt_on_every_turn(api, llm):
    """Пробежка, добавленная между репликами, видна уже следующему ходу."""
    thread = _new_thread(api)
    _say(api, thread["id"])
    api(FakeRequest("POST", "/", json_body={"id": 7, "date": "2026-08-20", "dist": 21.1}))
    _say(api, thread["id"])
    assert "21.1км" not in llm["calls"][0]["system"]
    assert "21.1км" in llm["calls"][1]["system"]


def test_plain_text_from_the_model_still_becomes_an_answer(api, llm):
    thread = _new_thread(api)
    llm["replies"].append({"text": "Ответ без JSON.", "input_tokens": 1, "output_tokens": 1})
    body, code, _ = _say(api, thread["id"])
    assert code == 201
    assert json.loads(body)["messages"][1]["text"] == "Ответ без JSON."


# ── сбои: в разборе не остаётся вопроса без ответа ───────────────────────────

def _failures(api_module):
    """Что случилось с моделью → код ответа и код причины. Текста сбоя в
    ответе нет (#53): фразу по коду причины подбирает фронтенд."""
    return [(api_module.LLMRefused("нет медицинских рекомендаций"), 422, "llm_refused"),
            (api_module.LLMTruncated("оборвано"), 502, "llm_truncated"),
            (RuntimeError("connection reset"), 502, "llm_failed"),
            ({"text": '{"reply": ""}', "input_tokens": 1, "output_tokens": 1}, 502,
             "llm_empty_reply")]


@pytest.mark.parametrize("case", range(4))
def test_failed_turn_writes_nothing_and_costs_nothing(api, llm, patched_api, fake_bucket, case):
    failure, expected_code, reason = _failures(patched_api)[case]
    thread = _new_thread(api)
    before = _ai_objects(fake_bucket)
    llm["replies"].append(failure)

    body, code, _ = _say(api, thread["id"])

    assert (code, json.loads(body)) == (expected_code, {"error": reason})
    assert _ai_objects(fake_bucket) == before
    assert patched_api.read_advice_usage(fake_bucket, SUB)["count"] == 0


def test_turn_after_a_failure_goes_through(api, llm):
    thread = _new_thread(api)
    llm["replies"].append(RuntimeError("timeout"))
    assert _say(api, thread["id"])[1] == 502
    body, code, _ = _say(api, thread["id"])
    assert code == 201 and len(json.loads(body)["messages"]) == 2


# ── отказы до вызова модели ───────────────────────────────────────────────────

@pytest.mark.parametrize("text,error", [("", "empty_message"), ("   ", "empty_message"),
                                        ("я" * 2001, "message_too_long")])
def test_bad_text_is_rejected_before_the_model(api, llm, text, error):
    thread = _new_thread(api)
    body, code, _ = _say(api, thread["id"], text)
    assert code == 400 and error in body
    assert llm["calls"] == []


def test_turn_without_llm_config_is_refused(api):
    thread = _new_thread(api)
    body, code, _ = _say(api, thread["id"])
    assert code == 400 and "LLM config not set" in body


@pytest.mark.parametrize("thread_id", ["20260101T000000000000-deadbeef", "nope"])
def test_unknown_thread_is_404_everywhere(api, llm, thread_id):
    base = f"/ai-coach/threads/{thread_id}"
    assert api(FakeRequest("GET", base))[1] == 404
    assert api(FakeRequest("POST", f"{base}/messages", {"text": "вопрос"}))[1] == 404
    assert api(FakeRequest("POST", f"{base}/archive"))[1] == 404
    assert llm["calls"] == []


def test_archived_thread_takes_no_more_messages(api, llm):
    thread = _new_thread(api)
    _say(api, thread["id"])
    assert api(FakeRequest("POST", f"/ai-coach/threads/{thread['id']}/archive"))[1] == 200
    assert _say(api, thread["id"])[1] == 404
    assert _json(api(FakeRequest("GET", "/ai-coach/threads")))["threads"] == []


# ── суточный лимит ────────────────────────────────────────────────────────────

def _spend(storage_module, bucket, sub, count):
    for _ in range(count):
        assert storage_module.reserve_advice_usage(bucket, sub, limit=10 ** 6)


def test_usage_counts_each_message_and_is_reported(api, llm):
    thread = _new_thread(api)
    assert _json(_say(api, thread["id"]))["usage"] == {"count": 1, "limit": 30}
    assert _json(_say(api, thread["id"]))["usage"] == {"count": 2, "limit": 30}
    assert _json(api(FakeRequest("GET", "/ai-coach/threads")))["usage"] == {"count": 2, "limit": 30}


def test_daily_limit_stops_the_turn_before_the_model(api, llm, storage_module, fake_bucket):
    thread = _new_thread(api)
    _spend(storage_module, fake_bucket, SUB, 30)
    body, code, _ = _say(api, thread["id"])
    assert code == 429
    assert json.loads(body) == {"error": "daily_limit_reached", "limit": 30}
    assert llm["calls"] == []


def test_admin_has_a_higher_limit(api, llm, storage_module, fake_bucket):
    thread = _new_thread(api, **ADMIN)
    _spend(storage_module, fake_bucket, ADMIN["sub"], 30)
    body, code, _ = _say(api, thread["id"], **ADMIN)
    assert code == 201 and json.loads(body)["usage"] == {"count": 31, "limit": 300}


# ── изоляция ──────────────────────────────────────────────────────────────────

def test_thread_is_invisible_to_another_user(api, llm, fake_bucket):
    thread = _new_thread(api)
    _say(api, thread["id"], "личный вопрос")
    base = f"/ai-coach/threads/{thread['id']}"
    before = _ai_objects(fake_bucket)

    assert _json(api(FakeRequest("GET", "/ai-coach/threads"), **STRANGER))["threads"] == []
    assert api(FakeRequest("GET", base), **STRANGER)[1] == 404
    assert api(FakeRequest("POST", f"{base}/messages", {"text": "чужой"}), **STRANGER)[1] == 404
    assert api(FakeRequest("POST", f"{base}/archive"), **STRANGER)[1] == 404

    assert _ai_objects(fake_bucket) == before
    assert _ai_objects(fake_bucket, OTHER) == {}


def test_thread_view_returns_card_and_messages(api, llm):
    thread = _new_thread(api, "Разбор длительной")
    _say(api, thread["id"])
    view = _json(api(FakeRequest("GET", f"/ai-coach/threads/{thread['id']}")))
    assert view["thread"]["title"] == "Разбор длительной"
    assert [m["role"] for m in view["messages"]] == ["athlete", "ai"]
    assert view["usage"]["count"] == 1

    (listed,) = _json(api(FakeRequest("GET", "/ai-coach/threads")))["threads"]
    assert listed["id"] == thread["id"] and listed["messages"] == 2


# ══ Фаза 2: разбор выбранной тренировки ══════════════════════════════════════

DETAILS = {
    "laps": [
        {"lap": 1, "dist_km": 1.0, "duration_sec": 330, "pace": "5:30", "avg_hr": 138, "max_hr": 145, "cadence": 170},
        {"lap": 2, "dist_km": 1.0, "duration_sec": 320, "pace": "5:20", "avg_hr": 146, "max_hr": 151, "cadence": 172},
        {"lap": 3, "dist_km": 1.0, "duration_sec": 310, "pace": "5:10", "avg_hr": 152, "max_hr": 158, "cadence": 174},
        {"lap": 4, "dist_km": 1.0, "duration_sec": 300, "pace": "5:00", "avg_hr": 158, "max_hr": 166, "cadence": 176},
    ],
    "samples": {"t_offset_sec": [0, 20, 40, 60, 80], "hr": [100, 120, 140, 160, 170],
                "pace_sec_per_km": [330, 325, 315, 305, 300], "altitude_m": [10, 10, 11, 11, 12]},
}
ZONES = [{"name": "Z1 восстановление", "from": 95, "to": 114},
         {"name": "Z2 аэробная", "from": 114, "to": 133},
         {"name": "Z3 темповая", "from": 133, "to": 152},
         {"name": "Z4 ПАНО", "from": 152, "to": 171},
         {"name": "Z5 максимальная", "from": 171, "to": 190}]
RUN_TITLE = "Длительный 4 км · 2026-08-23"
FOCUS_MARKER = "Тренировки, выбранные спортсменом для разбора"


def _seed_details(bucket, run_id, details=DETAILS, sub=SUB):
    path = f"users/{sub}/runs/{run_id}/v1/details.json"
    bucket.blob(path).upload_from_string(json.dumps(details))
    bucket.blob(f"users/{sub}/runs/{run_id}/manifest.json").upload_from_string(
        json.dumps({"current_version": 1, "gcs_object_path": path}))


def _seed_reviewable_run(api, patched_api, fake_bucket):
    """План на две недели и длительная с деталями в воскресенье первой.
    Возвращает id пробежки."""
    plan = patched_api.create_plan(fake_bucket, SUB, {"race_name": "HM", "plan_start": "2026-08-17"})
    patched_api.save_plan_weeks(fake_bucket, SUB, plan["id"], [
        {"w": 1, "start": "17.08", "type": "dev", "accent": "Развитие",
         "mon": "10 км", "sun": "16 км легко"},
        {"w": 2, "start": "24.08", "type": "peak", "mon": "12 км"},
    ], "seed")
    api(FakeRequest("POST", "/", json_body={
        "id": 501, "date": "2026-08-23", "dist": 4.0, "type": "long", "time": "21:00",
        "pace": "5:15", "hr": 149, "feel": "hard", "notes": "тяжело в конце"}))
    runs = patched_api.read_runs(fake_bucket, SUB)
    next(r for r in runs if r["id"] == 501)["details_available"] = True
    put_json(fake_bucket, f"users/{SUB}/runs.json", runs)
    _seed_details(fake_bucket, 501)
    return 501


def _run_thread(api, run_id, **who):
    body, code, _ = api(FakeRequest("POST", "/ai-coach/threads", {"run_id": run_id}), **who)
    assert code == 201
    return json.loads(body)["thread"]


# ── расчёты по деталям ────────────────────────────────────────────────────────

def test_half_paces_compare_the_two_halves_of_the_laps(storage_module):
    assert storage_module.half_paces(DETAILS) == (325, 305)


@pytest.mark.parametrize("laps", [[], DETAILS["laps"][:3],
                                  [{"lap": 1, "dist_km": 0, "duration_sec": 0}] * 6])
def test_half_paces_need_enough_real_laps(storage_module, laps):
    assert storage_module.half_paces({"laps": laps}) is None


def test_zone_minutes_follow_the_samples(storage_module):
    """Сэмпл держит время до следующего: по 20 секунд в Z1–Z4, последний не в счёт."""
    zones = storage_module.hr_zone_minutes(DETAILS, ZONES)
    assert [(z["name"], z["min"], z["pct"]) for z in zones] == [
        ("Z1 восстановление", 0.3, 25), ("Z2 аэробная", 0.3, 25),
        ("Z3 темповая", 0.3, 25), ("Z4 ПАНО", 0.3, 25)]


def test_zone_minutes_keep_time_below_the_first_zone(storage_module):
    """Иначе проценты остальных зон завышены."""
    details = {"samples": {"t_offset_sec": [0, 10, 20], "hr": [80, 120, 120]}}
    zones = storage_module.hr_zone_minutes(details, ZONES)
    assert [(z["name"], z["pct"]) for z in zones] == [("ниже Z1", 50), ("Z2 аэробная", 50)]


def test_zone_minutes_do_not_count_a_watch_pause(storage_module):
    details = {"samples": {"t_offset_sec": [0, 10, 910, 920], "hr": [120, 120, 120, 120]}}
    (zone,) = storage_module.hr_zone_minutes(details, ZONES)
    assert zone["min"] == round((10 + storage_module.ZONE_GAP_CAP_SEC + 10) / 60, 1)


@pytest.mark.parametrize("details,zones", [
    ({}, ZONES), (DETAILS, []), (DETAILS, None),
    ({"samples": {"t_offset_sec": [0], "hr": [120]}}, ZONES),
    ({"samples": {"t_offset_sec": [0, 5, 10], "hr": [None, None, None]}}, ZONES),
    ({"samples": {"t_offset_sec": [0, 5, 10], "hr": [120]}}, ZONES),
])
def test_zone_minutes_without_data_are_empty(storage_module, details, zones):
    assert storage_module.hr_zone_minutes(details, zones) == []


# ── какие пробежки в фокусе ───────────────────────────────────────────────────

def _asked(run_id=None):
    return {"role": "athlete", "text": "в", **({"run_id": run_id} if run_id else {})}


def test_focus_is_the_thread_run_plus_attached_ones(ai_coach_store_module):
    ids = ai_coach_store_module.ai_focus_run_ids({"run_id": 1}, [_asked(2), _asked()], run_id=3)
    assert ids == [1, 2, 3]


def test_focus_of_a_general_thread_without_attachments_is_empty(ai_coach_store_module):
    assert ai_coach_store_module.ai_focus_run_ids({"run_id": None}, [_asked(), _asked()]) == []


def test_focus_keeps_the_latest_runs_and_moves_a_repeat_to_the_end(ai_coach_store_module):
    messages = [_asked(2), _asked(3), _asked(4)]
    assert ai_coach_store_module.ai_focus_run_ids({"run_id": 1}, messages) == [2, 3, 4]
    assert ai_coach_store_module.ai_focus_run_ids({"run_id": 1}, messages, run_id=2) == [3, 4, 2]


def test_focus_forgets_runs_attached_before_the_history_window(ai_coach_store_module):
    messages = [_asked(9)] + [_asked() for _ in range(ai_coach_store_module.AI_FOCUS_WINDOW)]
    assert ai_coach_store_module.ai_focus_run_ids({"run_id": None}, messages) == []


def test_run_title_survives_missing_fields(ai_coach_store_module):
    assert ai_coach_store_module.run_title({"type": "tempo", "dist": 10.0, "date": "2026-08-20"}) == \
        "Темповый 10 км · 2026-08-20"
    assert ai_coach_store_module.run_title({}) == "Тренировка"
    assert ai_coach_store_module.run_title({"dist": "много", "date": "2026-08-20"}) == "Тренировка · 2026-08-20"


# ── блок пробежки в промпте ───────────────────────────────────────────────────

def test_garmin_feel_for_model(storage_module, ai_coach_store_module, fake_bucket):
    import llm_prompt as prompt
    runs = [dict(id=i, date="2026-12-01", dist=5, source="garmin", version=v, feel=f)
            for i, (v, f) in enumerate([(1, "good"), (1, "bad"), (2, "hard"), (2, None)], 1)]
    put_json(fake_bucket, f"users/{SUB}/runs.json", runs)
    ctx = storage_module.build_llm_context(fake_bucket, SUB)
    text = prompt.format_context_for_llm(ctx)
    assert text.count("ощ:") == 1 and "тяжёлых или плохих: 1 из 1" in text
    for r in runs:
        focus = ai_coach_store_module.build_run_focus(fake_bucket, SUB, r, ctx)
        assert ("не указал" in prompt.format_run_focus(focus)) == (r["id"] != 3)
    assert storage_module.read_runs(fake_bucket, SUB) == runs


def _focus(storage_module, **over):
    run = {"id": 501, "date": "2026-08-23", "dist": 4.0, "type": "long", "time": "21:00",
           "pace": "5:15", "hr": 149, "max_hr": 166, "feel": "hard", "notes": "тяжело в конце"}
    focus = {"run": run, "laps": DETAILS["laps"], "hr_drift_pct": 8.9,
             "half_paces": (325, 305), "zones": storage_module.hr_zone_minutes(DETAILS, ZONES),
             "hr_max": 190, "hr_max_estimated": False,
             "planned": {"week": 1, "day": "sun", "text": "16 км легко", "phase": "dev", "accent": ""}}
    focus.update(over)
    return focus


def _block(storage_module, **over):
    import llm_prompt
    return llm_prompt.format_run_focus(_focus(storage_module, **over))


def test_run_block_puts_plan_laps_and_derived_figures_together(storage_module):
    text = _block(storage_module)
    assert "Тренировка 2026-08-23, длительный" in text
    assert "4.0 км, за 21:00, темп 5:15/км, пульс ср. 149, макс 166" in text
    assert "Ощущения спортсмена: тяжело" in text and "тяжело в конце" in text
    assert "По плану в этот день (неделя 1, Развитие): «16 км легко»" in text
    assert "  1: 1 км, за 5:30, темп 5:30/км, пульс 138/145, каденс 170" in text
    assert "Темп по половинам (по кругам): 5:25 → 5:05/км" in text
    assert "HR-drift: +8.9%" in text
    assert "Время в пульсовых зонах (макс. пульс 190): Z1 восстановление — 0.3 мин (25%)" in text


@pytest.mark.parametrize("cell,dist,expected", [
    ("10 км легко", 10.4, "план 10 км, факт 10,4 км (+4 %, в допуске)"),
    ("10 км легко", 13, "план 10 км, факт 13 км (+30 %)"),
    ("5 км легко", 4, "план 5 км, факт 4 км (-20 %, в допуске)"),
    ("15 км легко", 16.5, "план 15 км, факт 16,5 км (+10 %, в допуске)"),
    ("15 км легко", 13, "план 15 км, факт 13 км (-13 %)"),
    ("6 км легко + 4×20 с", 7.4, None),
    ("10–12 км легко", 13, None),
    ("40 мин легко", 7, None),
])
def test_day_volume(ai_coach_store_module, fake_bucket, cell, dist, expected):
    import llm_prompt
    run = dict(id=1, plan_id="a", date="2027-03-08", dist=dist)
    ctx = dict(plan_id="a", plan_start=run["date"], plan_weeks=[dict(mon=cell)], last_runs=[run])
    focus = ai_coach_store_module.build_run_focus(fake_bucket, SUB, run, ctx)
    lines = llm_prompt.format_run_focus(focus).splitlines()
    if expected:
        pos = next(i for i, line in enumerate(lines) if line.startswith("По плану"))
        assert lines[pos + 1] == "Объём дня: " + expected
    else:
        assert not any(line.startswith("Объём дня:") for line in lines)


@pytest.mark.parametrize("case", ["treadmill", "other", "unplanned", "old", "split", "boundary"])
def test_no_day_volume(ai_coach_store_module, fake_bucket, case):
    import llm_prompt
    run = dict(id=1, plan_id="a", date="2027-03-08", dist=8)
    other = dict(run, id=2, dist=6)
    later = [dict(id=i, date="2027-03-09") for i in range(3, 17)]
    if case in ("treadmill", "other"):
        run["indoor"] = case
    if case == "unplanned":
        run["plan_id"] = None
    active = {"old": later + [run], "split": [run, other],
              "boundary": later[:13] + [run, other]}.get(case, [run])
    ctx = dict(plan_id="a", plan_start=run["date"], plan_weeks=[dict(mon="14 км легко")],
               last_runs=active[:14])
    for selected in ([run, other] if case in ("split", "boundary") else [run]):
        counts = Counter(r["date"] for r in active)
        focus = ai_coach_store_module.build_run_focus(fake_bucket, SUB, selected, ctx, counts)
        assert "Объём дня:" not in llm_prompt.format_run_focus(focus)


@pytest.mark.parametrize("deleted", [False, True])
def test_day_volume_with_filtered_garmin_run(storage_module, ai_coach_store_module,
                                             fake_bucket, deleted):
    day = "2027-03-08"
    plan = storage_module.create_plan(fake_bucket, SUB, {"plan_start": day})
    storage_module.save_plan_weeks(fake_bucket, SUB, plan["id"], [
        dict(w=1, start="08.03.2027", mon="10 км легко")])
    manual = dict(id=1, plan_id=plan["id"], date=day, dist=5, type="easy")
    hidden = dict(manual, id=2, source="garmin", dist=5.2, deleted=deleted,
                  notes="Закрытая заметка с часов")
    put_json(fake_bucket, f"users/{SUB}/runs.json", [manual, hidden])
    turn = ai_coach_store_module.build_ai_turn(fake_bucket, SUB, {"run_id": 1}, [],
                                               garmin_ok=False)
    assert "«10 км легко»" in turn["system"]
    assert [r["id"] for r in turn["ctx"]["last_runs"]] == [1]
    assert turn["focus_run_ids"] == [1] and not turn["garmin_data"]
    assert hidden["notes"] not in turn["system"] and "5.2 км" not in turn["system"]
    if deleted:
        assert "Объём дня: план 10 км, факт 5 км (-50 %)" in turn["system"]
    else:
        assert "Объём дня:" not in turn["system"]


@pytest.mark.parametrize("kind,sport", [("interval", 0), ("strides", 0), ("treadmill", 1),
                                        ("interval", 45)])
def test_watch_focus(ai_coach_store_module, fake_bucket, fit_module, kind, sport):
    import llm_prompt
    from conftest import fit_generator
    data = fit_module.parse_fit_file(fit_generator().build_workout(kind, sport))
    _seed_details(fake_bucket, 10, data)
    run = dict(id=10, details_available=True, indoor=data["summary"]["indoor"], date=data["date"])
    focus = ai_coach_store_module.build_run_focus(fake_bucket, SUB, run, {})
    assert focus["half_paces"] is focus["hr_drift_pct"] is None
    goal = "3×8 мин по 5:25–5:30" if sport == 1 else "4×2 км по 4:38–4:42"
    focus.update(planned=dict(week=1, text=goal + " (162–168)"), unplanned=False)
    text = llm_prompt.format_run_focus(focus)
    assert "Отрезки" in text and "Круги" in text
    if kind == "strides":
        assert "6 км за 36:00, темп 6:00/км, пульс 130" in text
        assert text.count("ускорения: 4×20 с") == 1 and "в цели" not in text
    elif sport:
        assert "с часов неточны" in text and "в цели" in text
        assert "с/км)" not in text and "по кругам" not in text
        if sport == 1:
            assert "спроси один раз" in text
            focus["run"]["notes"] = "11 км/ч, уклон 1 %"
            text = llm_prompt.format_run_focus(focus)
            assert "11 км/ч, уклон 1 %" in text and "сравнивай с целью" in text
        else:
            assert "В помещении" in text and "полотна" not in text
    else:
        assert "повторов 4 из 4" in text and "по кругам 4:30 → 4:40" in text
        assert text.count("темп 4:35/км (в допуске: быстрее цели на 3 с/км)") == 4
        assert text.count("пульс 167/175 (в цели)") == 4
        for lap in focus["laps"]:
            if lap.get("role") == "work":
                lap.update(duration_sec=266 * lap["dist_km"], avg_hr=173)
        fast = llm_prompt.format_run_focus(focus)
        assert fast.count("темп 4:26/км (быстрее цели на 12 с/км)") == 4
        assert fast.count("выше цели на 5 уд/мин") == 4 and "в допуске" not in fast
        for cell in ("4×2 км, пауза 2:30", "2×2 км по 5:33–5:36 / 2 мин + 4×200 м"):
            focus["planned"]["text"] = cell
            text = llm_prompt.format_run_focus(focus)
            assert cell in text and "цели" not in text


@pytest.mark.parametrize("sport,label", [(0, ""), (1, "дорожка"), (45, "в помещении"), (None, "")])
def test_last_runs_structure(storage_module, fake_bucket, fit_module, sport, label):
    import llm_prompt
    from conftest import fit_generator
    data = fit_module.parse_fit_file(fit_generator().build_workout(sub_sport=sport)) if sport is not None else DETAILS
    _seed_details(fake_bucket, 10, data)
    run = dict(id=10, date="2026-12-01", dist=13, details_available=True,
               indoor=data.get("summary", {}).get("indoor"))
    put_json(fake_bucket, f"users/{SUB}/runs.json", [run])
    text = llm_prompt.format_context_for_llm(storage_module.build_llm_context(fake_bucket, SUB))
    if sport is None:
        assert "лапы:" in text and "HR-drift:" in text
    else:
        assert label in text and "повторы: 4×2 км, темп 4:35" in text
        assert "лапы:" not in text and "HR-drift:" not in text and "полотна" not in text


@pytest.mark.parametrize("kind,initial_rest", [("interval", False), ("strides", False), ("strides", True)])
def test_end_of_workout_after_rest(storage_module, fake_bucket, fit_module, kind, initial_rest):
    import llm_prompt
    from conftest import fit_generator
    from run_structure import guess_type, repeats, segments
    data = fit_module.parse_fit_file(fit_generator().build_workout(kind))
    laps = data["laps"]
    rest = next(lap for lap in laps if lap["role"] == "recovery")
    if kind == "interval":
        laps.pop()  # серия без заминки
    if initial_rest:
        laps.insert(1, dict(rest))
    laps.extend([dict(rest), dict(DETAILS["laps"][0], role="work", step=None)])
    assert len(repeats(segments(data))) == 4
    assert guess_type(data, data["date"], 13, None, []) == ("interval" if kind == "interval" else "easy")
    _seed_details(fake_bucket, 10, data)
    run = dict(id=10, date=data["date"], dist=13, details_available=True)
    put_json(fake_bucket, f"users/{SUB}/runs.json", [run])
    recent = llm_prompt.format_context_for_llm(storage_module.build_llm_context(fake_bucket, SUB))
    cell = "4×2 км по 4:38–4:42" if kind == "interval" else "6 км легко + 4×20 с"
    text = _block(storage_module, laps=laps, planned=dict(week=1, text=cell))
    assert "работа: 1 км за 5:30" in text
    if kind == "interval":
        assert "повторов 4 из 4" in text and text.count("цели на") == 4
        assert "повторы: 4×2 км" in recent
        cell = "3×2 км по 4:38–4:42 (162–168)"
        text = _block(storage_module, laps=laps, planned=dict(week=1, text=cell))
        assert cell in text and "повторов 4\n" in text
        assert "цель" not in text and "цели" not in text
    else:
        assert "работа: 6 км" in text and "повторов " not in text
        assert "ускорения: 4×20 с" in text and "ускорения: 4×20 с" in recent
        assert "повторы:" not in recent


@pytest.mark.parametrize("kind,vary,expected", [
    ("interval", False, "2:00"), ("interval", True, "1:30–2:00"), ("strides", False, "1:00"),
])
def test_one_rest_line_per_series(fit_module, kind, vary, expected):
    import llm_prompt
    from conftest import fit_generator
    laps = fit_module.parse_fit_file(fit_generator().build_workout(kind))["laps"]
    if vary:
        next(lap for lap in laps if lap["role"] == "recovery")["duration_sec"] = 90
    lines = llm_prompt._segment_lines(laps, None, "")
    assert [s.strip() for s in lines if "отдых" in s] == ["отдых между повторами: " + expected]


def test_fast_finish_excludes_drift_and_halves(storage_module, ai_coach_store_module, fake_bucket):
    import llm_prompt
    data = dict(DETAILS, laps=[dict(lap, role="work", step=int(lap["lap"] > 2))
                              for lap in DETAILS["laps"]])
    assert storage_module.compute_hr_drift(data) is not None
    assert storage_module.half_paces(data) is not None
    _seed_details(fake_bucket, 10, data)
    run = dict(id=10, date="2026-12-01", dist=4, details_available=True)
    put_json(fake_bucket, f"users/{SUB}/runs.json", [run])
    ctx = storage_module.build_llm_context(fake_bucket, SUB)
    focus = ai_coach_store_module.build_run_focus(fake_bucket, SUB, run, ctx)
    assert focus["hr_drift_pct"] is focus["half_paces"] is None
    assert ctx["last_runs"][0].get("_hr_drift_pct") is None
    text = llm_prompt.format_run_focus(focus) + llm_prompt.format_context_for_llm(ctx)
    assert text.count("работа:") == 2 and "лапы:" in text
    assert "HR-drift:" not in text and "Темп по половинам" not in text


def test_coach_review_data_list():
    import llm_prompt
    for item in ("отрезки", "цель повторов", "в помещении", "самочувствие (может быть не указано)"):
        assert item in llm_prompt._COACH_CORE


def test_review_week_dates():
    import compliance
    import llm_prompt
    weeks = [dict(start="14.12", wed="8 км легко"),
             dict(start="21.12", mon="ОФП", tue="10 км", wed="8 км", thu="6 км", sat="5 км", sun="16 км")]
    data = compliance.plan_compliance(weeks, [dict(date="2026-12-22", dist=10)], "2026-12-14")
    for idx, week in enumerate(data["weeks"]):
        week["idx"] = idx
    text = "\n".join(llm_prompt.format_compliance_block(data, "2026-12-22"))
    assert "пропущено: ср 16.12 «8 км легко»" in text
    assert text.count("пропущено") == 1 and "впереди тренировок: 4" in text
    assert "впереди тренировок: 4" in "\n".join(llm_prompt.format_compliance_block(data, "2026-12-23"))
    assert data["weeks"][1]["missed"] == 4


def test_edit_window_volume(ai_coach_store_module):
    import llm_prompt
    weeks = [dict(start="14.12", mon="10 км легко", tue="13 км: 3 км разм., 4×2 км",
                  thu="11 км: 7 легко + 4 км", sun="21 км Z2"),
             dict(start="21.12", mon="6–8 км", wed="ОФП", sun="16 км")]
    window = ai_coach_store_module.ai_plan_window(weeks, "2026-12-14", 0, today="2026-12-15")
    text = llm_prompt.format_plan_window(window)
    assert "объём 55 км" in text and "объём не меньше 22 км" in text


def test_run_block_says_when_max_hr_is_only_an_estimate(storage_module):
    assert "оценка по возрасту, не измерялся" in _block(storage_module, hr_max_estimated=True)


def test_run_block_distinguishes_a_rest_day_from_an_unknown_plan(storage_module):
    rest = _block(storage_module, planned={"week": 2, "day": "tue", "text": "", "phase": "peak"})
    assert "(неделя 2, Пик формы) тренировки не было" in rest
    unknown = _block(storage_module, planned=None)
    assert "неизвестно" in unknown and "тренировки не было" not in unknown


def test_run_block_without_details_admits_it(storage_module):
    text = _block(storage_module, laps=[], zones=[], half_paces=None, hr_drift_pct=None)
    assert "Детальных данных" in text and "только сводка" in text
    assert "Круги" not in text and "HR-drift" not in text


def test_run_block_caps_the_lap_table(storage_module):
    import llm_prompt
    laps = [dict(DETAILS["laps"][0], lap=i) for i in range(1, 61)]
    text = _block(storage_module, laps=laps)
    assert f"  {llm_prompt.FOCUS_LAPS_MAX}: " in text
    assert f"  {llm_prompt.FOCUS_LAPS_MAX + 1}: " not in text
    assert f"и ещё {60 - llm_prompt.FOCUS_LAPS_MAX}" in text


# ── разбор тренировки через HTTP ──────────────────────────────────────────────

def test_run_thread_is_named_after_the_run_and_keeps_it_in_focus(api, llm, patched_api, fake_bucket):
    run_id = _seed_reviewable_run(api, patched_api, fake_bucket)
    thread = _run_thread(api, run_id)
    assert (thread["kind"], thread["run_id"], thread["title"]) == ("run", run_id, RUN_TITLE)

    _say(api, thread["id"], "Разбери тренировку")
    _say(api, thread["id"], "А что с пульсом?")
    for call in llm["calls"]:                      # фокус держится весь разбор
        system = call["system"]
        assert FOCUS_MARKER in system
        assert "По плану в этот день (неделя 1, Развитие): «16 км легко»" in system
        assert "  4: 1 км, за 5:00, темп 5:00/км, пульс 158/166, каденс 176" in system
        assert "Темп по половинам (по кругам): 5:25 → 5:05/км" in system
        assert "HR-drift" in system


def test_run_can_be_attached_to_a_question_in_any_thread(api, llm, patched_api, fake_bucket):
    run_id = _seed_reviewable_run(api, patched_api, fake_bucket)
    thread = _new_thread(api)
    _say(api, thread["id"], "Общий вопрос")
    body, code, _ = api(FakeRequest("POST", f"/ai-coach/threads/{thread['id']}/messages",
                                    {"text": "Сравни с этой", "run_id": run_id}))
    assert code == 201
    question, answer = json.loads(body)["messages"]
    assert (question["run_id"], question["run_title"]) == (run_id, RUN_TITLE)
    assert answer["run_ids"] == [run_id]

    _say(api, thread["id"], "И ещё вопрос")
    assert [FOCUS_MARKER in call["system"] for call in llm["calls"]] == [False, True, True]


def _seed_garmin_run(storage_module, fake_bucket, run_id=601):
    """Пробежка из Garmin с моделью устройства; возвращает её id."""
    storage_module.save_run(fake_bucket, SUB,
                            {"id": run_id, "date": "2026-12-14", "dist": 14.2,
                             "type": "long", "time": "1:20:00", "pace": "5:38",
                             "hr": 148, "feel": "good", "notes": ""},
                            created_by="garmin", author="garmin",
                            origin={"source": "garmin", "garmin_activity_id": "7001",
                                    "device": "Forerunner 965"})
    return run_id


GARMIN_ATTRIBUTION = "Garmin Forerunner 965"


def test_question_keeps_the_garmin_attribution(api, llm, storage_module, fake_bucket):
    """Сценарий «Пробежка из Garmin прикреплена к вопросу ИИ-тренеру»
    (garmin-attribution-coach-runs, решение 2): у вопроса снимок подписи рядом
    с названием, у ручной пробежки поля нет; в контекст модели подпись не
    входит."""
    import garmin_store
    garmin_store.write_consent(fake_bucket, SUB, True, "2026-12-12", "athlete")
    run_id = _seed_garmin_run(storage_module, fake_bucket)
    api(FakeRequest("POST", "/", json_body={"id": 501, "date": "2026-12-13", "dist": 6.0,
                                            "type": "easy"}))
    thread = _new_thread(api)
    body, code, _ = api(FakeRequest("POST", f"/ai-coach/threads/{thread['id']}/messages",
                                    {"text": "Как темп?", "run_id": run_id}))
    assert code == 201
    question, answer = json.loads(body)["messages"]
    assert (question["run_id"], question["run_title"]) == (run_id, "Длительный 14.2 км · 2026-12-14")
    assert question["run_attribution"] == GARMIN_ATTRIBUTION

    body, code, _ = api(FakeRequest("POST", f"/ai-coach/threads/{thread['id']}/messages",
                                    {"text": "Сравни с моей", "run_id": 501}))
    manual_question = json.loads(body)["messages"][0]
    assert manual_question["run_id"] == 501 and "run_attribution" not in manual_question
    # подпись остаётся снимком вопроса и не попадает в контекст модели
    for call in llm["calls"]:
        assert "Forerunner 965" not in call["system"]
        assert FOCUS_MARKER in call["system"]


def test_run_thread_card_keeps_the_garmin_attribution(api, llm, storage_module, fake_bucket):
    """Решения 2 и 3 (garmin-attribution-coach-runs): карточка разбора,
    открытого у пробежки из Garmin, хранит подпись; список разборов и карточка
    её отдают, и подпись остаётся после скрытия пробежки. У разбора ручной
    пробежки и общего разбора поля нет."""
    import garmin_store
    garmin_store.write_consent(fake_bucket, SUB, True, "2026-12-12", "athlete")
    run_id = _seed_garmin_run(storage_module, fake_bucket)
    api(FakeRequest("POST", "/", json_body={"id": 501, "date": "2026-12-13", "dist": 6.0,
                                            "type": "easy"}))

    thread = _run_thread(api, run_id)
    assert thread["run_attribution"] == GARMIN_ATTRIBUTION
    _say(api, thread["id"])                          # пустой разбор в список не попадает
    listed = {t["id"]: t for t in _json(api(FakeRequest("GET", "/ai-coach/threads")))["threads"]}
    assert listed[thread["id"]]["run_attribution"] == GARMIN_ATTRIBUTION
    view = _json(api(FakeRequest("GET", f"/ai-coach/threads/{thread['id']}")))
    assert view["thread"]["run_attribution"] == GARMIN_ATTRIBUTION

    manual_thread = _run_thread(api, 501)
    assert "run_attribution" not in manual_thread
    general = _new_thread(api)
    assert "run_attribution" not in general

    # скрытие пробежки — логическое удаление, снимок в списке остаётся
    assert api(FakeRequest("DELETE", "/", args={"id": str(run_id)}))[1] == 200
    listed = {t["id"]: t for t in _json(api(FakeRequest("GET", "/ai-coach/threads")))["threads"]}
    assert listed[thread["id"]]["run_attribution"] == GARMIN_ATTRIBUTION


def test_general_question_carries_no_run_block(api, llm, patched_api, fake_bucket):
    _seed_reviewable_run(api, patched_api, fake_bucket)
    thread = _new_thread(api)
    _, answer = _json(_say(api, thread["id"]))["messages"]
    assert answer["run_ids"] == []
    assert FOCUS_MARKER not in llm["calls"][0]["system"]


def test_zones_reach_the_prompt_when_the_profile_gives_a_max_hr(api, llm, patched_api, fake_bucket):
    run_id = _seed_reviewable_run(api, patched_api, fake_bucket)
    assert api(FakeRequest("POST", "/profile", {"profile": {"hr_max": 190}}))[1] == 201
    thread = _run_thread(api, run_id)
    _say(api, thread["id"])
    assert "Время в пульсовых зонах (макс. пульс 190): " in llm["calls"][0]["system"]


def test_manual_zones_decide_the_time_in_zones(api, llm, patched_api, fake_bucket):
    """#56: сэмплы 100/120/140/160 уд/мин по 20 секунд. От HRmax 190 это
    Z1–Z4; по ручным границам всё, что ниже 150, — Z1."""
    run_id = _seed_reviewable_run(api, patched_api, fake_bucket)
    assert api(FakeRequest("POST", "/profile", {"profile": {
        "hr_max": 190, "hr_zones_custom": [90, 150, 165, 175, 185]}}))[1] == 201
    thread = _run_thread(api, run_id)
    _say(api, thread["id"])
    system = llm["calls"][0]["system"]
    assert ("Время в пульсовых зонах (границы заданы спортсменом): "
            "Z1 восстановление — 1 мин (75%); Z2 аэробная — 0.3 мин (25%)") in system
    assert "Пульсовые зоны (заданы спортсменом): Z1 90–150, Z2 150–165" in system


def test_run_block_does_not_cite_max_hr_for_manual_zones(storage_module):
    text = _block(storage_module, zones_manual=True)
    assert "(границы заданы спортсменом)" in text and "макс. пульс 190" not in text


def test_run_without_fit_details_is_reviewed_by_its_summary(api, llm):
    api(FakeRequest("POST", "/", json_body={"id": 7, "date": "2026-08-20", "dist": 8.0,
                                            "pace": "5:40"}))
    thread = _run_thread(api, 7)
    assert _say(api, thread["id"])[1] == 201
    system = llm["calls"][0]["system"]
    assert "Тренировка 2026-08-20" in system and "только сводка" in system


@pytest.mark.parametrize("run_id", [999, "abc", "", [], {"id": 1}])
def test_unknown_run_is_404_and_nothing_is_created(api, llm, fake_bucket, run_id):
    thread = _new_thread(api)
    before = _ai_objects(fake_bucket)
    assert api(FakeRequest("POST", "/ai-coach/threads", {"run_id": run_id}))[1] == 404
    body, code, _ = api(FakeRequest("POST", f"/ai-coach/threads/{thread['id']}/messages",
                                    {"text": "вопрос", "run_id": run_id}))
    assert code == 404 and "run not found" in body
    assert _ai_objects(fake_bucket) == before and llm["calls"] == []


def test_another_users_run_cannot_be_reviewed(api, llm, patched_api, fake_bucket):
    run_id = _seed_reviewable_run(api, patched_api, fake_bucket)
    assert api(FakeRequest("POST", "/ai-coach/threads", {"run_id": run_id}), **STRANGER)[1] == 404
    thread = _new_thread(api, **STRANGER)
    response = api(FakeRequest("POST", f"/ai-coach/threads/{thread['id']}/messages",
                               {"text": "чужая", "run_id": run_id}), **STRANGER)
    assert response[1] == 404 and llm["calls"] == []


def test_hidden_run_cannot_be_attached_and_drops_out_of_focus(api, llm, patched_api, fake_bucket):
    run_id = _seed_reviewable_run(api, patched_api, fake_bucket)
    thread = _run_thread(api, run_id)
    _say(api, thread["id"])
    assert api(FakeRequest("DELETE", "/", args={"id": str(run_id)}))[1] == 200

    assert api(FakeRequest("POST", "/ai-coach/threads", {"run_id": run_id}))[1] == 404
    body, code, _ = _say(api, thread["id"], "Что дальше?")
    assert code == 201                               # разбор продолжается без блока
    assert json.loads(body)["messages"][1]["run_ids"] == []
    assert FOCUS_MARKER not in llm["calls"][-1]["system"]


def test_planned_day_comes_from_the_runs_own_plan(api, llm, patched_api, fake_bucket):
    """Пробежка привязана к прежнему плану — текст дня берётся из него, а не
    из активного."""
    run_id = _seed_reviewable_run(api, patched_api, fake_bucket)
    other = patched_api.create_plan(fake_bucket, SUB, {"race_name": "Новый", "plan_start": "2026-08-17"})
    patched_api.save_plan_weeks(fake_bucket, SUB, other["id"],
                                [{"w": 1, "start": "17.08", "sun": "отдых"}], "seed")
    thread = _run_thread(api, run_id)
    _say(api, thread["id"])
    assert "«16 км легко»" in llm["calls"][0]["system"]


# ── Пробежки вне плана (#71) ──────────────────────────────────────────────────

def test_run_without_plan_is_not_compared_with_the_active_plan(api, llm, patched_api, fake_bucket):
    """Спортсмен явно сохранил пробежку «Без плана», хотя её дата в неделях
    активного плана: задачи дня из него в разборе нет, есть пометка «вне плана»."""
    _seed_reviewable_run(api, patched_api, fake_bucket)          # активный план 17.08–30.08
    api(FakeRequest("POST", "/", json_body={"id": 502, "date": "2026-08-23", "dist": 6.0,
                                            "plan_id": None}))
    thread = _run_thread(api, 502)
    _say(api, thread["id"])
    system = llm["calls"][0]["system"]
    assert "Пробежка вне плана: спортсмен не привязал её ни к одному плану" in system
    assert "«16 км легко»" not in system and "По плану в этот день" not in system


def test_run_block_marks_a_run_outside_any_plan(storage_module):
    text = _block(storage_module, planned=None, unplanned=True)
    assert "Пробежка вне плана" in text and "неизвестно" not in text
    # у пробежки с планом, но вне его дат, — по-прежнему «неизвестно»
    assert "неизвестно" in _block(storage_module, planned=None, unplanned=False)


def test_recent_runs_cover_all_plans_with_a_plan_mark(api, patched_api, fake_bucket):
    """После окончания активного плана пробежки сохраняются без плана — модель
    видит их среди последних, как и пробежки других планов, с пометкой плана."""
    spring = patched_api.create_plan(fake_bucket, SUB, {"race_name": "Весенний 10К",
                                                        "plan_start": "2026-04-06"})
    patched_api.save_plan_weeks(fake_bucket, SUB, spring["id"], [{"w": 1, "mon": "8 км"}], "seed")
    autumn = patched_api.create_plan(fake_bucket, SUB, {"race_name": "HM",
                                                        "plan_start": "2026-08-17"})
    patched_api.save_plan_weeks(fake_bucket, SUB, autumn["id"],
                                [{"w": 1, "mon": "10 км"}, {"w": 2, "mon": "12 км"}], "seed")
    for run_id, day in ((1, "2026-04-07"), (2, "2026-08-18"), (3, "2026-09-10")):
        assert api(FakeRequest("POST", "/", json_body={"id": run_id, "date": day,
                                                       "dist": 10.0}))[1] == 201

    prompt = _json(api(FakeRequest("GET", "/advise/preview")))["prompt"]
    recent = prompt[prompt.index("Последние 14 тренировок"):]
    assert "2026-09-10 лёгкий 10.0км [без плана]" in recent        # план закончился
    assert "2026-08-18 лёгкий 10.0км [текущий план]" in recent
    assert "2026-04-07 лёгкий 10.0км [план «Весенний 10К»]" in recent
    assert recent.index("2026-09-10") < recent.index("2026-08-18") < recent.index("2026-04-07")


def test_run_plan_mark(storage_module):
    index = {"active_plan_id": "now", "plans": [{"id": "now", "race_name": "HM"},
                                                {"id": "old", "race_date": "2026-05-10"}]}
    mark = storage_module.run_plan_mark
    assert mark(index, None, "now") == "без плана"
    assert mark(index, "now", "now") == "текущий план"
    assert mark(index, "old", "now") == "план «Забег 2026-05-10»"
    assert mark(index, "ghost", "now") == "другой план"


# ══ Фаза 3: правки плана кнопкой ═════════════════════════════════════════════

import datetime as dt

WINDOW_WEEKS = [
    {"w": 1, "start": "17.08", "type": "dev", "mon": "10 км", "wed": " 8 км ", "sun": "16 км"},
    {"w": 2, "start": "24.08", "type": "peak", "mon": "12 км", "wed": "6×800 м"},
    {"w": 3, "start": "31.08", "type": "taper", "mon": "8 км"},
]
WEDNESDAY = dt.date(2026, 8, 19)          # среда первой недели WINDOW_WEEKS


def _window(ai_coach_store_module, today=WEDNESDAY, weeks=WINDOW_WEEKS, week_idx=0, **kw):
    return ai_coach_store_module.ai_plan_window(weeks, "2026-08-17", week_idx, today=today, **kw)


def _change(week=2, day="wed", text="6 км легко", reason="разгрузка", **over):
    return {"week": week, "day": day, "text": text, "reason": reason, **over}


def _proposal(*changes, summary="Разгрузить вторую неделю"):
    return {"summary": summary, "changes": list(changes) or [_change()]}


# ── окно плана, открытое для правок ───────────────────────────────────────────

def test_plan_window_lists_weeks_days_and_what_already_passed(ai_coach_store_module):
    first, second, third = _window(ai_coach_store_module)
    assert (first["week"], first["current"], first["start"], first["end"]) == \
        (1, True, "2026-08-17", "2026-08-23")
    assert (second["week"], second["current"], second["phase"]) == (2, False, "peak")
    assert third["week"] == 3

    by_field = {d["field"]: d for d in first["days"]}
    assert [d["field"] for d in first["days"]] == ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
    assert by_field["wed"] == {"field": "wed", "date": "2026-08-19", "text": "8 км", "past": False}
    assert by_field["mon"]["past"] and by_field["tue"]["past"]      # сегодня — среда
    assert not by_field["sun"]["past"] and by_field["thu"]["text"] == ""
    assert not any(d["past"] for d in second["days"])


def test_plan_window_orders_days_by_date_for_a_sunday_first_row(ai_coach_store_module):
    weeks = [{"start": "16.08", "sun": "длительная", "mon": "отдых"}]
    (week,) = ai_coach_store_module.ai_plan_window(weeks, "2026-08-16", 0, today="2026-08-16")
    assert [d["field"] for d in week["days"]][0] == "sun"
    assert week["days"][0]["date"] == "2026-08-16"


def test_plan_window_gives_a_short_row_only_its_own_days(ai_coach_store_module):
    """Строка из одного дня: остальные даты принадлежат следующей, и
    предлагать на них правку в двух строках сразу нельзя."""
    weeks = [{"start": "04.10", "end": "04.10", "sun": "5 км"},
             {"start": "05.10", "end": "11.10", "tue": "33 мин"}]
    first, second = ai_coach_store_module.ai_plan_window(weeks, "2026-10-04", 0, today="2026-10-04")
    assert [(d["field"], d["date"]) for d in first["days"]] == [("sun", "2026-10-04")]
    assert (first["end"], second["start"]) == ("2026-10-04", "2026-10-05")
    dates = [d["date"] for week in (first, second) for d in week["days"]]
    assert len(dates) == len(set(dates)) == 8


def test_plan_window_is_capped_and_starts_at_the_current_week(ai_coach_store_module):
    weeks = [{"start": (dt.date(2026, 8, 17) + dt.timedelta(days=7 * i)).strftime("%d.%m.%Y")}
             for i in range(10)]
    window = ai_coach_store_module.ai_plan_window(weeks, "2026-08-17", 2, today="2026-09-01")
    assert [w["week"] for w in window] == [3, 4, 5, 6]


@pytest.mark.parametrize("weeks,plan_start,today", [
    ([], "2026-08-17", WEDNESDAY),                                  # плана нет
    ([{"mon": "10 км"}], None, WEDNESDAY),                          # план не датирован
    (WINDOW_WEEKS, "2026-08-17", dt.date(2026, 12, 1)),             # план закончился
])
def test_plan_window_is_empty_when_there_is_nothing_safe_to_edit(ai_coach_store_module, weeks,
                                                                 plan_start, today):
    idx = max(len(weeks) - 1, 0)
    assert ai_coach_store_module.ai_plan_window(weeks, plan_start, idx, today=today) == []


def test_plan_window_text_names_every_editable_cell(ai_coach_store_module):
    import llm_prompt
    text = llm_prompt.format_plan_window(_window(ai_coach_store_module))
    assert "Неделя 1 (текущая), 2026-08-17 – 2026-08-23, Развитие" in text
    assert "  mon (пн 2026-08-17): 10 км (прошёл, менять нельзя)" in text
    assert "  wed (ср 2026-08-19): 8 км" in text and "8 км (прошёл" not in text
    assert "  thu (чт 2026-08-20): —" in text
    assert "Неделя 2, 2026-08-24 – 2026-08-30, Пик формы" in text


def test_reply_format_offers_proposals_only_with_a_plan_window(storage_module):
    import llm_prompt
    with_plan = llm_prompt.coach_chat_instructions(with_proposals=True)
    without = llm_prompt.coach_chat_instructions(with_proposals=False)
    assert '"proposal"' in with_plan and "JSON" in with_plan
    assert "proposal" not in without and "JSON" in without


def test_instructions_carry_the_coaching_rules_with_either_format(storage_module):
    """Правила тренера не зависят от того, открыт ли план для правок."""
    import llm_prompt
    for with_proposals in (True, False):
        text = llm_prompt.coach_chat_instructions(with_proposals)
        for rule in ("по одному показателю", "не компенсируй дополнительной нагрузкой",
                     "не переспрашивай", "только если спортсмен сам о них написал",
                     "**Вывод**", "Раздел, которому нечего сказать, пропускай",
                     "недельная нагрузка по темпу (rTSS) и по пульсу (TRIMP)",
                     "с учётом фазы плана", "Выросла цена работы"):
            assert rule in text, rule


@pytest.mark.parametrize("with_proposals", [True, False])
def test_review_rules(with_proposals):
    import llm_prompt
    text = llm_prompt.coach_chat_instructions(with_proposals)
    for rule in ("выполнена ли задача дня", "по пульсу и усилию",
                 "«В допуске» в данных значит «выполнено»", "5 с/км", "3 удара", "10% по объёму",
                 "Проблему называй, только если она есть", "о росте нагрузки несколько недель подряд",
                 "обязательно назови его: сколько недель и на сколько, даже если главное в другом",
                 "Резко выросла нагрузка за 7 дней или выросла цена работы — тоже скажи",
                 "свяжи её с целью", "назови расхождение", "так ли было задумано",
                 "План, который остаётся прежним, не пересказывай", "не больше одного за ответ",
                 "в прошлых разборах или это есть в памяти", "не говорил — спроси один раз",
                 "пересмотри вывод", "Нового факта нет — перепроверь", "промежуточный вариант",
                 "Решает спортсмен", "Обычно до 1200 знаков"):
        assert rule in text, rule
    for rule in ("Сам предлагай правки только при явном риске", "вместе со вторым признаком",
                 "один признак — не повод для правок", "сначала спроси, правки не предлагай",
                 "сначала убирай интенсивность", "объём недели до и после правок"):
        assert (rule in text) == with_proposals, rule
    assert "для ближайших 3–7 дней" not in text and "пропущена ключевая тренировка" not in text


def test_review_instruction_boundaries():
    import llm_prompt
    assert len(llm_prompt.coach_chat_instructions(True)) <= 11300
    builder = llm_prompt.plan_builder_instructions()
    assert "не говорил — спроси один раз" in builder
    assert "Когда спортсмен не согласен" not in builder and "Обычно до 1200" not in builder


def test_data_block_orders_context_plan_window_and_chosen_runs(storage_module):
    import llm_prompt
    data = llm_prompt.coach_chat_data("КОНТЕКСТ", ["БЛОК-1", "БЛОК-2"], "ОКНО ПЛАНА")
    assert data.index("КОНТЕКСТ") < data.index("ОКНО ПЛАНА") < data.index(FOCUS_MARKER) \
        < data.index("БЛОК-1") < data.index("БЛОК-2")
    bare = llm_prompt.coach_chat_data("КОНТЕКСТ")
    assert FOCUS_MARKER not in bare and bare.endswith("КОНТЕКСТ")


# ── проверка предложения модели ───────────────────────────────────────────────

def test_valid_proposal_keeps_what_the_cell_held(ai_coach_store_module):
    cleaned = ai_coach_store_module.clean_proposal(_proposal(), _window(ai_coach_store_module))
    assert cleaned == {"summary": "Разгрузить вторую неделю", "changes": [
        {"week": 2, "day": "wed", "date": "2026-08-26", "old": "6×800 м",
         "text": "6 км легко", "reason": "разгрузка"}]}


@pytest.mark.parametrize("bad", [
    _change(week=9), _change(week=0), _change(week="2"), _change(week=True), _change(week=2.0),
    _change(day="funday"), _change(day=None), _change(day=["wed"]),
    _change(week=1, day="mon"),                  # понедельник первой недели уже прошёл
    _change(text="6×800 м"),                     # то же, что и так стоит в плане
    _change(text="  6×800   м "),                # то же после схлопывания пробелов
    _change(text=None), _change(text=42),
    "не правка", None, ["week", 2],
])
def test_bad_change_is_dropped_and_nothing_else_makes_no_proposal(ai_coach_store_module, bad):
    assert ai_coach_store_module.clean_proposal({"changes": [bad]}, _window(ai_coach_store_module)) is None


def test_bad_changes_do_not_take_the_good_ones_with_them(ai_coach_store_module):
    raw = _proposal(_change(week=9), _change(), _change(day="funday"), _change(week=3, day="mon", text=""))
    cleaned = ai_coach_store_module.clean_proposal(raw, _window(ai_coach_store_module))
    assert [(c["week"], c["day"], c["text"]) for c in cleaned["changes"]] == \
        [(2, "wed", "6 км легко"), (3, "mon", "")]           # пустой текст — день отдыха


@pytest.mark.parametrize("raw", [None, "текст", [], {}, {"changes": "нет"}, {"changes": []},
                                 {"summary": "без правок"}])
def test_malformed_proposal_is_no_proposal(ai_coach_store_module, raw):
    assert ai_coach_store_module.clean_proposal(raw, _window(ai_coach_store_module)) is None


def test_proposal_for_a_plan_without_a_window_is_dropped(ai_coach_store_module):
    assert ai_coach_store_module.clean_proposal(_proposal(), []) is None


def test_repeated_cell_keeps_the_last_change(ai_coach_store_module):
    raw = _proposal(_change(text="первый вариант"), _change(text="второй вариант"))
    (change,) = ai_coach_store_module.clean_proposal(raw, _window(ai_coach_store_module))["changes"]
    assert change["text"] == "второй вариант"


def test_changes_are_ordered_by_date_capped_and_trimmed(ai_coach_store_module):
    weeks = [{"start": (dt.date(2026, 8, 17) + dt.timedelta(days=7 * i)).strftime("%d.%m.%Y")}
             for i in range(4)]
    window = ai_coach_store_module.ai_plan_window(weeks, "2026-08-17", 0, today="2026-08-17")
    changes = [_change(week=w, day=d, text=f"тренировка {w}{d}" + " очень" * 80, reason=None)
               for w in (4, 3, 2, 1) for d in ("sun", "wed", "mon", "fri", "tue")]
    cleaned = ai_coach_store_module.clean_proposal({"summary": 7, "changes": changes}, window)

    assert cleaned["summary"] == "Корректировка плана"
    assert len(cleaned["changes"]) == ai_coach_store_module.AI_PROPOSAL_MAX_CHANGES
    dates = [c["date"] for c in cleaned["changes"]]
    assert dates == sorted(dates) and dates[0] == "2026-08-17"
    assert all(len(c["text"]) == ai_coach_store_module.AI_PROPOSAL_TEXT_MAX for c in cleaned["changes"])
    assert all(c["reason"] == "" for c in cleaned["changes"])


def test_history_reminds_the_model_what_it_proposed(ai_coach_store_module):
    cleaned = ai_coach_store_module.clean_proposal(_proposal(), _window(ai_coach_store_module))
    messages = [{"role": "athlete", "text": "Облегчи неделю"},
                {"role": "ai", "text": "Предлагаю так.",
                 "proposal": {**cleaned, "plan_id": "p1", "plan_version": 3}}]
    envelope = json.loads(ai_coach_store_module.ai_history(messages)[1]["content"])
    assert envelope == {"reply": "Предлагаю так.", "proposal": {
        "summary": "Разгрузить вторую неделю",
        "changes": [{"week": 2, "day": "wed", "text": "6 км легко", "reason": "разгрузка"}]}}


# ── предложение и его применение через HTTP ───────────────────────────────────
# Даты плана считаются от сегодняшнего дня: сервер сам решает, что уже
# прошло, и план из прошлого года правке бы не подлежал.

def _seed_current_plan(patched_api, fake_bucket, sub=SUB, name="HM"):
    """План из трёх недель, первая — текущая. Возвращает id плана."""
    today = dt.datetime.utcnow().date()
    monday = today - dt.timedelta(days=today.weekday())
    plan = patched_api.create_plan(fake_bucket, sub, {"race_name": name,
                                                      "plan_start": monday.isoformat()})
    patched_api.save_plan_weeks(fake_bucket, sub, plan["id"], [
        {"w": i + 1, "start": (monday + dt.timedelta(days=7 * i)).strftime("%d.%m.%Y"),
         "type": "dev", "mon": "10 км", "wed": "6×800 м", "sun": "16 км"}
        for i in range(3)], "seed", "runner@example.com")
    return plan["id"]


def _propose(api, llm, *changes, thread=None, text="Облегчи вторую неделю"):
    """Ход, на который модель отвечает предложением. Возвращает (thread, ответ ИИ)."""
    thread = thread or _new_thread(api)
    llm["replies"].append(_reply("Предлагаю разгрузить.", proposal=_proposal(*changes)))
    body, code, _ = _say(api, thread["id"], text)
    assert code == 201
    return thread, json.loads(body)["messages"][1]


def _apply(api, thread, message_id, **who):
    return api(FakeRequest("POST",
                           f"/ai-coach/threads/{thread['id']}/messages/{message_id}/apply"), **who)


def _plan_state(patched_api, fake_bucket, plan_id, sub=SUB):
    import storage
    manifest = storage.read_plan_manifest(fake_bucket, sub, plan_id)
    return manifest, storage.read_plan_weeks(fake_bucket, sub, plan_id)


def test_model_sees_the_editable_plan_and_the_proposal_format(api, llm, patched_api, fake_bucket):
    _seed_current_plan(patched_api, fake_bucket)
    thread = _new_thread(api)
    _say(api, thread["id"])
    system = llm["calls"][0]["system"]
    assert "=== План: что можно менять ===" in system
    assert "Неделя 2, " in system and "): 6×800 м" in system
    assert '"proposal"' in system


def test_without_a_plan_the_model_is_not_offered_proposals(api, llm):
    thread = _new_thread(api)
    llm["replies"].append(_reply("Плана нет.", proposal=_proposal()))
    _, answer = _json(_say(api, thread["id"]))["messages"]
    assert "proposal" not in llm["calls"][0]["system"]
    assert "proposal" not in answer and "proposal_state" not in answer


def test_proposal_is_stored_with_the_plan_version_it_refers_to(api, llm, patched_api, fake_bucket, ai_coach_store_module):
    plan_id = _seed_current_plan(patched_api, fake_bucket)
    thread, answer = _propose(api, llm)

    proposal = answer["proposal"]
    assert (proposal["plan_id"], proposal["plan_version"]) == (plan_id, 1)
    assert proposal["summary"] == "Разгрузить вторую неделю"
    (change,) = proposal["changes"]
    assert (change["week"], change["day"], change["old"], change["text"]) == \
        (2, "wed", "6×800 м", "6 км легко")
    assert answer["proposal_state"] == "open"

    # Состояние считается на чтении и в объект реплики не пишется.
    stored = ai_coach_store_module.read_ai_message(fake_bucket, SUB, thread["id"], answer["id"])
    assert stored["proposal"] == proposal and "proposal_state" not in stored
    # Сам план предложение не трогает.
    assert _plan_state(patched_api, fake_bucket, plan_id)[0]["current_version"] == 1


def test_unusable_proposal_does_not_cost_the_answer(api, llm, patched_api, fake_bucket):
    _seed_current_plan(patched_api, fake_bucket)
    thread, answer = _propose(api, llm, _change(week=40), _change(day="funday"))
    assert answer["text"] == "Предлагаю разгрузить."
    assert "proposal" not in answer and "proposal_state" not in answer


def test_apply_writes_a_new_plan_version_and_keeps_the_old_one(api, llm, patched_api, fake_bucket):
    plan_id = _seed_current_plan(patched_api, fake_bucket)
    thread, answer = _propose(api, llm, _change(), _change(week=3, day="sun", text="12 км легко"))
    old_path = _plan_state(patched_api, fake_bucket, plan_id)[0]["gcs_object_path"]
    old_object = fake_bucket._store[old_path]

    body, code, _ = _apply(api, thread, answer["id"])
    assert code == 201
    applied = json.loads(body)["applied"]
    assert (applied["plan_id"], applied["from_version"], applied["to_version"]) == (plan_id, 1, 2)
    assert applied["applied_by"] == "runner@example.com"

    manifest, weeks = _plan_state(patched_api, fake_bucket, plan_id)
    assert manifest["current_version"] == 2
    assert manifest["change_reason"] == "ИИ-тренер: Разгрузить вторую неделю"
    assert manifest["created_by"] == "runner@example.com"
    assert weeks[1]["wed"] == "6 км легко" and weeks[2]["sun"] == "12 км легко"
    # остальное — как было
    assert weeks[0] == {**weeks[0], "mon": "10 км", "wed": "6×800 м", "sun": "16 км"}
    assert weeks[1]["mon"] == "10 км" and weeks[1]["sun"] == "16 км"
    version = json.loads(fake_bucket._store[manifest["gcs_object_path"]])
    assert version["supersedes_version"] == 1
    assert fake_bucket._store[old_path] == old_object           # прежняя версия цела
    # в истории плана правка подписана ИИ-тренером (#60)
    assert manifest["author"] == version["author"] == {"role": "ai", "sub": SUB}


def test_coach_edit_makes_an_open_proposal_stale(api, llm, patched_api, fake_bucket):
    """Тренер (#60) правит план через ту же сверку версии: предложение ИИ,
    сделанное до его правки, применить уже нельзя."""
    plan_id = _seed_current_plan(patched_api, fake_bucket)
    thread, answer = _propose(api, llm)
    coach = {"sub": "c1", "email": "c1@example.com"}
    api(FakeRequest("GET", "/me"), **coach)
    api(FakeRequest("POST", "/admin/users/coach", {"sub": "c1", "is_coach": True}),
        sub="admin-sub", email="aabramov77@gmail.com")
    assert api(FakeRequest("POST", "/my/coach", {"coach_sub": "c1"}))[1] == 200
    weeks = _plan_state(patched_api, fake_bucket, plan_id)[1]
    body, code, _ = api(FakeRequest("POST", f"/coach/athletes/{SUB}/plans/{plan_id}/weeks",
                                    {"weeks": weeks, "base_version": 1}), **coach)
    assert code == 201, body

    body, code, _ = _apply(api, thread, answer["id"])
    assert code == 409 and json.loads(body) == {"error": "proposal_stale"}
    assert _plan_state(patched_api, fake_bucket, plan_id)[0]["author"]["role"] == "coach"


def test_applied_proposal_is_reported_and_cannot_be_applied_twice(api, llm, patched_api, fake_bucket):
    plan_id = _seed_current_plan(patched_api, fake_bucket)
    thread, answer = _propose(api, llm)
    assert _apply(api, thread, answer["id"])[1] == 201

    view = _json(api(FakeRequest("GET", f"/ai-coach/threads/{thread['id']}")))
    assert view["messages"][1]["proposal_state"] == "applied"

    body, code, _ = _apply(api, thread, answer["id"])
    assert code == 409 and json.loads(body) == {"error": "already_applied"}
    assert _plan_state(patched_api, fake_bucket, plan_id)[0]["current_version"] == 2


def test_proposal_goes_stale_when_the_plan_moves_on(api, llm, patched_api, fake_bucket):
    plan_id = _seed_current_plan(patched_api, fake_bucket)
    thread, answer = _propose(api, llm)
    _, weeks = _plan_state(patched_api, fake_bucket, plan_id)
    weeks[0]["fri"] = "5 км"                                     # спортсмен поправил план сам
    assert api(FakeRequest("POST", f"/plans/{plan_id}/weeks", {"weeks": weeks}))[1] == 201
    before = dict(fake_bucket._store)

    body, code, _ = _apply(api, thread, answer["id"])
    assert code == 409 and json.loads(body) == {"error": "proposal_stale"}
    manifest, after = _plan_state(patched_api, fake_bucket, plan_id)
    assert manifest["current_version"] == 2 and after[1]["wed"] == "6×800 м"
    assert {k: v for k, v in fake_bucket._store.items() if "/ai_coach/" in k or "/plans/" in k} == \
           {k: v for k, v in before.items() if "/ai_coach/" in k or "/plans/" in k}

    view = _json(api(FakeRequest("GET", f"/ai-coach/threads/{thread['id']}")))
    assert view["messages"][1]["proposal_state"] == "stale"


def test_proposal_goes_stale_when_another_plan_becomes_active(api, llm, patched_api, fake_bucket):
    first = _seed_current_plan(patched_api, fake_bucket)
    thread, answer = _propose(api, llm)
    _seed_current_plan(patched_api, fake_bucket, name="Другой")   # новый план становится активным

    assert json.loads(_apply(api, thread, answer["id"])[0]) == {"error": "proposal_stale"}
    assert _plan_state(patched_api, fake_bucket, first)[0]["current_version"] == 1


def test_applying_one_proposal_makes_the_earlier_one_stale(api, llm, patched_api, fake_bucket):
    _seed_current_plan(patched_api, fake_bucket)
    thread, first = _propose(api, llm)
    _, second = _propose(api, llm, _change(week=3, day="mon", text="отдых"), thread=thread)
    assert _apply(api, thread, second["id"])[1] == 201

    states = [m.get("proposal_state") for m in
              _json(api(FakeRequest("GET", f"/ai-coach/threads/{thread['id']}")))["messages"]]
    assert states == [None, "stale", None, "applied"]
    assert _apply(api, thread, first["id"])[1] == 409


def test_plan_rewritten_during_apply_is_not_overwritten(api, llm, patched_api, fake_bucket,
                                                        storage_module, ai_coach_store_module,
                                                        monkeypatch):
    """План переписали между сверкой версии и записью: storage отклоняет
    запись тем же предусловием, что и ручную правку (#51)."""
    plan_id = _seed_current_plan(patched_api, fake_bucket)
    thread, answer = _propose(api, llm)
    read_version = storage_module.read_plan_version
    # Сверку делает apply_ai_proposal (ai_coach_store, #103), а read_plan_version
    # живёт в storage: подмена — в оба модуля, как раньше в один.
    modules = (storage_module, ai_coach_store_module)

    def lose_the_race(bucket, path):
        for module in modules:                                                    # один раз
            monkeypatch.setattr(module, "read_plan_version", read_version)
        data = read_version(bucket, path)
        fri = [{**week, "fri": "5 км"} for week in data["weeks"]]
        storage_module.save_plan_weeks(bucket, SUB, plan_id, fri, "правка с телефона")
        return data
    for module in modules:
        monkeypatch.setattr(module, "read_plan_version", lose_the_race)

    body, code, _ = _apply(api, thread, answer["id"])
    assert code == 409 and json.loads(body) == {"error": "proposal_stale"}
    manifest, weeks = _plan_state(patched_api, fake_bucket, plan_id)
    assert manifest["current_version"] == 2 and manifest["change_reason"] == "правка с телефона"
    assert weeks[1]["fri"] == "5 км" and weeks[1]["wed"] == "6×800 м"
    assert not any("/applied/" in name for name in fake_bucket._store)


def test_two_applies_at_once_change_the_plan_once(api, llm, patched_api, fake_bucket,
                                                  storage_module, ai_coach_store_module,
                                                  monkeypatch):
    """Два «Применить» разом прошли все проверки (#35): план меняет один, второй
    получает proposal_stale, а не затирает версию первого своей копией."""
    plan_id = _seed_current_plan(patched_api, fake_bucket)
    thread, answer = _propose(api, llm)
    apply = ai_coach_store_module.apply_ai_proposal
    rival = []
    # первый get_blob — чтение манифеста плана при записи версии
    interleave(fake_bucket, monkeypatch,
               lambda: rival.append(apply(fake_bucket, SUB, thread["id"], answer["id"])))

    with pytest.raises(ai_coach_store_module.AICoachError, match="proposal_stale"):
        apply(fake_bucket, SUB, thread["id"], answer["id"])

    manifest, weeks = _plan_state(patched_api, fake_bucket, plan_id)
    assert rival[0]["to_version"] == manifest["current_version"] == 2
    assert weeks[1]["wed"] == "6 км легко"
    history = storage_module.read_plan_history(fake_bucket, SUB, plan_id)["versions"]
    assert [v["version"] for v in history] == [2, 1]


def test_proposal_goes_stale_once_its_day_has_passed(api, llm, patched_api, fake_bucket, ai_coach_store_module):
    plan_id = _seed_current_plan(patched_api, fake_bucket)
    thread, answer = _propose(api, llm)
    later = dt.datetime.utcnow().date() + dt.timedelta(days=30)

    with pytest.raises(ai_coach_store_module.AICoachError, match="proposal_stale"):
        ai_coach_store_module.apply_ai_proposal(fake_bucket, SUB, thread["id"], answer["id"], today=later)
    messages = ai_coach_store_module.mark_proposal_states(
        fake_bucket, SUB, thread["id"],
        ai_coach_store_module.read_ai_messages(fake_bucket, SUB, thread["id"]), today=later)
    assert messages[1]["proposal_state"] == "stale"
    assert _plan_state(patched_api, fake_bucket, plan_id)[0]["current_version"] == 1


def test_apply_refuses_what_is_not_a_proposal(api, llm, patched_api, fake_bucket):
    plan_id = _seed_current_plan(patched_api, fake_bucket)
    thread = _new_thread(api)
    question, answer = _json(_say(api, thread["id"]))["messages"]      # ответ без предложения

    for message_id in (question["id"], answer["id"]):
        body, code, _ = _apply(api, thread, message_id)
        assert code == 400 and json.loads(body) == {"error": "no_proposal"}
    assert _apply(api, thread, "20260101T000000000000-ai-deadbeef")[1] == 404
    assert _apply(api, thread, "nope")[1] == 404
    assert _apply(api, {"id": "20260101T000000000000-deadbeef"}, answer["id"])[1] == 404
    assert _plan_state(patched_api, fake_bucket, plan_id)[0]["current_version"] == 1


def test_another_user_cannot_apply_my_proposal(api, llm, patched_api, fake_bucket):
    plan_id = _seed_current_plan(patched_api, fake_bucket)
    _seed_current_plan(patched_api, fake_bucket, sub=OTHER)
    thread, answer = _propose(api, llm)
    assert _apply(api, thread, answer["id"], **STRANGER)[1] == 404
    assert _plan_state(patched_api, fake_bucket, plan_id)[0]["current_version"] == 1


def test_next_turn_sees_the_applied_plan_and_the_earlier_proposal(api, llm, patched_api, fake_bucket):
    _seed_current_plan(patched_api, fake_bucket)
    thread, answer = _propose(api, llm)
    _apply(api, thread, answer["id"])
    _say(api, thread["id"], "Спасибо, что дальше?")

    call = llm["calls"][-1]
    assert "): 6 км легко" in call["system"]                     # окно плана уже с правкой
    remembered = json.loads(call["history"][1]["content"])
    assert remembered["proposal"]["changes"][0]["text"] == "6 км легко"


# ── нагрузка в контексте (#66) ────────────────────────────────────────────────

def _axis(load, unknown=0, ratio=None, band=None, chronic=None):
    return {"load": load, "unknown": unknown, "chronic": chronic, "ratio": ratio, "band": band}


def _load_week(start, ext, int_, partial=False):
    return {"start": start, "end": start[:-2] + "07", "partial": partial, "runs": 3,
            "ext": ext, "int": int_, "easy": 160, "moderate": 24, "hard": 16, "cost": None}


def _load(**over):
    weeks = [_load_week(f"2026-09-{d:02d}", _axis(200 + d, ratio=1.0, band="ok"),
                        _axis(300 + d, ratio=1.0, band="ok")) for d in (1, 8, 15, 22, 29)]
    weeks.append(_load_week("2026-10-06", _axis(90), _axis(140), partial=True))
    load = {"internal": {"method": "banister"}, "external": {"method": "rtss"}, "pending": 0,
            "weeks": weeks,
            "rolling": {"start": "2026-10-01", "end": "2026-10-07", "runs": 4,
                        "ext": _axis(330, ratio=1.31, band="high", chronic=252),
                        "int": _axis(520, ratio=1.62, band="spike", chronic=321),
                        "easy": 160, "moderate": 24, "hard": 16,
                        "cost": {"dev_pct": 14, "band": "higher"}}}
    load.update(over)
    return load


def test_load_block_reaches_the_prompt_and_the_preview(api, patched_api, fake_bucket):
    assert api(FakeRequest("POST", "/profile", {"profile": {
        "hr_max": 190, "hr_rest": 50, "sex": "m", "threshold_pace_sec": "4:40"}}))[1] == 201
    api(FakeRequest("POST", "/", json_body={"id": 5, "date": "2026-08-16", "dist": 10.0,
                                            "time": "50:00", "pace": "5:00", "hr": 145}))
    prompt = _json(api(FakeRequest("GET", "/advise/preview")))["prompt"]
    assert ("Нагрузка (все пробежки; rTSS — по темпу с поправкой на уклон, 100 = час на "
            "пороге; TRIMP — по пульсу, метод Банистера):") in prompt
    assert prompt.index("Нагрузка (все пробежки") < prompt.index("Последние 14 тренировок")
    assert "Пороговый темп: 4:40/км (задан спортсменом)" in prompt


def test_load_block_states_lower_bounds_and_missing_history(storage_module):
    import llm_prompt
    weeks = _load()["weeks"]
    weeks[-2] = _load_week("2026-09-29", _axis(210, unknown=1), _axis(320, unknown=2))
    lines = llm_prompt.format_load_block(_load(weeks=weeks, pending=3))
    text = "\n".join(lines)
    assert ("  - 2026-09-29–2026-09-07: rTSS не меньше 210 (1 пробежка без данных не в счёт) — "
            "сравнивать не с чем: мало истории, TRIMP не меньше 320 (2 пробежки без данных "
            "не в счёт) — сравнивать не с чем: мало истории; лёгкая 80% / средняя 12% / "
            "высокая 8%") in lines
    assert "  - 2026-10-06–2026-10-07 (текущая, неполная): rTSS 90, TRIMP 140" in text
    assert ("  - последние 7 дней (2026-10-01–2026-10-07): rTSS 330 — ×1,31 к средней за 4 "
            "недели (выше обычного), TRIMP 520 — ×1,62 (резкий рост)") in text
    assert ("  - цена работы на лёгких и длительных за 7 дней: +14% к обычной "
            "(дороже обычного: пульс выше при той же работе)") in lines
    assert "по 3 пробежкам с файлом часов пока оценка по средним" in text
    assert "2026-09-01" not in text                          # только 4 полные недели и текущая
    assert len(lines) <= 10


@pytest.mark.parametrize("values,expected", [
    ([240, 262, 285, 310], "3 недели подряд: 240 → 262 → 285 → 310 (+29 %)"),
    ([270, 240, 262, 285], "2 недели подряд: 240 → 262 → 285 (+19 %)"),
    ([240, 262, 285, 210], None),
    ([180, 200, 210, 250], None),  # ровно 5 %
    ([240, 230, 220, 260], None),  # второй рост только на неполной неделе
    ([240, 262, None, 310], None),
    ([240, 262, 0, 310], None),
])
@pytest.mark.parametrize("external", [True, False])
def test_load_growth(values, expected, external):
    import llm_prompt
    load = _load()
    if not external:
        load["external"]["method"] = None
        load["rolling"]["ext"] = None
    for week, value in zip(load["weeks"], [190, *values, 500]):
        axis = _axis(value) if value is not None else None
        week["ext"] = axis if external else None
        week["int"] = _axis(300) if external else axis
    text = "\n".join(llm_prompt.format_load_block(load))
    if expected:
        label = "rTSS" if external else "TRIMP"
        assert f"{label} растёт {expected}" in text
        assert text.index("текущая, неполная") < text.index("растёт") < text.index("последние 7 дней")
        load["weeks"][-3]["ext" if external else "int"]["unknown"] = 1
        text = "\n".join(llm_prompt.format_load_block(load))
    assert "растёт" not in text


def test_load_block_says_which_axis_is_unavailable(storage_module):
    import llm_prompt
    no_pace = _load(external={"method": None})
    for week in no_pace["weeks"] + [no_pace["rolling"]]:
        week["ext"], week["cost"] = None, None
    text = "\n".join(llm_prompt.format_load_block(no_pace))
    assert "нагрузки по темпу нет: не задан пороговый темп и нет результатов забегов" in text
    assert "rTSS" not in text and "цена работы" not in text

    nothing = _load(external={"method": None}, internal={"method": None})
    assert llm_prompt.format_load_block(nothing) == [
        "Нагрузка: не считается — нет ни пульсовых зон, ни порогового темпа."]
    assert llm_prompt.format_load_block(None) == ["Нагрузка: посчитать не удалось."]


def test_old_context_without_load_prints_no_block(storage_module, fake_bucket):
    import llm_prompt
    ctx = storage_module.build_llm_context(fake_bucket, SUB)
    assert "Нагрузка:" in llm_prompt.format_context_for_llm(ctx)
    del ctx["load"]
    assert "Нагрузка" not in llm_prompt.format_context_for_llm(ctx)


def test_profile_block_prints_the_threshold_with_its_source(storage_module):
    import llm_prompt
    manual = {"threshold_pace_sec": 275, "threshold_source": "manual"}
    assert "Пороговый темп: 4:35/км (задан спортсменом)" in \
        llm_prompt.format_profile_block({}, manual, [])
    estimate = {"threshold_pace_sec": 277, "threshold_source": "races",
                "threshold_basis": {"dist_label": "10km", "time": "45:30",
                                    "date": "2026-09-14", "stale": False}}
    assert ("Пороговый темп: ~4:37/км (оценка по забегу 10 км за 45:30 от 2026-09-14)"
            in llm_prompt.format_profile_block({}, estimate, []))
    assert not [line for line in llm_prompt.format_profile_block({}, {}, [])
                if line.startswith("Пороговый темп")]


# ── Погода в контексте ИИ (#72) ───────────────────────────────────────────────

def _with_location(storage_module, fake_bucket):
    profile, _ = storage_module.clean_athlete_profile({
        "location": {"name": "Москва", "lat": 55.75, "lon": 37.62},
        "run_time": "07:30", "venues": ["manege"], "cold_sensitivity": "cold"})
    storage_module.write_athlete_version(fake_bucket, SUB, profile, "город")


def test_context_survives_a_weather_provider_failure(storage_module, fake_bucket):
    """Сеть в тестах выключена — как упавший Open-Meteo: ход ИИ не падает."""
    import llm_prompt
    _with_location(storage_module, fake_bucket)
    ctx = storage_module.build_llm_context(fake_bucket, SUB)
    assert ctx["weather"]["status"] == "unavailable"
    assert "Прогноз погоды" not in llm_prompt.format_context_for_llm(ctx)


def test_context_without_city_has_no_weather(storage_module, fake_bucket):
    assert storage_module.build_llm_context(fake_bucket, SUB)["weather"] is None


def test_weather_block_in_prompt_without_place(storage_module, fake_bucket, monkeypatch):
    import llm_prompt
    import weather
    from datetime import datetime, timedelta
    from test_weather import raw_forecast
    first = (datetime.utcnow() + timedelta(hours=3)).date() - timedelta(days=1)
    monkeypatch.setattr(weather, "_http_get", lambda url, params: raw_forecast(first=first))
    _with_location(storage_module, fake_bucket)
    text = llm_prompt.format_context_for_llm(storage_module.build_llm_context(fake_bucket, SUB))
    assert "Прогноз погоды (в 07:30, по месту бега):" in text
    assert "пасмурно, +10° (ощущается +10°), ветер 2 м/с" in text
    assert "Условия: кроме улицы — манеж; обычно бегает в 07:30; мёрзнет быстрее других" in text
    # город и координаты модели не нужны
    assert "Москва" not in text and "55.75" not in text and "37.62" not in text


def test_old_context_without_weather_prints_no_block(storage_module, fake_bucket):
    import llm_prompt
    ctx = storage_module.build_llm_context(fake_bucket, SUB)
    ctx.pop("weather")
    assert "Прогноз погоды" not in llm_prompt.format_context_for_llm(ctx)


def test_weather_block_shows_the_rule_advice():
    import llm_prompt
    day = {"date": "2026-11-10", "field": "tue", "workout": "6×800", "kind": "quality",
           "level": "hard", "why": "скользко",
           "venue": {"code": "manege", "label": "Манеж", "why": "скользко"},
           "weather": {"summary": "небольшой снег",
                       "at_run": {"t": -1, "feels": -5, "wind": 4, "precip_mm": 0.4}}}
    rest = {**day, "date": "2026-11-11", "field": "wed", "workout": "", "kind": "rest",
            "venue": None, "level": "danger", "why": "гроза"}
    lines = llm_prompt.format_weather_block({"status": "ok", "run_time": "08:00",
                                             "days": [day, rest]})
    assert lines[1] == ("  - вт 10.11: небольшой снег, −1° (ощущается −5°), ветер 4 м/с, "
                        "осадки 0.4 мм; в плане «6×800» → Манеж (скользко)")
    assert lines[2].endswith("; гроза")
    assert llm_prompt.format_weather_block({"status": "no_location", "days": []}) == []


# ── канал разбора и реплик (#43) ───────────────────────────────────────────────

def test_web_turn_writes_channel_into_thread_and_replies(api, llm, fake_bucket,
                                                         ai_coach_store_module):
    """Разбор и обе реплики хода с сайта несут channel: web (задача 1.2)."""
    thread = _new_thread(api)
    question, answer = _json(_say(api, thread["id"]))["messages"]
    assert question["channel"] == "web" and answer["channel"] == "web"

    view = _json(api(FakeRequest("GET", f"/ai-coach/threads/{thread['id']}")))
    assert view["thread"]["channel"] == "web"
    assert [m["channel"] for m in view["messages"]] == ["web", "web"]
    (listed,) = _json(api(FakeRequest("GET", "/ai-coach/threads")))["threads"]
    assert listed["channel"] == "web"
    assert ai_coach_store_module.read_ai_thread(fake_bucket, SUB, thread["id"])["channel"] == "web"


def test_thread_and_replies_from_before_channels_are_served_as_web(
        ai_coach_store_module, fake_bucket):
    """Разборы и реплики до #43 канала не хранят — отдаются как пришедшие
    с сайта, сама запись при этом не переписывается."""
    thread = ai_coach_store_module.create_ai_thread(fake_bucket, SUB, "старый")
    ai_coach_store_module.append_ai_message(fake_bucket, SUB, thread["id"],
                                             "athlete", "вопрос")
    old_card = {k: v for k, v in thread.items() if k != "channel"}
    put_json(fake_bucket, ai_coach_store_module.p_ai_thread(SUB, thread["id"]), old_card)

    assert ai_coach_store_module.read_ai_thread(fake_bucket, SUB, thread["id"])["channel"] == "web"
    (listed,) = ai_coach_store_module.list_ai_threads(fake_bucket, SUB)
    assert listed["channel"] == "web"
    (message,) = ai_coach_store_module.read_ai_messages(fake_bucket, SUB, thread["id"])
    assert message["channel"] == "web"
    # хранилище не переписано: канала в объектах по-прежнему нет
    stored = json.loads(fake_bucket._store[ai_coach_store_module.p_ai_thread(SUB, thread["id"])])
    assert "channel" not in stored
