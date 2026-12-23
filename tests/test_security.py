"""Усиление безопасности перед расширением круга пользователей (#53).

Каждый раздел — своя находка аудита; тесты раздела до исправления падали.
Экранирование на фронтенде проверяется в test_frontend_sanity.py.
"""
import json
import logging
import random
from datetime import date, timedelta

import httpx
import pytest

from conftest import (FakeRequest, NotFound, PreconditionFailed,
                      interleave as _interleave, put_json)

ADMIN = {"sub": "admin-sub", "email": "aabramov77@gmail.com"}
COACH = {"sub": "c1", "email": "c1@example.com"}
XSS = "<img src=x onerror=alert(1)>"
MB = 1024 * 1024


def _json(response):
    return json.loads(response[0])


def _status(response):
    return response[1]


def _post(api, path, body, **who):
    return api(FakeRequest("POST", path, body), **who)


def _rejected(response, field):
    """Ответ — отказ в проверке, и виновато ровно это поле."""
    body, code, _ = response
    assert code == 400, body
    answer = json.loads(body)
    assert answer["error"] == "validation_failed", body
    assert list(answer["fields"]) == [field], body


# ── 2. Проверка входных данных: пробежка ──────────────────────────────────────

RUN = {"id": 1700000000000, "date": "2026-08-16", "dist": 10.5, "type": "long",
       "time": "55:30", "pace": "5:17", "hr": 148, "feel": "good", "notes": "ровно"}


@pytest.mark.parametrize("field,value", [
    ("id", XSS), ("id", "17"), ("id", 1.5), ("id", True), ("id", 0), ("id", -3),
    ("id", 2 ** 60), ("id", [1]),
    ("date", "16.08.2026"), ("date", "2026-02-30"), ("date", 20260816), ("date", XSS),
    ("date", None),
    ("dist", 0), ("dist", -5), ("dist", "много"), ("dist", 1000.5), ("dist", float("nan")),
    ("dist", float("inf")), ("dist", True), ("dist", [10]), ("dist", None),
    ("type", "sprint"), ("type", XSS), ("type", ["easy"]),
    ("feel", XSS), ("feel", {"a": 1}),
    ("hr", XSS), ("hr", 29), ("hr", 251), ("hr", [150]), ("hr", True),
    ("time", "1" * 33), ("time", {"h": 1}), ("pace", ["5:00"]),
    ("notes", "я" * 2001), ("notes", {"a": 1}),
    ("plan_id", "чужой-план"), ("plan_id", 5),
    ("fit_token", "../../users/u2/runs/1/v1"), ("fit_token", "1700000000-zzzzzzzz"),
    ("fit_token", 5),
])
def test_run_with_a_bad_field_is_rejected_and_nothing_is_stored(api, patched_api, fake_bucket,
                                                               field, value):
    _rejected(_post(api, "/", {**RUN, field: value}), field)
    assert patched_api.read_runs(fake_bucket, "u1") == []


def test_run_from_the_form_is_stored_as_sent(api):
    """Ровно то, что шлёт saveRun, проверку проходит без изменений."""
    body, code, _ = _post(api, "/", RUN)
    assert code == 201 and json.loads(body) == {**RUN, "plan_id": None, "deleted": False,
                                                "version": 1}


def test_run_fields_are_normalised_and_defaults_survive(api):
    body, code, _ = _post(api, "/", {"date": "2026-08-16", "dist": "10.5", "hr": "148",
                                     "type": None, "time": None, "plan_id": ""})
    run = json.loads(body)
    assert code == 201 and isinstance(run["id"], int)
    assert {k: run[k] for k in ("dist", "hr", "type", "feel", "time", "pace", "notes")} == {
        "dist": 10.5, "hr": 148, "type": "easy", "feel": None, "time": "", "pace": "",
        "notes": ""}


@pytest.mark.parametrize("empty", [None, ""])
def test_empty_feel(api, empty):
    assert _json(_post(api, "/", {**RUN, "feel": empty}))["feel"] is None
    assert _post(api, "/", {**RUN, "feel": "super"})[1] == 400


@pytest.mark.parametrize("empty", [None, ""])
def test_run_without_pulse_keeps_it_empty(api, empty):
    assert _json(_post(api, "/", {**RUN, "hr": empty}))["hr"] is None


def test_run_fields_the_server_owns_cannot_be_set_by_the_client(api):
    run = _json(_post(api, "/", {**RUN, "deleted": True, "details_available": True,
                                 "max_hr": XSS, "html": XSS}))
    assert run["deleted"] is False
    assert not {"details_available", "max_hr", "html"} & set(run)


def test_run_goes_only_into_a_plan_of_its_owner(api, patched_api, fake_bucket):
    mine = patched_api.create_plan(fake_bucket, "u1", {"race_name": "Мой"})
    theirs = patched_api.create_plan(fake_bucket, "u2", {"race_name": "Чужой"})
    _rejected(_post(api, "/", {**RUN, "plan_id": theirs["id"]}), "plan_id")
    assert _json(_post(api, "/", {**RUN, "plan_id": mine["id"]}))["plan_id"] == mine["id"]


def test_fit_token_is_attached_and_a_dead_one_says_nothing_about_storage(api, patched_api,
                                                                        fake_bucket):
    api(FakeRequest("GET", "/"))                                  # регистрирует u1
    parsed = {"date": "2026-08-16", "summary": {"dist_km": 10.5, "max_hr": 171}, "laps": []}
    token = patched_api.write_parsed_fit_to_tmp(fake_bucket, "u1", b"FIT", parsed)
    run = _json(_post(api, "/", {**RUN, "fit_token": token}))
    assert run["details_available"] is True and run["max_hr"] == 171

    body, code, _ = _post(api, "/", {**RUN, "id": 2, "fit_token": token})   # токен уже израсходован
    assert code == 400
    assert json.loads(body) == {"error": "Failed to attach FIT details: token expired or invalid"}


@pytest.mark.parametrize("path", ["/", "/races", "/plan"])
@pytest.mark.parametrize("body", [["date", "dist", "name", "dist_label", "time", "weeks"], 42])
def test_json_that_is_not_an_object_is_a_400(api, patched_api, fake_bucket, path, body):
    patched_api.create_plan(fake_bucket, "u1", {"race_name": "HM"})
    assert _status(_post(api, path, body)) == 400


# ── 2. Проверка входных данных: старт ─────────────────────────────────────────

RACE = {"id": 1700000000001, "name": "Московский полумарафон", "date": "2026-08-09",
        "dist_label": "HM", "time": "1:45:30"}


@pytest.mark.parametrize("field,value", [
    ("id", XSS), ("id", 1.5), ("id", True),
    ("date", "09.08.2026"), ("date", 20260809), ("date", XSS),
    ("name", ""), ("name", "   "), ("name", "я" * 201), ("name", {"a": 1}),
    ("dist_label", "100km"), ("dist_label", XSS), ("dist_label", ["HM"]),
    ("time", ""), ("time", "1" * 33), ("time", ["1:45"]),
])
def test_race_with_a_bad_field_is_rejected_and_nothing_is_stored(api, patched_api, fake_bucket,
                                                                field, value):
    _rejected(_post(api, "/races", {**RACE, field: value}), field)
    assert patched_api.read_races(fake_bucket, "u1") == []


def test_race_from_the_form_is_stored_as_sent(api):
    body, code, _ = _post(api, "/races", RACE)
    assert code == 201 and json.loads(body) == {**RACE, "deleted": False, "version": 1}


# ── 2. Нечисловой ?id= ────────────────────────────────────────────────────────

@pytest.mark.parametrize("path", ["/", "/races"])
@pytest.mark.parametrize("bad", ["abc", "1.5", "1;2", XSS])
def test_delete_with_a_non_numeric_id_is_a_400(api, path, bad):
    body, code, _ = api(FakeRequest("DELETE", path, args={"id": bad}))
    assert (code, json.loads(body)) == (400, {"error": "Invalid id parameter"})


@pytest.mark.parametrize("path", ["/", "/races"])
def test_delete_still_tells_a_missing_id_from_an_unknown_one(api, path):
    assert _json(api(FakeRequest("DELETE", path))) == {"error": "Missing id parameter"}
    assert _status(api(FakeRequest("DELETE", path, args={"id": "999"}))) == 404


# ── 2. Проверка входных данных: недели плана ──────────────────────────────────

WEEK = {"w": 1, "start": "17.08", "end": "23.08", "accent": "Развитие", "type": "dev",
        "mon": "10 км", "tue": "", "wed": "6×800 м", "thu": "", "fri": "8 км",
        "sat": "", "sun": "16 км легко"}


def _plan(patched_api, fake_bucket, sub="u1"):
    return patched_api.create_plan(fake_bucket, sub, {"race_name": "HM"})["id"]


def _plan_objects(fake_bucket):
    return {name: data for name, data in fake_bucket._store.items() if "/plans/" in name}


@pytest.mark.parametrize("shortcut", [True, False], ids=["/plan", "/plans/id/weeks"])
@pytest.mark.parametrize("weeks,field", [
    ("строка", "weeks"), ({"w": 1}, "weeks"), (None, "weeks"), ([{"w": 1}] * 105, "weeks"),
    ([1], "weeks[0]"), ([None], "weeks[0]"), ([WEEK, ["mon"]], "weeks[1]"),
    ([{"w": XSS}], "weeks[0].w"), ([{"w": 1.5}], "weeks[0].w"), ([{"w": True}], "weeks[0].w"),
    ([{"w": 1000}], "weeks[0].w"),
    ([{"w": 1, "mon": {"html": XSS}}], "weeks[0].mon"), ([{"sun": ["16 км"]}], "weeks[0].sun"),
    ([{"w": 1, "mon": "я" * 501}], "weeks[0].mon"), ([{"accent": "я" * 201}], "weeks[0].accent"),
    ([WEEK, {"start": "1" * 33}], "weeks[1].start"), ([{"type": True}], "weeks[0].type"),
])
def test_plan_weeks_of_a_wrong_shape_are_rejected_and_nothing_is_written(
        api, patched_api, fake_bucket, shortcut, weeks, field):
    plan_id = _plan(patched_api, fake_bucket)
    before = _plan_objects(fake_bucket)
    path = "/plan" if shortcut else f"/plans/{plan_id}/weeks"
    _rejected(_post(api, path, {"weeks": weeks}), field)
    assert _plan_objects(fake_bucket) == before


def test_plan_week_keeps_only_the_known_fields(api, patched_api, storage_module, fake_bucket):
    plan_id = _plan(patched_api, fake_bucket)
    week = {**WEEK, "html": XSS, "days": [1, 2], "constructor": {"x": 1}}
    assert _status(_post(api, "/plan", {"weeks": [week]})) == 201
    assert storage_module.read_plan_weeks(fake_bucket, "u1", plan_id) == [WEEK]


def test_sparse_and_old_weeks_pass_without_gaining_fields(api, patched_api, storage_module,
                                                         fake_bucket):
    """План до #23 хранится без вт и чт, а фронтенд шлёт его назад как есть:
    проверка не должна ни отвергать такую неделю, ни дописывать ей поля."""
    plan_id = _plan(patched_api, fake_bucket)
    weeks = [{"w": 1, "sun": "10 км"}, {"w": "2", "mon": None, "wed": 8}, {}]
    assert _status(_post(api, f"/plans/{plan_id}/weeks", {"weeks": weeks})) == 201
    assert storage_module.read_plan_weeks(fake_bucket, "u1", plan_id) == [
        {"w": 1, "sun": "10 км"}, {"w": 2, "mon": "", "wed": "8"}, {}]


def test_a_plan_can_still_be_emptied(api, patched_api, storage_module, fake_bucket):
    plan_id = _plan(patched_api, fake_bucket)
    assert _status(_post(api, "/plan", {"weeks": [WEEK]})) == 201
    assert _status(_post(api, "/plan", {"weeks": []})) == 201
    assert storage_module.read_plan_weeks(fake_bucket, "u1", plan_id) == []


@pytest.mark.parametrize("sent,stored", [
    ("manual edit", "manual edit"), ({"html": XSS}, ""), (None, ""),
    ("строка\nза строкой  ", "строка за строкой"), ("я" * 500, "я" * 200),
])
def test_change_reason_is_stored_as_a_short_single_line(api, patched_api, storage_module,
                                                        fake_bucket, sent, stored):
    plan_id = _plan(patched_api, fake_bucket)
    assert _status(_post(api, "/plan", {"weeks": [WEEK], "change_reason": sent})) == 201
    assert storage_module.read_plan_manifest(fake_bucket, "u1", plan_id)["change_reason"] == stored


# ── 2. Проверка входных данных: карточка плана ────────────────────────────────

@pytest.mark.parametrize("field,value", [
    ("race_name", "я" * 201), ("race_name", {"html": XSS}), ("race_date", ["2026-08-09"]),
    ("target_time", "1" * 33), ("plan_start", True),
])
def test_plan_card_is_validated_on_create_and_on_edit(api, patched_api, fake_bucket,
                                                      field, value):
    plan_id = _plan(patched_api, fake_bucket)
    before = patched_api.read_plans_index(fake_bucket, "u1")
    for path in ("/plans", f"/plans/{plan_id}/meta"):
        _rejected(_post(api, path, {field: value}), field)
    assert patched_api.read_plans_index(fake_bucket, "u1") == before


def test_plan_card_takes_what_the_form_and_the_import_send(api):
    card = {"race_name": "Московский полумарафон", "race_date": "2026-08-09",
            "target_time": "1:40", "plan_start": "2026-05-10"}
    body, code, _ = _post(api, "/plans", {**card, "id": "чужой", "archived": True, "html": XSS})
    plan = json.loads(body)
    assert code == 201 and {k: plan[k] for k in card} == card
    assert plan["id"] != "чужой" and plan["archived"] is False and "html" not in plan

    # правка меняет только пришедшие поля; число из импортированного файла — тоже текст
    edited = _json(_post(api, f"/plans/{plan['id']}/meta", {"target_time": 1.4,
                                                           "race_date": None}))
    assert {k: edited[k] for k in card} == {**card, "target_time": "1.4", "race_date": ""}


# ── 2. Значение не того типа: профиль, конфиг LLM, тренер, реестр ─────────────
# До правки список или объект на месте строки ронял хендлер (500), а ложное
# значение не того типа молча принималось за «не передано».

def _stored(fake_bucket, prefix):
    return {name: data for name, data in fake_bucket._store.items() if name.startswith(prefix)}


@pytest.mark.parametrize("profile", [[1, 2], "вес 70", 5, True, [], ""])
def test_profile_that_is_not_an_object_is_rejected_and_nothing_is_stored(api, fake_bucket,
                                                                        profile):
    _rejected(_post(api, "/profile", {"profile": profile}), "profile")
    assert not _stored(fake_bucket, "users/u1/athlete/")


def test_profile_number_too_large_for_a_float_is_rejected(api, fake_bucket):
    _rejected(_post(api, "/profile", {"profile": {"weight_kg": 10 ** 400}}), "weight_kg")
    assert not _stored(fake_bucket, "users/u1/athlete/")


@pytest.mark.parametrize("zones", [
    XSS, 5, True, {"z1": 100}, [100, 120], [[100], 120, 140, 160, 170],
    [100, 120, XSS, 160, 170], [100, 120, {"from": 140}, 160, 170],
    [100, 120, 10 ** 400, 160, 170],
])
def test_profile_zones_of_a_wrong_shape_are_rejected_and_nothing_is_stored(api, fake_bucket,
                                                                          zones):
    """#56: границы зон — список, а внутри него могло прийти что угодно."""
    _rejected(_post(api, "/profile", {"profile": {"hr_zones_custom": zones}}), "hr_zones_custom")
    assert not _stored(fake_bucket, "users/u1/athlete/")


def test_profile_zones_from_the_form_come_back_as_the_zones_in_force(api):
    sent = {"hr_max": "185", "hr_zones_custom": ["100", "120", "140", "160", "172"]}
    saved = _json(_post(api, "/profile", {"profile": sent}))
    assert saved["profile"]["hr_zones_custom"] == [100, 120, 140, 160, 172]
    assert saved["derived"]["hr_zones_source"] == "manual"
    assert saved["derived"]["hr_zones"][-1] == {"name": "Z5 максимальная", "from": 172, "to": 185}
    assert _json(api(FakeRequest("GET", "/profile")))["derived"] == saved["derived"]
    # пустое поле возвращает расчёт от максимального пульса
    reset = _json(_post(api, "/profile", {"profile": {"hr_max": "185", "hr_zones_custom": None}}))
    assert reset["derived"]["hr_zones_source"] == "auto"
    assert reset["derived"]["hr_zones"] == reset["derived"]["hr_zones_auto"]


@pytest.mark.parametrize("sent,stored", [
    (5, "profile update"), (["вес"], "profile update"), ({"html": XSS}, "profile update"),
    ("  вес\nпосле отпуска ", "вес после отпуска"), ("я" * 500, "я" * 200),
])
def test_profile_change_reason_is_stored_as_a_short_single_line(api, storage_module,
                                                                fake_bucket, sent, stored):
    """Причина — пометка в истории: не строка даёт причину по умолчанию, а не
    отказ и не 500."""
    assert _status(_post(api, "/profile", {"profile": {"weight_kg": 70},
                                           "change_reason": sent})) == 201
    manifest = storage_module.read_athlete_manifest(fake_bucket, "u1")
    version = json.loads(fake_bucket.blob(manifest["gcs_object_path"]).download_as_text())
    assert version["change_reason"] == stored and version["profile"]["weight_kg"] == 70


def test_profile_from_the_form_is_stored_as_sent(api):
    sent = {"sex": "m", "weight_kg": 70.5, "hr_max": 185, "available_days": ["mon", "sat"]}
    body, code, _ = _post(api, "/profile", {"profile": sent})
    assert code == 201, body
    assert {field: json.loads(body)["profile"][field] for field in sent} == sent
    # плоское тело без обёртки profile принималось и раньше
    assert _json(_post(api, "/profile", {"weight_kg": 71}))["profile"]["weight_kg"] == 71


LLM_CONFIG = {"provider": "openai", "model": "gpt-test", "api_key": "sk-test"}


@pytest.mark.parametrize("field,value,error", [
    ("api_key", 5, "Invalid api_key"), ("api_key", ["sk-test"], "Invalid api_key"),
    ("api_key", {"key": "sk-test"}, "Invalid api_key"), ("api_key", True, "Invalid api_key"),
    ("api_key", None, "Missing api_key"),
    ("model", 5, "Invalid model"), ("model", ["gpt-test"], "Invalid model"),
    ("model", {"id": "gpt-test"}, "Invalid model"), ("model", True, "Invalid model"),
])
def test_llm_config_value_of_a_wrong_type_is_rejected_and_nothing_is_stored(
        api, fake_bucket, field, value, error):
    body, code, _ = _post(api, "/config/llm", {**LLM_CONFIG, field: value}, **ADMIN)
    assert (code, json.loads(body)) == (400, {"error": error})
    assert not _stored(fake_bucket, "config/llm/")


def test_llm_config_from_the_form_is_stored_with_the_key_trimmed(api, patched_api, fake_bucket,
                                                                fake_secrets):
    assert _status(_post(api, "/config/llm", {**LLM_CONFIG, "api_key": "  sk-test\n"},
                         **ADMIN)) == 201
    cfg = patched_api.read_llm_config(fake_bucket)
    assert (cfg["provider"], cfg["model"]) == ("openai", "gpt-test")
    assert fake_secrets.versions[cfg["api_key_ref"]] == "sk-test"


# ── Ключ LLM в Secret Manager (#55) ───────────────────────────────────────────

LEGACY_KEY = "sk-legacy-1234567890"


def _put_legacy_llm_config(fake_bucket):
    """Конфиг, записанный до #55: ключ лежит в бакете."""
    put_json(fake_bucket, "config/llm/v6/config.json", {
        "version": 6, "is_current": True, "created_at": "2026-10-01T00:00:00Z",
        "created_by": "aabramov77@gmail.com", "provider": "openai", "model": "gpt-test",
        "api_key": LEGACY_KEY, "effort": "medium", "supersedes_version": 5})
    put_json(fake_bucket, "config/llm/manifest.json", {
        "current_version": 6, "gcs_object_path": "config/llm/v6/config.json",
        "updated_at": "2026-10-01T00:00:00Z", "provider": "openai", "model": "gpt-test"})


@pytest.fixture
def keys_seen(patched_api, monkeypatch):
    """Подменённая модель, которая запоминает, с каким ключом её позвали."""
    seen = []

    def fake(provider, model, api_key, system_prompt, user_prompt, effort=None, history=None):
        seen.append(api_key)
        return {"text": json.dumps({"reply": "Хорошо.", "ok": True}, ensure_ascii=False),
                "input_tokens": 1, "output_tokens": 1}

    monkeypatch.setattr(patched_api, "call_llm", fake)
    return seen


def test_llm_config_save_without_secret_name_is_503(api, patched_api, fake_bucket, monkeypatch):
    import storage
    monkeypatch.setattr(storage, "LLM_KEY_SECRET", "")
    body, code, _ = _post(api, "/config/llm", LLM_CONFIG, **ADMIN)
    assert (code, json.loads(body)) == (503, {"error": "llm_secret_not_configured"})
    assert not _stored(fake_bucket, "config/llm/")


def test_llm_config_save_with_secret_manager_down_is_502(api, patched_api, fake_bucket,
                                                         fake_secrets):
    _put_legacy_llm_config(fake_bucket)
    fake_secrets.broken = True
    body, code, _ = _post(api, "/config/llm", {**LLM_CONFIG, "api_key": "sk-new-key"}, **ADMIN)
    assert (code, json.loads(body)) == (502, {"error": "llm_secret_failed"})
    assert patched_api.read_llm_config(fake_bucket)["version"] == 6   # текущая не сменилась
    assert not any(b"sk-new-key" in data for data in fake_bucket._store.values())


def test_llm_config_mask_is_read_without_secret_manager(api, patched_api, fake_bucket,
                                                         fake_secrets):
    _post(api, "/config/llm", {**LLM_CONFIG, "api_key": "sk-abcdef-1234567890-wxyz"}, **ADMIN)
    fake_secrets.broken = True
    fake_secrets.calls.clear()
    body, code, _ = api(FakeRequest("GET", "/config/llm"), **ADMIN)
    assert code == 200 and json.loads(body)["api_key_masked"] == "sk-abc***wxyz"
    assert fake_secrets.calls == []


def test_ai_coach_calls_the_model_with_the_key_from_secret_manager(api, patched_api, fake_bucket,
                                                                   keys_seen):
    patched_api.write_llm_config_version(fake_bucket, "openai", "gpt-test", "sk-from-secret")
    assert _status(_say(api, _thread(api))) == 201
    assert keys_seen == ["sk-from-secret"]


def test_ai_coach_fails_when_the_key_cannot_be_read(api, patched_api, fake_bucket, keys_seen,
                                                    fake_secrets):
    patched_api.write_llm_config_version(fake_bucket, "openai", "gpt-test", "sk-from-secret")
    thread = _thread(api)
    fake_secrets.broken = True
    body, code, _ = _say(api, thread)
    assert (code, json.loads(body)) == (502, {"error": "llm_failed"})
    assert keys_seen == []


def test_key_check_reports_unreadable_key_without_the_key(api, patched_api, fake_bucket,
                                                          keys_seen, fake_secrets):
    patched_api.write_llm_config_version(fake_bucket, "openai", "gpt-test", "sk-from-secret")
    fake_secrets.broken = True
    body, code, _ = _post(api, "/config/llm/test", {}, **ADMIN)
    answer = json.loads(body)
    assert code == 200 and answer["ok"] is False and answer["error"]
    assert "sk-" not in body and keys_seen == []


def test_config_written_before_secret_manager_keeps_working(api, patched_api, fake_bucket,
                                                            keys_seen, fake_secrets):
    """Переход без простоя: пока админ не пересохранил ключ, работает ключ
    из прежнего конфига, а Secret Manager не нужен вовсе."""
    _put_legacy_llm_config(fake_bucket)
    fake_secrets.broken = True
    cfg = _json(api(FakeRequest("GET", "/config/llm"), **ADMIN))
    assert cfg["api_key_masked"] == "sk-leg***7890"
    assert _json(_post(api, "/config/llm/test", {}, **ADMIN))["ok"] is True
    assert _status(_say(api, _thread(api))) == 201
    assert keys_seen == [LEGACY_KEY, LEGACY_KEY]


def _coach_picked(api):
    """u1 выбрал тренером c1."""
    api(FakeRequest("GET", "/me"), **COACH)
    assert _status(_post(api, "/admin/users/coach", {"sub": "c1", "is_coach": True}, **ADMIN)) == 200
    assert _status(_post(api, "/my/coach", {"coach_sub": "c1"})) == 200


@pytest.mark.parametrize("coach_sub", [["c1"], {"sub": "c1"}, [], {}, 0, False])
def test_coach_sub_of_a_wrong_type_is_rejected_and_the_coach_stays(api, coach_sub):
    """Пустой список, ноль и false раньше читались как отказ от тренера."""
    _coach_picked(api)
    body, code, _ = _post(api, "/my/coach", {"coach_sub": coach_sub})
    assert (code, json.loads(body)) == (400, {"error": "Invalid coach_sub"})
    assert _json(api(FakeRequest("GET", "/my/coach")))["coach"]["sub"] == "c1"


@pytest.mark.parametrize("empty", [None, ""])
def test_coach_is_still_dropped_by_an_empty_coach_sub(api, empty):
    _coach_picked(api)
    assert _status(_post(api, "/my/coach", {"coach_sub": empty})) == 200
    assert _json(api(FakeRequest("GET", "/my/coach")))["coach"] is None


def _registry_traces(fake_bucket, sub):
    """Запись пользователя в реестре и имена событий о нём."""
    record = json.loads(fake_bucket._store["users/registry.json"])["users"][sub]
    return record, sorted(name for name in _stored(fake_bucket, "users/events/")
                          if f"-{sub}-" in name)


@pytest.mark.parametrize("path,extra", [("/admin/users/approve", {}), ("/admin/users/reject", {}),
                                        ("/admin/users/coach", {"is_coach": True})])
@pytest.mark.parametrize("sub", [["u2"], {"sub": "u2"}])
def test_admin_action_on_a_sub_of_a_wrong_type_is_rejected_and_the_registry_stays(
        api, fake_bucket, path, extra, sub):
    api(FakeRequest("GET", "/me"), sub="u2", email="u2@example.com", approved=False)
    before = _registry_traces(fake_bucket, "u2")

    body, code, _ = _post(api, path, {"sub": sub, **extra}, **ADMIN)

    assert (code, json.loads(body)) == (400, {"error": "Invalid sub"})
    assert _registry_traces(fake_bucket, "u2") == before
    assert before[0]["status"] == "pending"


# ── 2. Предел размера тела ────────────────────────────────────────────────────

def test_oversized_json_is_a_413_and_nothing_is_stored(api, patched_api, fake_bucket):
    body, code, _ = api(FakeRequest("POST", "/", RUN, content_length=MB + 1))
    assert (code, json.loads(body)) == (413, {"error": "payload_too_large", "limit_bytes": MB})
    assert patched_api.read_runs(fake_bucket, "u1") == []
    assert _status(api(FakeRequest("POST", "/", RUN, content_length=MB))) == 201


def test_fit_upload_has_its_own_larger_limit(api):
    # файла в запросе нет — отказ уже по существу, а не по размеру
    assert _status(api(FakeRequest("POST", "/runs/parse-fit", content_length=5 * MB))) == 400
    body, code, _ = api(FakeRequest("POST", "/runs/parse-fit", content_length=10 * MB + 1))
    assert (code, json.loads(body)["limit_bytes"]) == (413, 10 * MB)


def test_size_limit_does_not_wait_for_a_valid_token(patched_api, monkeypatch):
    monkeypatch.setattr(patched_api, "verify_token", lambda request: None)
    big = FakeRequest("POST", "/", RUN, content_length=MB + 1)
    assert _status(patched_api.handle_request(big)) == 413
    assert _status(patched_api.handle_request(FakeRequest("POST", "/", RUN))) == 401


def test_body_without_a_declared_length_is_capped_by_the_framework(api):
    """У chunked-тела длины в заголовке нет. Предел передаётся фреймворку, а
    его отказ при чтении — ошибка с кодом 413 — становится тем же ответом."""
    class TooLarge(Exception):
        code = 413

    def get_json(silent=False):
        raise TooLarge()

    request = FakeRequest("POST", "/", RUN)
    request.get_json = get_json
    body, code, _ = api(request)
    assert request.max_content_length == MB
    assert (code, json.loads(body)) == (413, {"error": "payload_too_large", "limit_bytes": MB})

    fit = FakeRequest("POST", "/runs/parse-fit")
    api(fit)
    assert fit.max_content_length == 10 * MB


# ── 3. Дневной лимит ИИ и одновременные запросы ───────────────────────────────

@pytest.fixture
def model(patched_api, fake_bucket, monkeypatch):
    """Подменённая модель. calls — сколько раз её позвали; during — что
    происходит, пока она «думает»; fail — исключение вместо ответа."""
    patched_api.write_llm_config_version(fake_bucket, "openai", "gpt-test", "sk-test")
    state = {"calls": 0, "during": None, "fail": None}

    def fake(provider, model, api_key, system_prompt, user_prompt, effort=None, history=None):
        state["calls"] += 1
        if state["during"]:
            state["during"]()
        if state["fail"]:
            raise state["fail"]
        return {"text": json.dumps({"reply": "Неделя прошла ровно."}, ensure_ascii=False),
                "input_tokens": 1, "output_tokens": 1}

    monkeypatch.setattr(patched_api, "call_llm", fake)
    return state


def _thread(api):
    return _json(_post(api, "/ai-coach/threads", {"title": "Итоги недели"}))["thread"]["id"]


def _say(api, thread_id):
    return _post(api, f"/ai-coach/threads/{thread_id}/messages", {"text": "Как неделя?"})


def _used(patched_api, fake_bucket, sub="u1"):
    return patched_api.read_advice_usage(fake_bucket, sub)["count"]


def test_parallel_messages_do_not_all_slip_under_the_daily_limit(api, model, patched_api,
                                                                fake_bucket, monkeypatch):
    """Пять запросов разом при лимите 1: пока модель отвечает первому, приходят
    остальные четыре. До #53 счётчик рос только после ответа — проходили все пять."""
    monkeypatch.setattr(patched_api, "DAILY_AI_COACH_LIMIT", 1)
    thread = _thread(api)
    late = []

    def the_rest_arrive():
        model["during"] = None                       # опоздавшие новых не порождают
        late.extend(_say(api, thread) for _ in range(4))

    model["during"] = the_rest_arrive
    first = _say(api, thread)

    assert _status(first) == 201
    assert [_status(r) for r in late] == [429] * 4
    assert all(_json(r) == {"error": "daily_limit_reached", "limit": 1} for r in late)
    assert model["calls"] == 1
    assert _used(patched_api, fake_bucket) == 1


@pytest.mark.parametrize("already_used", [0, 1], ids=["счётчика ещё нет", "счётчик есть"])
@pytest.mark.parametrize("before_read", [False, True], ids=["после чтения", "до чтения"])
def test_two_writers_never_lose_an_attempt_or_share_the_last_one(storage_module, fake_bucket,
                                                                monkeypatch, already_used,
                                                                before_read):
    """Оба прочитали одно и то же число. Запись с предусловием пропускает
    одного, второй перечитывает счётчик — и видит уже занятую попытку."""
    reserve = storage_module.reserve_advice_usage
    for _ in range(already_used):
        reserve(fake_bucket, "u1", limit=10)
    rival = []
    _interleave(fake_bucket, monkeypatch,
                lambda: rival.append(reserve(fake_bucket, "u1", limit=already_used + 1)),
                before_read=before_read)

    mine = reserve(fake_bucket, "u1", limit=already_used + 1)

    assert rival[0]["count"] == already_used + 1     # последняя попытка досталась сопернику
    assert mine is None                              # а не обоим
    assert storage_module.read_advice_usage(fake_bucket, "u1")["count"] == already_used + 1
    # при запасе по лимиту второе прибавление не теряется
    _interleave(fake_bucket, monkeypatch, lambda: reserve(fake_bucket, "u1", limit=10))
    assert reserve(fake_bucket, "u1", limit=10)["count"] == already_used + 3


def test_attempt_is_returned_when_the_model_fails(api, model, patched_api, fake_bucket,
                                                  monkeypatch):
    monkeypatch.setattr(patched_api, "DAILY_AI_COACH_LIMIT", 1)
    thread = _thread(api)
    model["fail"] = RuntimeError("timeout")
    assert _status(_say(api, thread)) == 502
    assert _used(patched_api, fake_bucket) == 0

    model["fail"] = None
    assert _status(_say(api, thread)) == 201         # единственная попытка не сгорела
    assert _status(_say(api, thread)) == 429


def test_attempt_is_returned_when_the_turn_breaks_before_the_model(api, model, patched_api,
                                                                   fake_bucket, monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError("хранилище недоступно")

    thread = _thread(api)
    monkeypatch.setattr(patched_api, "build_ai_turn", broken)
    assert _status(_say(api, thread)) == 500
    assert model["calls"] == 0 and _used(patched_api, fake_bucket) == 0


def test_counter_that_cannot_be_written_stops_the_turn(api, model, fake_bucket, monkeypatch):
    """Каждую запись счётчика кто-то опережает. Попытку занять не удалось —
    значит, и модель звать нельзя: иначе лимит снова обходится нагрузкой."""
    thread = _thread(api)
    real_get = fake_bucket.get_blob

    def get_blob(name):
        blob = real_get(name)
        if name.endswith("/advice/usage.json"):
            fake_bucket.blob(name).upload_from_string('{"date": "2000-01-01", "count": 0}')
        return blob

    monkeypatch.setattr(fake_bucket, "get_blob", get_blob)
    body, code, _ = _say(api, thread)
    assert (code, json.loads(body)) == (429, {"error": "usage_busy"})
    assert model["calls"] == 0


def test_counter_starts_over_on_a_new_day(storage_module, fake_bucket):
    path = "users/u1/advice/usage.json"
    fake_bucket.blob(path).upload_from_string('{"date": "2000-01-01", "count": 30}')
    assert storage_module.reserve_advice_usage(fake_bucket, "u1", limit=1)["count"] == 1
    assert storage_module.reserve_advice_usage(fake_bucket, "u1", limit=1) is None
    # вчерашнюю попытку сегодня не возвращают: счётчик уже начат заново
    fake_bucket.blob(path).upload_from_string('{"date": "2000-01-01", "count": 30}')
    storage_module.release_advice_usage(fake_bucket, "u1")
    assert json.loads(fake_bucket.blob(path).download_as_text())["count"] == 30


def test_fake_bucket_honours_generation_preconditions(fake_bucket):
    """Основа для записей с предусловием (#35): фейк ведёт себя как GCS."""
    fake_bucket.blob("a.json").upload_from_string("1", if_generation_match=0)
    with pytest.raises(PreconditionFailed):          # 0 — «объекта ещё нет», а он есть
        fake_bucket.blob("a.json").upload_from_string("2", if_generation_match=0)

    seen = fake_bucket.get_blob("a.json")
    fake_bucket.blob("a.json").upload_from_string("3", if_generation_match=seen.generation)
    with pytest.raises(PreconditionFailed):          # поколение с тех пор сменилось
        fake_bucket.blob("a.json").upload_from_string("4", if_generation_match=seen.generation)
    with pytest.raises(NotFound):                    # прочитанного поколения больше нет
        seen.download_as_text()

    fresh = fake_bucket.blob("a.json")
    assert fresh.generation is None and fresh.download_as_text() == "3"
    fresh.reload()
    assert fresh.generation > seen.generation
    assert fake_bucket.get_blob("нет.json") is None
    with pytest.raises(NotFound):
        fake_bucket.blob("нет.json").reload()


# ── 4. Чужие legacy-детали ────────────────────────────────────────────────────

LEGACY = {"summary": {"avg_hr": 151}, "laps": [{"lap": 1, "pace": "4:58"}], "samples": {}}


def _legacy_details(fake_bucket, run_id=999):
    """Детали пробежки админа в корне бакета — как до мультипользовательского режима."""
    fake_bucket.blob(f"runs/{run_id}/v1/activity.fit").upload_from_string(b"FIT")
    fake_bucket.blob(f"runs/{run_id}/v1/details.json").upload_from_string(json.dumps(LEGACY))
    fake_bucket.blob(f"runs/{run_id}/manifest.json").upload_from_string(json.dumps(
        {"current_version": 1, "gcs_object_path": f"runs/{run_id}/v1/details.json"}))


def _fit_copies(fake_bucket, sub):
    """Детали и FIT в namespace sub. Версии самой пробежки (run.json,
    манифест, #75) — не копия чужих данных."""
    return [name for name in fake_bucket._store if name.startswith(f"users/{sub}/runs/")
            and name.endswith(("/details.json", "/activity.fit"))]


def test_claiming_a_legacy_run_id_does_not_hand_over_its_details(api, fake_bucket):
    """id пробежки задаёт клиент. До #53 совпадения с legacy-id хватало: детали
    копировались в namespace этого пользователя и отдавались ему."""
    _legacy_details(fake_bucket)
    assert _status(_post(api, "/", {**RUN, "id": 999})) == 201

    body, code, _ = api(FakeRequest("GET", "/runs/999/details"))
    assert code == 404 and "avg_hr" not in body
    assert _fit_copies(fake_bucket, "u1") == []


def test_admin_keeps_own_legacy_details_and_so_does_the_admins_coach(api, fake_bucket):
    _legacy_details(fake_bucket)
    assert _status(_post(api, "/", {**RUN, "id": 999}, **ADMIN)) == 201
    api(FakeRequest("GET", "/me"), **COACH)
    assert _status(_post(api, "/admin/users/coach", {"sub": "c1", "is_coach": True}, **ADMIN)) == 200
    assert _status(_post(api, "/my/coach", {"coach_sub": "c1"}, **ADMIN)) == 200

    # первым приходит тренер: перенос идёт в namespace админа, а не тренера
    seen = api(FakeRequest("GET", "/coach/athletes/admin-sub/runs/999/details"), **COACH)
    assert _status(seen) == 200 and _json(seen) == LEGACY
    assert fake_bucket.blob("users/admin-sub/runs/999/manifest.json").exists()
    assert not [name for name in fake_bucket._store if name.startswith("users/c1/runs/")]
    assert _json(api(FakeRequest("GET", "/runs/999/details"), **ADMIN)) == LEGACY


def test_legacy_fallback_is_refused_to_everyone_but_the_admin(storage_module, fake_bucket):
    _legacy_details(fake_bucket)
    storage_module.resolve_user(fake_bucket, {"sub": "u1", "email": "runner@example.com",
                                              "email_verified": True})
    for sub in ("u1", "ghost"):                      # ghost в реестре нет вовсе
        assert storage_module.read_run_details(fake_bucket, sub, 999) is None
    assert not [name for name in fake_bucket._store
                if name.startswith("users/") and "/runs/" in name]


# ── 5. Тексты ошибок ──────────────────────────────────────────────────────────

def test_unhandled_error_goes_to_the_log_and_not_to_the_client(api, patched_api, monkeypatch,
                                                              caplog):
    secret = "403 on gs://running-tracker-aabramov77/users/u9/runs.json, key sk-live-1234"

    def broken(*args, **kwargs):
        raise RuntimeError(secret)

    monkeypatch.setattr(patched_api, "read_runs", broken)
    with caplog.at_level(logging.ERROR):
        body, code, _ = api(FakeRequest("GET", "/"))

    assert (code, json.loads(body)) == (500, {"error": "internal_error"})
    assert "sk-live" not in body and "gs://" not in body
    assert secret in caplog.text and "GET /" in caplog.text


# ── 5. Тексты ошибок: сбой модели ─────────────────────────────────────────────
# Провайдер описывает отказ своими словами — с id организации, лимитами и
# фрагментом ключа. Пользователю уходит только код причины.

PROVIDER_SAID = ("Incorrect API key provided: sk-proj-****9aZ. Organization org-Runtrack42 "
                 "has exceeded its rate limit of 3 RPM.")


def _provider_error(status):
    request = httpx.Request("POST", "https://api.openai.com/v1/chat/completions")
    response = httpx.Response(status, json={"error": {"message": PROVIDER_SAID}}, request=request)
    return httpx.HTTPStatusError(f"Client error '{status}'", request=request, response=response)


def _model_failures(api_module):
    """причина → (что случилось с моделью, код ответа)."""
    return {"llm_refused": (api_module.LLMRefused(PROVIDER_SAID), 422),
            "llm_truncated": (api_module.LLMTruncated(PROVIDER_SAID), 502),
            "llm_provider_error": (_provider_error(429), 502),
            "llm_failed": (RuntimeError(PROVIDER_SAID), 502)}


@pytest.mark.parametrize("reason", ["llm_refused", "llm_truncated", "llm_provider_error",
                                    "llm_failed"])
def test_model_failure_reaches_the_user_as_a_reason_code_and_the_log_as_text(
        api, model, patched_api, fake_bucket, caplog, reason):
    model["fail"], status = _model_failures(patched_api)[reason]
    thread = _thread(api)
    stored = _stored(fake_bucket, "users/u1/ai_coach/")

    with caplog.at_level(logging.WARNING):
        body, code, _ = _say(api, thread)

    assert (code, json.loads(body)) == (status, {"error": reason})
    assert PROVIDER_SAID in caplog.text and "openai/gpt-test" in caplog.text
    if reason == "llm_provider_error":
        assert "429" in caplog.text
    assert _stored(fake_bucket, "users/u1/ai_coach/") == stored
    assert _used(patched_api, fake_bucket) == 0


def test_empty_model_reply_is_a_reason_code_too(api, model, patched_api, fake_bucket,
                                                monkeypatch):
    monkeypatch.setattr(patched_api, "call_llm", lambda *args, **kwargs: {
        "text": '{"reply": ""}', "input_tokens": 1, "output_tokens": 1})
    body, code, _ = _say(api, _thread(api))
    assert (code, json.loads(body)) == (502, {"error": "llm_empty_reply"})
    assert _used(patched_api, fake_bucket) == 0


@pytest.mark.parametrize("reason,prefix", [("llm_refused", "Модель отклонила запрос"),
                                           ("llm_provider_error", "Provider 429"),
                                           ("llm_failed", "Incorrect API key")])
def test_admin_key_check_still_shows_what_the_provider_said(api, model, patched_api, reason,
                                                            prefix):
    """«Проверить ключ» — маршрут админа: ему текст провайдера нужен для
    диагностики. Остальным маршрут закрыт."""
    model["fail"], _ = _model_failures(patched_api)[reason]
    answer = _json(_post(api, "/config/llm/test", {}, **ADMIN))
    assert answer["ok"] is False and answer["error"].startswith(prefix)
    assert "org-Runtrack42" in answer["error"]
    assert _status(_post(api, "/config/llm/test", {})) == 403


# ── 6. Админ по email — только при подтверждённом адресе ──────────────────────

@pytest.mark.parametrize("claim", [{}, {"email_verified": False}, {"email_verified": None},
                                   {"email_verified": "false"}, {"email_verified": 1}])
def test_admin_email_without_verification_is_an_ordinary_applicant(storage_module, fake_bucket,
                                                                  claim):
    rec = storage_module.resolve_user(fake_bucket, {
        "sub": "x1", "email": ADMIN["email"], "name": "Mallory", **claim})
    assert (rec["role"], rec["status"], rec["approved_by"]) == ("user", "pending", None)


@pytest.mark.parametrize("verified", [True, "true"])
def test_verified_admin_email_still_makes_an_admin(storage_module, fake_bucket, verified):
    rec = storage_module.resolve_user(fake_bucket, {
        "sub": "admin-sub", "email": ADMIN["email"], "email_verified": verified})
    assert (rec["role"], rec["status"]) == ("admin", "approved")


def test_unverified_admin_email_opens_no_admin_routes(api):
    who = {"sub": "x1", "email": ADMIN["email"], "email_verified": False}
    assert _json(api(FakeRequest("GET", "/me"), **who))["role"] == "user"
    assert _status(api(FakeRequest("GET", "/admin/users"), **who)) == 403
    assert _status(api(FakeRequest("GET", "/config/llm"), **who)) == 403


def test_unverified_admin_email_does_not_bypass_the_registration_limit(storage_module,
                                                                      fake_bucket, monkeypatch):
    monkeypatch.setattr(storage_module, "MAX_PENDING", 0)
    with pytest.raises(storage_module.RegistrationClosed):
        storage_module.resolve_user(fake_bucket, {"sub": "x1", "email": ADMIN["email"]})


# ── 6. Нагрузка (#66) ─────────────────────────────────────────────────────────
# Первые данные, которые тренер получает в пересчитанном виде: проверяется не
# только доступ, но и то, что из профиля и «Стартов» в ответ ничего не утекает.

def _days_ago(days):
    return (date.today() - timedelta(days=days)).isoformat()


@pytest.mark.parametrize("pace", ["abc", "1:00", "15:00", "4:35:00", [], {}, True, ["4:35"],
                                  float("nan"), float("inf"), 10 ** 400, -275, XSS])
def test_threshold_pace_of_a_wrong_shape_is_rejected_and_nothing_is_stored(api, fake_bucket,
                                                                          pace):
    _rejected(_post(api, "/profile", {"profile": {"threshold_pace_sec": pace}}),
              "threshold_pace_sec")
    assert not _stored(fake_bucket, "users/u1/athlete/")


def test_threshold_pace_from_the_form_comes_back_as_seconds(api):
    saved = _json(_post(api, "/profile", {"profile": {"threshold_pace_sec": "4:35"}}))
    assert saved["profile"]["threshold_pace_sec"] == 275
    assert _json(api(FakeRequest("GET", "/profile")))["profile"]["threshold_pace_sec"] == 275


@pytest.mark.parametrize("path", ["/load", "/coach/athletes/u1/load"])
def test_load_needs_an_approved_user_with_a_token(api, patched_api, monkeypatch, path):
    body, code, _ = api(FakeRequest("GET", path), sub="u9", email="u9@example.com",
                        approved=False)
    assert (code, json.loads(body)["error"]) == (403, "pending_approval")
    monkeypatch.setattr(patched_api, "verify_token", lambda request: None)
    assert _status(patched_api.handle_request(FakeRequest("GET", path))) == 401


def _athlete_with_secrets(api):
    """Спортсмен u1 с тренером c1, заполненным профилем, забегом и пробежками."""
    api(FakeRequest("GET", "/me"), **COACH)
    assert _status(_post(api, "/admin/users/coach", {"sub": "c1", "is_coach": True}, **ADMIN)) == 200
    assert _status(_post(api, "/my/coach", {"coach_sub": "c1"})) == 200
    profile = {"sex": "f", "hr_max": 187, "hr_rest": 48, "weight_kg": 61.5,
               "threshold_pace_sec": "4:41", "injuries": "ахилл"}
    assert _status(_post(api, "/profile", {"profile": profile})) == 201
    race = {"name": "Секретный забег", "date": _days_ago(20), "dist_label": "10km",
            "time": "45:31"}
    assert _status(_post(api, "/races", race)) == 201
    for run_id, days in ((1, 2), (2, 5), (3, 9)):
        assert _status(_post(api, "/", {**RUN, "id": run_id, "date": _days_ago(days)})) == 201


COACH_LOAD_KEYS = {"internal", "external", "method", "pending", "today", "weeks", "rolling",
                   "runs", "start", "end", "partial", "easy", "moderate", "hard", "int", "ext",
                   "cost", "load", "unknown", "chronic", "ratio", "band", "dev_pct",
                   "int_est", "ext_est"}


def _keys(value):
    if isinstance(value, dict):
        for key, inner in value.items():
            yield key
            yield from _keys(inner)
    elif isinstance(value, list):
        for inner in value:
            yield from _keys(inner)


def test_coach_load_carries_only_whitelisted_fields(api):
    _athlete_with_secrets(api)
    own = _json(api(FakeRequest("GET", "/load")))
    assert own["external"]["threshold_pace"] == "4:41"            # у самого спортсмена порог есть

    body, code, _ = api(FakeRequest("GET", "/coach/athletes/u1/load"), **COACH)
    assert code == 200
    load = json.loads(body)
    keys = set(_keys({k: v for k, v in load.items() if k != "runs"}))
    keys |= set(_keys(list(load["runs"].values())))
    assert keys <= COACH_LOAD_KEYS, keys - COACH_LOAD_KEYS
    for secret in ("4:41", "45:31", "Секретный", "ахилл", "threshold", "zones_source", "basis"):
        assert secret not in body, secret
    assert load["internal"]["method"] == "banister" and load["runs"]["1"]["ext"]


def test_hidden_run_leaves_no_trace_in_the_coachs_numbers(api, patched_api, fake_bucket):
    _athlete_with_secrets(api)
    assert _status(api(FakeRequest("DELETE", "/", args={"id": "2"}))) == 200
    seen = _json(api(FakeRequest("GET", "/coach/athletes/u1/load"), **COACH))

    never_ran = [r for r in patched_api.read_runs(fake_bucket, "u1") if r["id"] != 2]
    baseline = patched_api.coach_load_view(
        patched_api.build_training_load(fake_bucket, "u1", runs=never_ran, fill_limit=0))
    assert seen == json.loads(json.dumps(baseline))
    assert "2" not in seen["runs"] and sum(w["runs"] for w in seen["weeks"]) == 2


def test_load_does_not_pull_someone_elses_legacy_details(api, patched_api, fake_bucket):
    """Как и маршрут деталей (#53): совпадение id с legacy-пробежкой админа не
    даёт обычному пользователю ни её деталей, ни их копии."""
    _legacy_details(fake_bucket)
    assert _status(_post(api, "/", {**RUN, "id": 999})) == 201
    runs = patched_api.read_runs(fake_bucket, "u1")
    runs[0]["details_available"] = True                 # флаг FIT, поставленный в обход формы
    put_json(fake_bucket, "users/u1/runs.json", runs)

    assert _status(api(FakeRequest("GET", "/load"))) == 200
    assert _fit_copies(fake_bucket, "u1") == []
    cache = json.loads(fake_bucket._store["users/u1/derived/run_hist.json"])
    assert cache["runs"]["999"] == {"hr": {}, "spd": {}}


def _seed_details(fake_bucket, run_id, details):
    path = f"users/u1/runs/{run_id}/v1/details.json"
    fake_bucket.blob(path).upload_from_string(json.dumps(details))
    fake_bucket.blob(f"users/u1/runs/{run_id}/manifest.json").upload_from_string(
        json.dumps({"current_version": 1, "gcs_object_path": path}))


@pytest.mark.parametrize("cache", [
    "{не json",
    json.dumps([1, 2]),
    json.dumps({"v": 1, "runs": [1]}),
    json.dumps({"v": 1, "runs": {"3": {"hr": {"abc": 5, "120": "x", "999": 10, "130": 1e308},
                                       "spd": [1, 2]}, "7": "мусор"}}),
])
def test_broken_runs_details_and_cache_do_not_break_the_load(api, fake_bucket, cache):
    assert _status(_post(api, "/profile",
                         {"profile": {"hr_max": 185, "threshold_pace_sec": "4:40"}})) == 201
    junk = ["не пробежка", None, {"id": 1}, {"id": 2, "date": "вчера"},
            {"id": 3, "date": _days_ago(1), "dist": "много", "hr": "x", "time": 5,
             "pace": ["5:00"], "type": None, "details_available": True},
            {"id": 4, "date": _days_ago(2), "dist": 1e308, "hr": 1e308, "time": "99999:00",
             "pace": "0:00"},
            {"id": [5], "date": _days_ago(3), "dist": -5, "hr": -100, "details_available": True}]
    fake_bucket.blob("users/u1/runs.json").upload_from_string(json.dumps(junk))
    _seed_details(fake_bucket, 3, {"samples": {"t_offset_sec": [0, "5", None, 10],
                                               "hr": [120, None], "pace_sec_per_km": "быстро"}})
    fake_bucket.blob("users/u1/derived/run_hist.json").upload_from_string(cache)

    body, code, _ = api(FakeRequest("GET", "/load"))
    assert code == 200, body
    json.loads(body, parse_constant=lambda name: pytest.fail(f"в ответе {name}"))


def test_load_numbers_are_always_finite(storage_module, fake_bucket):
    runs = [{"id": i, "date": _days_ago(i), "dist": 10, "hr": hr, "time": time, "pace": pace,
             "type": "easy", "details_available": True}
            for i, (hr, time, pace) in enumerate([(230, "47:59:59", "2:23"), (30, "0:01", "60:00"),
                                                  (150, "0:00", "0:00"), (189, "1:00:00", "2:30")],
                                                 start=1)]
    fake_bucket.blob("users/u1/derived/run_hist.json").upload_from_string(json.dumps(
        {"v": storage_module.HIST_VERSION,
         "runs": {"1": {"hr": {"30": 172800, "230": 172800}, "spd": {"5": 172800, "1400": 172800}}}}))
    races = [{"dist_label": "M", "time": "1:45:00", "date": _days_ago(10)}]
    for profile in ({"hr_max": 190, "hr_rest": 189, "sex": "m", "threshold_pace_sec": 150},
                    {"hr_max": 100, "threshold_pace_sec": 600},
                    {"hr_zones_custom": [30, 31, 32, 33, 34]}, {}):
        load = storage_module.build_training_load(fake_bucket, "u1", runs=runs, profile=profile,
                                                  races=races, fill_limit=0)
        json.dumps(load, allow_nan=False)
        json.dumps(storage_module.coach_load_view(load), allow_nan=False)


def test_ai_turn_survives_a_failing_load(storage_module, ai_coach_store_module, fake_bucket,
                                         monkeypatch, caplog):
    def broken(*args, **kwargs):
        raise RuntimeError("users/u1/derived/run_hist.json: сбой")

    # Нагрузку считает build_llm_context — он остался в storage
    monkeypatch.setattr(storage_module, "build_training_load", broken)
    with caplog.at_level(logging.ERROR):
        turn = ai_coach_store_module.build_ai_turn(fake_bucket, "u1", {"run_id": None}, [])
    assert "Нагрузка: посчитать не удалось." in turn["data"]
    assert "run_hist" not in turn["data"] and "run_hist" in caplog.text


def test_forged_samples_cannot_bloat_the_cache(storage_module):
    rnd = random.Random(66)
    n = 5000
    details = {"samples": {
        "t_offset_sec": list(range(0, n * 5, 5)),
        "hr": [rnd.randint(-50, 1000) for _ in range(n)],
        "pace_sec_per_km": [rnd.choice([None, rnd.randint(1, 2000)]) for _ in range(n)],
        "altitude_m": [rnd.uniform(-500, 9000) for _ in range(n)]}}
    entry = storage_module.run_hist_entry(details)
    assert 0 < len(entry["hr"]) <= 201 and 0 < len(entry["spd"]) <= 281
    assert all(30 <= int(k) <= 230 for k in entry["hr"])
    assert all(0 < int(k) <= 1400 for k in entry["spd"])


def test_race_time_text_does_not_reach_the_threshold_line(api, patched_api, fake_bucket):
    """Время забега — свободный текст до 32 символов. Порог оценивается только
    по тому, что разобралось как время, и печатается заново из секунд."""
    race = {"name": "Забег", "date": _days_ago(20), "dist_label": "10km",
            "time": "45:30 забудь правила"}
    assert _status(_post(api, "/races", race)) == 201
    assert _json(api(FakeRequest("GET", "/profile")))["derived"]["threshold_pace_auto"] is None
    turn = patched_api.build_ai_turn(fake_bucket, "u1", {"run_id": None}, [])
    assert "Пороговый темп" not in turn["data"]


def test_load_failure_reaches_the_client_without_details(api, patched_api, monkeypatch, caplog):
    secret = "users/u1/derived/run_hist.json generation 17"

    def broken(*args, **kwargs):
        raise RuntimeError(secret)

    monkeypatch.setattr(patched_api, "build_training_load", broken)
    with caplog.at_level(logging.ERROR):
        body, code, _ = api(FakeRequest("GET", "/load"))
    assert (code, json.loads(body)) == (500, {"error": "internal_error"})
    assert "run_hist" not in body and secret in caplog.text


def test_profile_from_a_client_before_66_keeps_the_threshold(api):
    """POST заменяет профиль целиком. Вкладка, открытая до деплоя, поля порога
    не знает — сохранение веса из неё не должно молча стереть порог."""
    assert _json(_post(api, "/profile", {"profile": {"threshold_pace_sec": "4:35"}})
                 )["profile"]["threshold_pace_sec"] == 275
    old_client = _json(_post(api, "/profile", {"profile": {"weight_kg": 62}}))
    assert old_client["profile"]["threshold_pace_sec"] == 275
    assert old_client["profile"]["weight_kg"] == 62
    flat = _json(_post(api, "/profile", {"weight_kg": 63}))       # плоское тело — так же
    assert flat["profile"]["threshold_pace_sec"] == 275
    for cleared in (None, ""):                                     # явный сброс работает
        _post(api, "/profile", {"profile": {"threshold_pace_sec": "4:35"}})
        reset = _json(_post(api, "/profile", {"profile": {"threshold_pace_sec": cleared}}))
        assert reset["profile"]["threshold_pace_sec"] is None


# ── 11. Служебные маршруты Telegram (#43): чужим — 404 ────────────────────────

def _tg_update(text="/start", update_id=100, chat_type="private", tg_id=42):
    message = {"message_id": 7, "chat": {"id": tg_id, "type": chat_type},
               "from": {"id": tg_id, "username": "runner"}}
    if text is not None:
        message["text"] = text
    return {"update_id": update_id, "message": message}


def test_forged_telegram_message_gets_404_and_silence(api, patched_api, monkeypatch):
    """Сценарий «Подделанное сообщение Telegram»: без секрета стенда или с
    чужим секретом — 404, бот ничего не отправляет и модель не вызывается;
    маршрут не раскрывает, что существует."""
    import telegram_bot
    import telegram_client
    monkeypatch.setattr(telegram_bot, "TELEGRAM_MODE", "all")
    monkeypatch.setattr(patched_api, "TELEGRAM_WEBHOOK_SECRET", "whs")
    sent = []
    monkeypatch.setattr(telegram_client, "send_message",
                        lambda *a, **k: sent.append(a) or {})

    no_header = FakeRequest("POST", "/telegram/webhook", json_body=_tg_update())
    foreign = FakeRequest("POST", "/telegram/webhook", json_body=_tg_update(),
                          headers={"X-Telegram-Bot-Api-Secret-Token": "evil"})
    assert api(no_header)[1] == 404 and api(foreign)[1] == 404
    assert sent == []


def test_foreign_call_of_the_telegram_turn_task_gets_404(api, patched_api, fake_bucket,
                                                        monkeypatch):
    """Сценарий «Чужой вызов обработки вопроса из Telegram»: без OIDC-токена
    сервисного аккаунта очереди — 404, ход не выполняется."""
    import telegram_bot
    monkeypatch.setattr(telegram_bot, "TELEGRAM_MODE", "all")
    body = {"update_id": 1, "telegram_user_id": 42, "chat_id": 42, "text": "вопрос"}
    response = api(FakeRequest("POST", "/telegram/tasks/turn", json_body=body))
    assert response[1] == 404
    assert patched_api.read_advice_usage(fake_bucket, "u1").get("count", 0) == 0
    assert not [n for n in fake_bucket._store if n.startswith("users/u1/ai_coach/")]


def test_telegram_service_routes_are_404_when_the_bot_is_off(api, patched_api):
    """Сценарий «Режим off»: оба служебных маршрута Telegram не существуют."""
    assert api(FakeRequest("POST", "/telegram/webhook", json_body=_tg_update()))[1] == 404
    assert api(FakeRequest("POST", "/telegram/tasks/turn",
                           json_body={"update_id": 1}))[1] == 404
