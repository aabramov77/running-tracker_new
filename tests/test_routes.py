"""Таблица маршрутов (#36, фаза 2).

Раньше маршрутизация была цепочкой if-ов, где корректность держалась на
порядке строк, и проверить её можно было только чтением. Теперь таблица —
данные, и её можно проверять напрямую.
"""
import json
from datetime import date, timedelta

import pytest

from conftest import FakeRequest, put_json


def _parse_fit(api, data):
    from io import BytesIO
    request = FakeRequest("POST", "/runs/parse-fit")
    request.files = {"fit": BytesIO(data)}
    body, code, _ = api(request)
    assert code == 200
    return json.loads(body)


def test_parse_fit_suggests_type_without_save(api):
    from conftest import fit_generator
    assert _parse_fit(api, fit_generator().build_workout())["type"] == "interval"
    assert json.loads(api(FakeRequest("GET", "/"))[0]) == []


@pytest.mark.parametrize("recent,expected", [(10.1, "long"), (15.3, "easy")])
def test_parse_fit_long_day(api, storage_module, fake_bucket, recent, expected):
    from conftest import fit_generator
    storage_module.write_athlete_version(fake_bucket, "u1", {"long_run_day": "sun"})
    storage_module.save_run(fake_bucket, "u1", dict(id=11, date="2026-12-17", dist=recent))
    parsed = _parse_fit(api, fit_generator().build_sunday_run())
    assert (parsed["dist"], parsed["type"]) == (15.2, expected)


@pytest.mark.parametrize("failed", ["read_athlete_profile", "read_runs", "guess_type"])
def test_parse_fit_type_failure(api, patched_api, monkeypatch, caplog, failed):
    from conftest import fit_generator

    def fail(*args):
        raise RuntimeError(failed)

    monkeypatch.setattr(patched_api, failed, fail)
    parsed = _parse_fit(api, fit_generator().build_workout())
    assert parsed["fit_token"] and parsed["dist"] == 13 and parsed["type"] == "easy"
    assert "parse-fit: не удалось определить тип" in caplog.text


def routes(api_module):
    return api_module.ROUTES


# ── Целостность таблицы ───────────────────────────────────────────────────────

def test_no_duplicate_routes(api_module):
    pairs = [(method, pattern) for method, pattern, _, _ in routes(api_module)]
    assert len(pairs) == len(set(pairs)), "две записи на один метод+путь"


def test_all_handlers_are_callable(api_module):
    for method, pattern, handler, _ in routes(api_module):
        assert callable(handler), f"{method} {pattern}: хендлер не вызывается"


def test_patterns_are_anchored(api_module):
    """Без якорей ^…$ порядок объявления снова начал бы влиять на выбор."""
    for method, pattern, _, _ in routes(api_module):
        assert pattern.startswith("^") and pattern.endswith("$"), f"{method} {pattern}"


@pytest.mark.parametrize("prefix", ["^/admin/", "^/config/llm"])
def test_privileged_paths_are_admin_only(api_module, prefix):
    guarded = [(m, p, admin) for m, p, _, admin in routes(api_module) if p.startswith(prefix)]
    assert guarded, f"нет маршрутов под {prefix}"
    for method, pattern, admin_only in guarded:
        assert admin_only, f"{method} {pattern} доступен не только админу"


# ── Разрешение путей ──────────────────────────────────────────────────────────

@pytest.mark.parametrize("method,path,handler_name", [
    ("GET",    "/",                      "h_runs_get"),
    ("POST",   "/",                      "h_runs_post"),
    ("DELETE", "/",                      "h_runs_delete"),
    ("GET",    "/advise/preview",        "h_advise_preview"),
    ("GET",    "/ai-coach/threads",      "h_ai_threads_get"),
    ("POST",   "/ai-coach/threads",      "h_ai_threads_post"),
    ("GET",    "/ai-coach/threads/20260101T000000000000-deadbeef", "h_ai_thread_get"),
    ("POST",   "/ai-coach/threads/20260101T000000000000-deadbeef/messages", "h_ai_message_post"),
    ("POST",   "/ai-coach/threads/20260101T000000000000-deadbeef/archive",  "h_ai_thread_archive"),
    ("POST",   "/ai-coach/threads/20260101T000000000000-deadbeef/messages/"
               "20260101T000000000001-ai-deadbeef/apply",                   "h_ai_proposal_apply"),
    ("GET",    "/profile",               "h_profile_get"),
    ("POST",   "/profile",               "h_profile_post"),
    ("GET",    "/profile/history",       "h_profile_history"),
    ("GET",    "/weather/geocode",       "h_weather_geocode"),
    ("GET",    "/plans",                 "h_plans_get"),
    ("POST",   "/plans/active",          "h_plan_activate"),
    ("POST",   "/plans/abc-123/meta",    "h_plan_meta"),
    ("POST",   "/plans/abc-123/archive", "h_plan_archive"),
    ("GET",    "/plans/abc-123/weeks",   "h_plan_weeks_get"),
    ("POST",   "/plans/abc-123/weeks",   "h_plan_weeks_post"),
    ("GET",    "/plans/abc-123/compliance", "h_plan_compliance"),
    ("GET",    "/plans/abc-123/weather",    "h_plan_weather"),
    ("GET",    "/plan",                  "h_active_plan_weeks_get"),
    ("POST",   "/runs/parse-fit",        "h_parse_fit"),
    ("GET",    "/runs/12345/details",    "h_run_details"),
    ("GET",    "/runs/hidden",           "h_runs_hidden"),
    ("GET",    "/runs/12345/history",    "h_run_history"),
    ("POST",   "/runs/12345/restore",    "h_run_restore"),
    ("GET",    "/load",                  "h_load"),
    ("GET",    "/admin/users",           "h_admin_users"),
    ("POST",   "/admin/users/approve",   "h_admin_user_status"),
    ("POST",   "/admin/users/coach",     "h_admin_user_coach"),
    ("POST",   "/admin/migrate-history", "h_admin_migrate_history"),
    ("GET",    "/coaches",               "h_coaches"),
    ("GET",    "/my/coach",              "h_my_coach_get"),
    ("POST",   "/my/coach",              "h_my_coach_post"),
    ("DELETE", "/races",                 "h_races_delete"),
    ("GET",    "/races/hidden",          "h_races_hidden"),
    ("GET",    "/races/12345/history",   "h_race_history"),
    ("POST",   "/races/12345/restore",   "h_race_restore"),
    ("POST",   "/config/llm/test",       "h_llm_config_test"),
])
def test_path_resolves_to_expected_handler(api_module, method, path, handler_name):
    route, match, allow = api_module.match_route(path, method)
    assert allow is None, f"{method} {path}: неожиданный 405"
    assert route is not None, f"{method} {path}: маршрут не найден"
    assert route[2].__name__ == handler_name


def test_prefix_paths_do_not_shadow_each_other(api_module):
    """Тот самый класс ошибок, ради которого затевалась таблица."""
    for path, expected in [("/advise/preview", "h_advise_preview"),
                           ("/profile/history", "h_profile_history"),
                           ("/config/llm/test", "h_llm_config_test")]:
        route, _, _ = api_module.match_route(path, "GET" if path != "/config/llm/test" else "POST")
        assert route[2].__name__ == expected
    # /plans/active — не plan_id в шаблоне /plans/{id}/…
    route, match, _ = api_module.match_route("/plans/active", "POST")
    assert route[2].__name__ == "h_plan_activate" and match.groups() == ()


def test_path_groups_reach_the_handler(api_module):
    _, match, _ = api_module.match_route("/plans/plan-42/weeks", "GET")
    assert match.groups() == ("plan-42",)
    _, match, _ = api_module.match_route("/runs/98765/details", "GET")
    assert match.groups() == ("98765",)
    _, match, _ = api_module.match_route("/admin/users/reject", "POST")
    assert match.groups() == ("reject",)


# ── Ошибки ────────────────────────────────────────────────────────────────────

def test_known_path_wrong_method_gives_405_with_allow(api_module):
    route, match, allow = api_module.match_route("/profile", "DELETE")
    assert route is None and match is None
    assert allow == ["GET", "OPTIONS", "POST"]


def test_405_lists_every_method_of_the_path(api_module):
    _, _, allow = api_module.match_route("/", "PATCH")
    assert allow == ["DELETE", "GET", "OPTIONS", "POST"]


@pytest.mark.parametrize("path", ["/unknown", "/plans/active/extra", "/profile/history/x",
                                  "/runs/notanumber/details"])
def test_unknown_path_is_404(api_module, path):
    """До #36 неизвестный путь проваливался в ветку runs и отдавал список
    пробежек — теперь это честный 404."""
    route, match, allow = api_module.match_route(path, "GET")
    assert route is None and match is None and allow is None


# ── Сквозная проверка диспетчера ──────────────────────────────────────────────

def _status(response):
    return response[1]


def test_dispatch_returns_runs_for_root(api):
    body, code, headers = api(FakeRequest("GET", "/"))
    assert code == 200 and body == "[]"
    assert headers["Content-Type"] == "application/json"


def test_dispatch_405_carries_allow_header(api):
    body, code, headers = api(FakeRequest("PATCH", "/profile"))
    assert code == 405
    assert headers["Allow"] == "GET, OPTIONS, POST"


def test_dispatch_unknown_path_is_404(api):
    assert _status(api(FakeRequest("GET", "/nope"))) == 404


def test_dispatch_options_needs_no_token(patched_api):
    body, code, headers = patched_api.handle_request(FakeRequest("OPTIONS", "/profile"))
    assert code == 204 and "Access-Control-Allow-Origin" in headers


def test_browser_keeps_the_preflight_answer(patched_api):
    _, _, headers = patched_api.handle_request(FakeRequest("OPTIONS", "/profile"))
    assert headers["Access-Control-Max-Age"] == "3600"


def test_dispatch_blocks_admin_routes_for_regular_user(api):
    assert _status(api(FakeRequest("GET", "/admin/users"))) == 403


def test_dispatch_allows_admin_routes_for_admin(api):
    body, code, _ = api(FakeRequest("GET", "/admin/users"),
                        sub="admin-sub", email="aabramov77@gmail.com")
    assert code == 200 and "users" in body


def test_dispatch_passes_path_groups_to_handler(api):
    # несуществующий план → хендлер получил plan_id и честно ответил 404
    body, code, _ = api(FakeRequest("GET", "/plans/no-such-plan/weeks"))
    assert code == 404 and "plan not found" in body


def test_dispatch_me_answers_before_approval_gate(api):
    body, code, _ = api(FakeRequest("GET", "/me"), sub="newbie",
                        email="new@example.com", approved=False)
    assert code == 200 and "pending" in body
    # всё остальное для неодобренного закрыто
    assert _status(api(FakeRequest("GET", "/profile"), sub="newbie",
                       email="new@example.com", approved=False)) == 403


def test_dispatch_wires_json_body_and_query_args(api):
    """Ctx.body() и request.args доходят до хендлеров — на этом держатся
    все POST и DELETE."""
    body, code, _ = api(FakeRequest("POST", "/", json_body={"date": "2026-08-16", "dist": 10.5}))
    assert code == 201 and '"dist": 10.5' in body
    run_id = json.loads(body)["id"]

    listed = json.loads(api(FakeRequest("GET", "/"))[0])
    assert [r["id"] for r in listed] == [run_id]

    body, code, _ = api(FakeRequest("DELETE", "/", args={"id": str(run_id)}))
    assert code == 200 and "soft_deleted" in body
    assert json.loads(api(FakeRequest("GET", "/"))[0]) == []


def test_dispatch_surfaces_handler_validation(api):
    body, code, _ = api(FakeRequest("POST", "/profile", json_body={"profile": {"height_cm": 300}}))
    assert code == 400 and "validation_failed" in body

    body, code, _ = api(FakeRequest("POST", "/races", json_body={"name": "Забег"}))
    assert code == 400 and "Missing field: date" in body


def test_dispatch_plan_shortcut_without_plans(api):
    body, code, _ = api(FakeRequest("GET", "/plan"))
    assert code == 200 and body == "[]"
    body, code, _ = api(FakeRequest("GET", "/plan", args={"meta": "1"}))
    assert code == 200 and json.loads(body) == {"plan_id": None, "version": 0, "weeks": []}


# ── Оптимистическая блокировка записи недель (#51) ────────────────────────────

W1 = [{"w": 1, "type": "dev", "sun": "10 км"}]
W2 = [{"w": 1, "type": "dev", "sun": "12 км"}]
W3 = [{"w": 1, "type": "dev", "sun": "чужая правка"}]


def _new_plan(api, patched_api, fake_bucket, weeks=W1, name="HM"):
    """Активный план u1 с одной версией недель. Возвращает id плана."""
    api(FakeRequest("GET", "/plans"))            # регистрирует u1
    plan = patched_api.create_plan(fake_bucket, "u1", {"race_name": name})
    if weeks is not None:
        patched_api.save_plan_weeks(fake_bucket, "u1", plan["id"], weeks, "seed")
    return plan["id"]


def _versions(fake_bucket, plan_id):
    """Номера записанных версий недель плана."""
    marker = f"/plans/{plan_id}/v"
    return sorted(int(name.split(marker)[1].split("/")[0])
                  for name in fake_bucket._store if marker in name)


def _plan_objects(fake_bucket, plan_id):
    """Всё, что лежит в хранилище по плану: версии и манифест."""
    return {name: data for name, data in fake_bucket._store.items()
            if f"/plans/{plan_id}/" in name}


def _plan_meta(api, path="/plan"):
    return json.loads(api(FakeRequest("GET", path, args={"meta": "1"}))[0])


def _weeks_paths(plan_id):
    return ["/plan", f"/plans/{plan_id}/weeks"]


def test_plan_weeks_stay_a_bare_array_for_the_old_frontend(api, patched_api, fake_bucket):
    plan_id = _new_plan(api, patched_api, fake_bucket)
    for path in _weeks_paths(plan_id):
        assert json.loads(api(FakeRequest("GET", path))[0]) == W1
        # любое другое значение параметра формат не меняет
        assert json.loads(api(FakeRequest("GET", path, args={"meta": "0"}))[0]) == W1


def test_plan_weeks_come_with_their_version_on_request(api, patched_api, fake_bucket):
    plan_id = _new_plan(api, patched_api, fake_bucket)
    for path in _weeks_paths(plan_id):
        assert _plan_meta(api, path) == {"plan_id": plan_id, "version": 1, "weeks": W1}

    api(FakeRequest("POST", "/plan", {"weeks": W2}))
    assert _plan_meta(api) == {"plan_id": plan_id, "version": 2, "weeks": W2}


def test_new_plan_without_weeks_reports_version_zero(api, patched_api, fake_bucket):
    plan_id = _new_plan(api, patched_api, fake_bucket, weeks=None)
    assert _plan_meta(api) == {"plan_id": plan_id, "version": 0, "weeks": []}
    body, code, _ = api(FakeRequest("POST", "/plan", {"weeks": W1, "base_version": 0}))
    assert code == 201 and json.loads(body)["version"] == 1


@pytest.mark.parametrize("shortcut", [True, False])
def test_plan_write_with_the_current_version_passes(api, patched_api, fake_bucket, shortcut):
    plan_id = _new_plan(api, patched_api, fake_bucket)
    path = "/plan" if shortcut else f"/plans/{plan_id}/weeks"
    base = _plan_meta(api, path)["version"]

    body, code, _ = api(FakeRequest("POST", path, {"weeks": W2, "change_reason": "manual edit",
                                                   "base_version": base}))
    assert code == 201 and json.loads(body)["version"] == 2
    assert _plan_meta(api, path) == {"plan_id": plan_id, "version": 2, "weeks": W2}
    # версия из ответа годится как основа следующей правки
    body, code, _ = api(FakeRequest("POST", path, {"weeks": W1, "base_version": 2}))
    assert code == 201 and _versions(fake_bucket, plan_id) == [1, 2, 3]


@pytest.mark.parametrize("shortcut", [True, False])
def test_plan_write_over_a_stale_version_is_409(api, patched_api, fake_bucket, shortcut):
    plan_id = _new_plan(api, patched_api, fake_bucket)
    path = "/plan" if shortcut else f"/plans/{plan_id}/weeks"
    base = _plan_meta(api, path)["version"]
    # пока конструктор открыт, план правят с другого устройства
    assert api(FakeRequest("POST", path, {"weeks": W3, "base_version": base}))[1] == 201
    before = _plan_objects(fake_bucket, plan_id)

    body, code, _ = api(FakeRequest("POST", path, {"weeks": W2, "base_version": base}))
    assert code == 409 and json.loads(body) == {"error": "plan_stale"}
    # версия не создана, манифест не тронут
    assert _plan_objects(fake_bucket, plan_id) == before
    assert _versions(fake_bucket, plan_id) == [1, 2]
    assert _plan_meta(api, path) == {"plan_id": plan_id, "version": 2, "weeks": W3}


@pytest.mark.parametrize("shortcut", [True, False])
def test_plan_write_without_base_version_keeps_old_behaviour(api, patched_api, fake_bucket,
                                                            shortcut):
    """Закэшированный старый фронтенд версию не шлёт — пишет, как раньше."""
    plan_id = _new_plan(api, patched_api, fake_bucket)
    path = "/plan" if shortcut else f"/plans/{plan_id}/weeks"
    for expected, body in [(2, {"weeks": W2}), (3, {"weeks": W3, "base_version": None})]:
        res, code, _ = api(FakeRequest("POST", path, body))
        assert code == 201 and json.loads(res)["version"] == expected
    assert _plan_meta(api, path)["weeks"] == W3


@pytest.mark.parametrize("bad", ["1", 1.0, True, -1, [1]])
def test_plan_write_rejects_a_malformed_base_version(api, patched_api, fake_bucket, bad):
    plan_id = _new_plan(api, patched_api, fake_bucket)
    for path in _weeks_paths(plan_id):
        body, code, _ = api(FakeRequest("POST", path, {"weeks": W2, "base_version": bad}))
        assert code == 400 and "base_version" in body
    assert _versions(fake_bucket, plan_id) == [1]


def test_plan_write_is_409_when_another_plan_became_active(api, patched_api, fake_bucket):
    """Номера версий у планов свои: «версия 1» старого плана не должна
    открыть запись в новый активный план той же версии."""
    first = _new_plan(api, patched_api, fake_bucket)
    base = _plan_meta(api)
    second = _new_plan(api, patched_api, fake_bucket, weeks=W3, name="Марафон")   # теперь активен он
    stale = {"weeks": W2, "base_plan_id": base["plan_id"], "base_version": base["version"]}

    body, code, _ = api(FakeRequest("POST", "/plan", stale))
    assert code == 409 and json.loads(body) == {"error": "plan_stale"}
    assert _versions(fake_bucket, first) == [1] and _versions(fake_bucket, second) == [1]

    fresh = _plan_meta(api)
    assert (fresh["plan_id"], fresh["weeks"]) == (second, W3)
    ok = {"weeks": W2, "base_plan_id": fresh["plan_id"], "base_version": fresh["version"]}
    assert api(FakeRequest("POST", "/plan", ok))[1] == 201


def test_entry_point_delegates_to_api(monkeypatch):
    """main.py — точка входа Cloud Run Function (--function=runs_api).
    Тесты работают с api напрямую, поэтому entry point проверяем отдельно:
    сломанный импорт здесь был бы виден только на проде."""
    import main
    assert callable(main.runs_api)

    seen = {}

    def spy(request):
        seen["req"] = request
        return "ok"

    monkeypatch.setattr(main, "handle_request", spy)
    assert main.runs_api("запрос") == "ok"
    assert seen["req"] == "запрос"


# ── конфиг LLM: глубина рассуждения (#38) ─────────────────────────────────────

ADMIN = {"sub": "admin-sub", "email": "aabramov77@gmail.com"}


def test_llm_config_rejects_unknown_effort(api):
    body, code, _ = api(FakeRequest("POST", "/config/llm", json_body={
        "provider": "openai", "model": "gpt-5.6-luna",
        "api_key": "sk-test", "effort": "xhigh"}), **ADMIN)
    assert code == 400 and "Invalid effort" in body


def test_llm_config_stores_and_returns_effort(api):
    body, code, _ = api(FakeRequest("POST", "/config/llm", json_body={
        "provider": "openai", "model": "gpt-5.6-luna",
        "api_key": "sk-test", "effort": "high"}), **ADMIN)
    assert code == 201 and json.loads(body)["effort"] == "high"

    body, code, _ = api(FakeRequest("GET", "/config/llm"), **ADMIN)
    cfg = json.loads(body)
    assert code == 200 and cfg["effort"] == "high"
    assert cfg["effort_levels"] == ["low", "medium", "high"]
    assert "sk-test" not in body            # ключ наружу не уходит


def test_llm_config_without_effort_gets_default(api):
    api(FakeRequest("POST", "/config/llm", json_body={
        "provider": "openai", "model": "gpt-5.6-luna", "api_key": "sk-test"}), **ADMIN)
    cfg = json.loads(api(FakeRequest("GET", "/config/llm"), **ADMIN)[0])
    assert cfg["effort"] == cfg["default_effort"] == "medium"


# ── Привязка пробежки к плану (#71) ───────────────────────────────────────────

def _dated_plan(patched_api, fake_bucket):
    """Активный план на две недели: 17.08–30.08.2026."""
    plan = patched_api.create_plan(fake_bucket, "u1",
                                   {"race_name": "HM", "plan_start": "2026-08-17"})
    patched_api.save_plan_weeks(fake_bucket, "u1", plan["id"],
                                [{"w": 1, "mon": "10 км"}, {"w": 2, "mon": "12 км"}], "seed")
    return plan["id"]


def _save_run(api, **fields):
    body, code, _ = api(FakeRequest("POST", "/", json_body={"date": "2026-08-17", "dist": 10.0,
                                                            **fields}))
    assert code == 201, body
    return json.loads(body)


def test_new_run_without_plan_is_bound_by_its_date(api, patched_api, fake_bucket):
    plan_id = _dated_plan(patched_api, fake_bucket)
    assert _save_run(api, id=1, date="2026-08-20")["plan_id"] == plan_id
    assert _save_run(api, id=2, date="2026-09-10")["plan_id"] is None   # план закончился


def _dd_mm_weeks(first, count):
    """Недели плана с подписями «ДД.ММ» без года, по семь дней от first."""
    from datetime import timedelta
    return [{"w": i + 1, "start": (first + timedelta(days=7 * i)).strftime("%d.%m"),
             "end": (first + timedelta(days=7 * i + 6)).strftime("%d.%m"), "mon": "8 км легко"}
            for i in range(count)]


def test_long_plan_binds_runs_of_its_own_year(api, patched_api, fake_bucket):
    """#96: план с 05.01.2026 на 30 недель — пробежка 20.07.2026 в нём, а
    20.07.2025 — нет (год подписи «20.07» больше не уезжает в прошлый)."""
    from datetime import date
    plan = patched_api.create_plan(fake_bucket, "u1", {"race_name": "Long", "plan_start": "2026-01-05"})
    patched_api.save_plan_weeks(fake_bucket, "u1", plan["id"], _dd_mm_weeks(date(2026, 1, 5), 30), "seed")
    assert _save_run(api, id=1, date="2026-07-20")["plan_id"] == plan["id"]
    assert _save_run(api, id=2, date="2025-07-20")["plan_id"] is None


def test_plan_without_start_takes_the_year_from_the_race_date(api, patched_api, fake_bucket):
    """#96: без «Старта плана» год первой строки — по дате гонки минус недели плана."""
    from datetime import date
    plan = patched_api.create_plan(fake_bucket, "u1", {"race_name": "HM", "race_date": "2027-04-26"})
    patched_api.save_plan_weeks(fake_bucket, "u1", plan["id"], _dd_mm_weeks(date(2026, 11, 23), 22), "seed")
    data = json.loads(api(FakeRequest("GET", f"/plans/{plan['id']}/compliance"))[0])
    assert data["dated"] is True and data["plan_start"] == ""      # поле карточки — как было
    assert data["weeks"][0]["start"] == "2026-11-23"
    assert data["weeks"][-1]["start"] == "2027-04-19"


def test_plan_without_start_and_race_takes_the_year_from_its_creation(
        api, patched_api, fake_bucket, storage_module, monkeypatch):
    """#96, найдено на стенде #94: 13 недель с 19.10.2026 без старта и даты гонки,
    план создан 15.10.2026 — недели 4–11 больше не уезжают в 2025 год."""
    from datetime import date, datetime

    class Created(datetime):
        @classmethod
        def utcnow(cls):
            return datetime(2026, 10, 15, 9, 0)

    with monkeypatch.context() as m:
        m.setattr(storage_module, "datetime", Created)
        plan = patched_api.create_plan(fake_bucket, "u1", {"race_name": "Осень"})
    assert plan["created_at"].startswith("2026-10-15")
    patched_api.save_plan_weeks(fake_bucket, "u1", plan["id"], _dd_mm_weeks(date(2026, 10, 19), 13), "seed")
    data = json.loads(api(FakeRequest("GET", f"/plans/{plan['id']}/compliance"))[0])
    starts = [w["start"] for w in data["weeks"]]
    assert starts[3] == "2026-11-09" and starts[10] == "2026-12-28" and starts[12] == "2027-01-11"
    assert _save_run(api, id=1, date="2026-11-24")["plan_id"] == plan["id"]


def test_explicit_null_saves_a_run_without_a_plan(api, patched_api, fake_bucket):
    _dated_plan(patched_api, fake_bucket)
    assert _save_run(api, id=1, plan_id=None)["plan_id"] is None


def test_edit_unbinds_a_run_and_history_keeps_the_plan(api, patched_api, fake_bucket):
    plan_id = _dated_plan(patched_api, fake_bucket)
    _save_run(api, id=1)
    assert _save_run(api, id=1, plan_id=None, base_version=1)["plan_id"] is None

    history = json.loads(api(FakeRequest("GET", "/runs/1/history"))[0])
    assert [(v["version"], v["run"]["plan_id"]) for v in history["versions"]] == \
        [(2, None), (1, plan_id)]


def test_edit_without_plan_keeps_the_plan_and_reads_no_weeks(api, patched_api, fake_bucket,
                                                            storage_module, monkeypatch):
    """Правка с новой датой вне плана привязку не меняет и недели планов не
    читает: привязка по дате — только у новой пробежки."""
    plan_id = _dated_plan(patched_api, fake_bucket)
    _save_run(api, id=1)

    def no_weeks(*args):
        raise AssertionError("правка не должна читать недели планов")
    monkeypatch.setattr(storage_module, "read_plan_weeks", no_weeks)

    edited = _save_run(api, id=1, date="2026-09-10", dist=12.0, base_version=1)
    assert (edited["version"], edited["plan_id"]) == (2, plan_id)


# ── План против факта (#41) ───────────────────────────────────────────────────

def _seed_plan_with_runs(api, patched_api, fake_bucket, sub="u1"):
    """План на две недели с подписями по понедельникам и парой пробежек."""
    plan = patched_api.create_plan(fake_bucket, sub,
                                   {"race_name": "HM", "plan_start": "2026-08-17"})
    patched_api.save_plan_weeks(fake_bucket, sub, plan["id"], [
        {"w": 1, "start": "17.08", "mon": "10 км", "wed": "8 км", "sun": "16 км"},
        {"w": 2, "start": "24.08", "mon": "12 км", "wed": "интервалы 6×800м"},
    ], "seed")
    # id проставляем явно: h_runs_post выводит его из datetime.now() в
    # миллисекундах, и два подряд идущих POST получают один и тот же.
    api(FakeRequest("POST", "/", json_body={"id": 1, "date": "2026-08-17", "dist": 10.0}))
    api(FakeRequest("POST", "/", json_body={"id": 2, "date": "2026-08-19", "dist": 7.5}))
    return plan["id"]


def test_compliance_unknown_plan_is_404(api):
    body, code, _ = api(FakeRequest("GET", "/plans/no-such-plan/compliance"))
    assert code == 404 and "plan not found" in body


def test_compliance_matches_runs_to_the_right_week(api, patched_api, fake_bucket):
    plan_id = _seed_plan_with_runs(api, patched_api, fake_bucket)
    body, code, _ = api(FakeRequest("GET", f"/plans/{plan_id}/compliance"))
    assert code == 200
    data = json.loads(body)

    assert data["plan_id"] == plan_id
    assert data["anchor"] == "2026-08-17"
    assert data["anchor_source"] == "label"
    first, second = data["weeks"]
    assert first["planned_km"] == 34.0
    assert first["actual_km"] == 17.5
    assert second["actual_km"] == 0


def test_compliance_reports_day_statuses(api, patched_api, fake_bucket):
    plan_id = _seed_plan_with_runs(api, patched_api, fake_bucket)
    data = json.loads(api(FakeRequest("GET", f"/plans/{plan_id}/compliance"))[0])
    by_field = {d["field"]: d["status"] for d in data["weeks"][0]["days"]}
    assert by_field["mon"] == "done"        # 10 км по плану, 10 км в факте
    assert by_field["wed"] == "done"        # 8 км по плану, 7.5 в факте
    assert by_field["sun"] == "missed"      # длительная не сделана
    assert by_field["tue"] == "empty"


def test_compliance_hides_percentage_for_an_unparsed_week(api, patched_api, fake_bucket):
    plan_id = _seed_plan_with_runs(api, patched_api, fake_bucket)
    data = json.loads(api(FakeRequest("GET", f"/plans/{plan_id}/compliance"))[0])
    assert data["weeks"][0]["pct"] is not None      # неделя разобрана целиком
    assert data["weeks"][1]["pct"] is None          # «интервалы 6×800м»
    assert data["weeks"][1]["complete"] is False
    assert data["totals"]["pct"] is None            # и весь план вместе с ней


def test_compliance_ignores_runs_of_another_plan(api, patched_api, fake_bucket):
    plan_id = _seed_plan_with_runs(api, patched_api, fake_bucket)
    other = patched_api.create_plan(fake_bucket, "u1", {"race_name": "Другой"})
    api(FakeRequest("POST", "/", json_body={"id": 3, "date": "2026-08-18", "dist": 99.0,
                                            "plan_id": other["id"]}))
    data = json.loads(api(FakeRequest("GET", f"/plans/{plan_id}/compliance"))[0])
    assert data["weeks"][0]["actual_km"] == 17.5


def test_compliance_flags_an_undated_plan(api, patched_api, fake_bucket):
    """Ни подписи, ни plan_start — даты недель угаданы, факт по ним не кладём."""
    plan = patched_api.create_plan(fake_bucket, "u1", {"race_name": "Без дат"})
    patched_api.save_plan_weeks(fake_bucket, "u1", plan["id"],
                                [{"w": 1, "mon": "10 км"}], "seed")
    data = json.loads(api(FakeRequest("GET", f"/plans/{plan['id']}/compliance"))[0])
    assert data["anchor_source"] == "default"
    assert data["dated"] is False


def test_compliance_does_not_write_anything(api, patched_api, fake_bucket):
    """Производные величины считаются на чтении — новых версий возникать
    не должно (политика хранения из CLAUDE.md).

    Запрос идёт мимо фикстуры `api`: она на каждом вызове перерегистрирует
    пользователя и обновляет реестр, и эти записи — её, а не эндпоинта.
    Пользователь уже одобрен на этапе подготовки данных, verify_token
    подменён там же.
    """
    plan_id = _seed_plan_with_runs(api, patched_api, fake_bucket)
    before = dict(fake_bucket._store)
    body, code, _ = patched_api.handle_request(
        FakeRequest("GET", f"/plans/{plan_id}/compliance"))
    assert code == 200
    assert fake_bucket._store == before


def test_retired_advise_endpoints_are_gone(api):
    """Разовые рекомендации заменены диалогом (#46). Остался только
    предпросмотр контекста — на него смотрит кнопка в Профиле."""
    assert _status(api(FakeRequest("GET", "/advise"))) == 404
    assert _status(api(FakeRequest("POST", "/advise"))) == 404
    assert _status(api(FakeRequest("GET", "/advise/preview"))) == 200


def test_preview_shows_what_the_ai_coach_is_given(api, patched_api, fake_bucket):
    """Предпросмотр — это данные хода диалога, а не отдельный текст:
    разойтись с тем, что видит модель, он не может."""
    api(FakeRequest("POST", "/", json_body={"id": 9, "date": "2026-08-16", "dist": 12.5}))
    preview = json.loads(api(FakeRequest("GET", "/advise/preview"))[0])
    turn = patched_api.build_ai_turn(fake_bucket, "u1", {"run_id": None}, [])
    assert preview == {"prompt": turn["data"], "system_prompt": turn["instructions"]}
    assert "12.5км" in preview["prompt"]
    assert "беговой тренер" in preview["system_prompt"]
    assert "беговой тренер" not in preview["prompt"]


def test_advise_preview_includes_plan_compliance(api, patched_api, fake_bucket):
    """Выполнение плана доезжает до промпта (#41, фаза 4)."""
    _seed_plan_with_runs(api, patched_api, fake_bucket)
    body, code, _ = api(FakeRequest("GET", "/advise/preview"))
    assert code == 200
    text = json.loads(body)["prompt"]
    assert "Выполнение плана по неделям" in text
    assert "факт 17.5 км" in text


# ── Тренер (#44, фаза 1): роль и выбор тренера ───────────────────────────────

ADMIN = {"sub": "admin-sub", "email": "aabramov77@gmail.com"}


def _register(api, sub):
    """Первый запрос регистрирует пользователя, фикстура его одобряет."""
    assert _status(api(FakeRequest("GET", "/me"), sub=sub, email=f"{sub}@example.com")) == 200


def _make_coach(api, sub="c1"):
    _register(api, sub)
    body, code, _ = api(FakeRequest("POST", "/admin/users/coach",
                                    {"sub": sub, "is_coach": True}), **ADMIN)
    assert code == 200, body


def test_only_admin_assigns_coaches(api):
    _register(api, "c1")
    request = FakeRequest("POST", "/admin/users/coach", {"sub": "c1", "is_coach": True})
    assert _status(api(request)) == 403
    assert json.loads(api(FakeRequest("GET", "/coaches"))[0])["coaches"] == []


@pytest.mark.parametrize("payload", [
    {"is_coach": True},                       # кого?
    {"sub": "c1"},                            # назначить или снять?
    {"sub": "c1", "is_coach": "yes"},         # строка — не булево: «no» тоже truthy
])
def test_coach_flag_payload_is_validated(api, payload):
    _register(api, "c1")
    assert _status(api(FakeRequest("POST", "/admin/users/coach", payload), **ADMIN)) == 400


def test_coach_flag_for_unknown_user_is_404(api):
    request = FakeRequest("POST", "/admin/users/coach", {"sub": "ghost", "is_coach": True})
    assert _status(api(request, **ADMIN)) == 404


def test_athlete_picks_a_coach_and_me_reports_it(api):
    _make_coach(api)

    coaches = json.loads(api(FakeRequest("GET", "/coaches"))[0])["coaches"]
    assert coaches == [{"sub": "c1", "name": "Runner"}]

    body, code, _ = api(FakeRequest("POST", "/my/coach", {"coach_sub": "c1"}))
    assert code == 200 and json.loads(body)["coach"]["sub"] == "c1"

    me = json.loads(api(FakeRequest("GET", "/me"))[0])
    assert me["coach"] == {"sub": "c1", "name": "Runner"} and me["is_coach"] is False

    coach_me = json.loads(api(FakeRequest("GET", "/me"), sub="c1", email="c1@example.com")[0])
    assert coach_me["is_coach"] is True and coach_me["coach"] is None


def test_coach_is_not_offered_to_themselves(api):
    _make_coach(api)
    body, _, _ = api(FakeRequest("GET", "/coaches"), sub="c1", email="c1@example.com")
    assert json.loads(body)["coaches"] == []


@pytest.mark.parametrize("coach_sub,reason", [
    ("u2", "not_a_coach"),                    # обычный одобренный пользователь
    ("u1", "cannot_coach_yourself"),
    ("ghost", "not_a_coach"),
])
def test_cannot_pick_someone_who_is_not_a_coach(api, coach_sub, reason):
    _register(api, "u2")
    body, code, _ = api(FakeRequest("POST", "/my/coach", {"coach_sub": coach_sub}))
    assert code == 400 and json.loads(body)["error"] == reason
    assert json.loads(api(FakeRequest("GET", "/my/coach"))[0])["coach"] is None


def test_my_coach_post_requires_explicit_field(api):
    """Пустое тело не должно молча снимать тренера."""
    _make_coach(api)
    api(FakeRequest("POST", "/my/coach", {"coach_sub": "c1"}))
    assert _status(api(FakeRequest("POST", "/my/coach", {}))) == 400
    assert json.loads(api(FakeRequest("GET", "/my/coach"))[0])["coach"]["sub"] == "c1"


def test_athlete_drops_the_coach(api):
    _make_coach(api)
    api(FakeRequest("POST", "/my/coach", {"coach_sub": "c1"}))
    body, code, _ = api(FakeRequest("POST", "/my/coach", {"coach_sub": None}))
    assert code == 200 and json.loads(body)["coach"] is None


def test_revoked_coach_disappears_for_the_athlete(api):
    _make_coach(api)
    api(FakeRequest("POST", "/my/coach", {"coach_sub": "c1"}))
    api(FakeRequest("POST", "/admin/users/coach", {"sub": "c1", "is_coach": False}), **ADMIN)
    assert json.loads(api(FakeRequest("GET", "/my/coach"))[0])["coach"] is None
    assert json.loads(api(FakeRequest("GET", "/coaches"))[0])["coaches"] == []


# ── Тренер (#44, фаза 2): доступ к данным спортсмена ─────────────────────────
# Первое место в приложении, где один пользователь читает данные другого.
# Проверяется не столько «тренер видит», сколько «все остальные — нет».

COACH = {"sub": "c1", "email": "c1@example.com"}
FORBIDDEN = json.dumps({"error": "forbidden"})


def _coached(api, patched_api, fake_bucket):
    """Спортсмен u1 с планом и пробежками, его тренер c1. Возвращает plan_id."""
    plan_id = _seed_plan_with_runs(api, patched_api, fake_bucket)
    _make_coach(api)
    assert _status(api(FakeRequest("POST", "/my/coach", {"coach_sub": "c1"}))) == 200
    return plan_id


def _athlete_paths(plan_id, sub="u1"):
    base = f"/coach/athletes/{sub}"
    return [f"{base}/plans", f"{base}/plans/{plan_id}/weeks",
            f"{base}/plans/{plan_id}/compliance", f"{base}/runs",
            f"{base}/runs/1/details", f"{base}/load"]


def _assert_all_forbidden(api, plan_id, who, athlete="u1"):
    for path in ["/coach/athletes"] if athlete is None else _athlete_paths(plan_id, athlete):
        body, code, _ = api(FakeRequest("GET", path), **who)
        assert (code, body) == (403, FORBIDDEN), path


def _seed_run_details(fake_bucket, sub="u1", run_id=1):
    path = f"users/{sub}/runs/{run_id}/v1/details.json"
    fake_bucket.blob(path).upload_from_string(json.dumps({"laps": [{"lap": 1, "pace": "5:00"}]}))
    fake_bucket.blob(f"users/{sub}/runs/{run_id}/manifest.json").upload_from_string(
        json.dumps({"current_version": 1, "gcs_object_path": path}))


@pytest.mark.parametrize("method,path,handler_name", [
    ("GET", "/coach/athletes",                            "h_coach_athletes"),
    ("GET", "/coach/athletes/u-1/plans",                  "h_coach_plans"),
    ("GET", "/coach/athletes/u-1/plans/abc-1/weeks",      "h_coach_plan_weeks"),
    ("GET", "/coach/athletes/u-1/plans/abc-1/compliance", "h_coach_plan_compliance"),
    ("GET", "/coach/athletes/u-1/runs",                   "h_coach_runs"),
    ("GET", "/coach/athletes/u-1/runs/42/details",        "h_coach_run_details"),
    ("GET", "/coach/athletes/u-1/load",                   "h_coach_load"),
])
def test_coach_paths_resolve(api_module, method, path, handler_name):
    route, _, allow = api_module.match_route(path, method)
    assert allow is None and route[2].__name__ == handler_name


def test_coach_sees_what_the_athlete_sees(api, patched_api, fake_bucket):
    plan_id = _coached(api, patched_api, fake_bucket)
    _seed_run_details(fake_bucket)
    pairs = [("/plans", "plans"),
             (f"/plans/{plan_id}/weeks", f"plans/{plan_id}/weeks"),
             (f"/plans/{plan_id}/compliance", f"plans/{plan_id}/compliance"),
             ("/", "runs"),
             ("/runs/1/details", "runs/1/details")]
    for own_path, coach_tail in pairs:
        own_body, own_code, _ = api(FakeRequest("GET", own_path))
        body, code, _ = api(FakeRequest("GET", f"/coach/athletes/u1/{coach_tail}"), **COACH)
        assert (code, body) == (own_code, own_body) and code == 200, coach_tail


def test_coach_lists_only_own_athletes_without_emails(api, patched_api, fake_bucket):
    _coached(api, patched_api, fake_bucket)
    _register(api, "u2")                                  # без тренера
    body, code, _ = api(FakeRequest("GET", "/coach/athletes"), **COACH)
    assert code == 200
    assert json.loads(body) == {"athletes": [{"sub": "u1", "name": "Runner", "can_edit": True,
                                              "unread": 0}]}


def test_regular_user_is_not_a_coach(api, patched_api, fake_bucket):
    plan_id = _coached(api, patched_api, fake_bucket)
    _register(api, "u2")
    who = {"sub": "u2", "email": "u2@example.com"}
    _assert_all_forbidden(api, plan_id, who, athlete=None)
    _assert_all_forbidden(api, plan_id, who)


def test_coach_cannot_read_another_coachs_athlete(api, patched_api, fake_bucket):
    plan_id = _coached(api, patched_api, fake_bucket)
    _make_coach(api, "c2")
    _assert_all_forbidden(api, plan_id, {"sub": "c2", "email": "c2@example.com"})


def test_coach_cannot_read_users_who_did_not_choose_them(api, patched_api, fake_bucket):
    """Чужой спортсмен, человек без тренера и несуществующий sub отвечают
    одинаково — перебором идентификаторов ничего не узнать."""
    plan_id = _coached(api, patched_api, fake_bucket)
    _register(api, "u2")
    for sub in ("u2", "ghost", "admin-sub", "c1"):
        for path in _athlete_paths(plan_id, sub):
            body, code, _ = api(FakeRequest("GET", path), **COACH)
            assert (code, body) == (403, FORBIDDEN), path


def test_admin_has_no_backdoor_into_athlete_data(api, patched_api, fake_bucket):
    plan_id = _coached(api, patched_api, fake_bucket)
    _assert_all_forbidden(api, plan_id, ADMIN)


def test_access_ends_when_athlete_drops_the_coach(api, patched_api, fake_bucket):
    plan_id = _coached(api, patched_api, fake_bucket)
    api(FakeRequest("POST", "/my/coach", {"coach_sub": None}))
    _assert_all_forbidden(api, plan_id, COACH)
    assert json.loads(api(FakeRequest("GET", "/coach/athletes"), **COACH)[0]) == {"athletes": []}


def test_access_ends_when_admin_revokes_the_coach(api, patched_api, fake_bucket):
    plan_id = _coached(api, patched_api, fake_bucket)
    api(FakeRequest("POST", "/admin/users/coach", {"sub": "c1", "is_coach": False}), **ADMIN)
    _assert_all_forbidden(api, plan_id, COACH)
    _assert_all_forbidden(api, plan_id, COACH, athlete=None)


def test_rejected_athlete_is_no_longer_visible(api, patched_api, fake_bucket):
    plan_id = _coached(api, patched_api, fake_bucket)
    patched_api.set_user_status(fake_bucket, "u1", "rejected", "admin-sub")
    _assert_all_forbidden(api, plan_id, COACH)


def test_revocation_on_another_instance_is_immediate(api, patched_api, fake_bucket):
    """Кэш реестра этого инстанса ещё помнит связь, но доступ уже снят."""
    plan_id = _coached(api, patched_api, fake_bucket)
    assert _status(api(FakeRequest("GET", "/coach/athletes/u1/runs"), **COACH)) == 200

    blob = fake_bucket.blob("users/registry.json")
    remote = json.loads(blob.download_as_text())
    remote["users"]["u1"]["coach_sub"] = None
    blob.upload_from_string(json.dumps(remote))           # «соседний инстанс»

    _assert_all_forbidden(api, plan_id, COACH)


def test_coach_cannot_write_runs_or_delete_anything(api, patched_api, fake_bucket):
    """С #60 тренер правит планы — и только их: журнал, выполнение и детали
    пробежек по-прежнему только для чтения, удалять нельзя ничего."""
    plan_id = _coached(api, patched_api, fake_bucket)
    before = dict(fake_bucket._store)
    for path in _athlete_paths(plan_id):
        writable = path.endswith("/plans") or path.endswith("/weeks")
        methods = ("DELETE",) if writable else ("POST", "DELETE")
        for method in methods:
            assert _status(api(FakeRequest(method, path, {"weeks": []}), **COACH)) == 405, path
    assert {k: v for k, v in fake_bucket._store.items() if k.startswith("users/u1/")} == \
           {k: v for k, v in before.items() if k.startswith("users/u1/")}


# Всё, что тренер может записать в данные спортсмена. Новый маршрут записи под
# /coach/athletes должен попасть сюда осознанно — вместе с тестами доступа.
COACH_WRITE_ROUTES = {
    r"^/coach/athletes/([\w-]+)/plans$",
    r"^/coach/athletes/([\w-]+)/plans/([\w-]+)/meta$",
    r"^/coach/athletes/([\w-]+)/plans/([\w-]+)/weeks$",
    r"^/coach/athletes/([\w-]+)/chat$",
    r"^/coach/athletes/([\w-]+)/chat/read$",
}


def test_coach_writes_only_plans_and_chat(api_module):
    writes = {pattern for method, pattern, _, _ in routes(api_module)
              if pattern.startswith("^/coach/athletes") and method != "GET"}
    assert writes == COACH_WRITE_ROUTES
    for method, pattern, _, _ in routes(api_module):
        if pattern.startswith("^/coach/athletes"):
            assert method in ("GET", "POST"), f"{method} {pattern}"


@pytest.mark.parametrize("tail", ["profile", "profile/history", "races", "advise",
                                  "ai-coach/threads"])
def test_profile_and_the_rest_stay_private(api, patched_api, fake_bucket, tail):
    """Тренеру открыты планы и журнал. Вес, пульс, травмы, старты и советы ИИ
    не отдаёт ни один маршрут."""
    _coached(api, patched_api, fake_bucket)
    assert _status(api(FakeRequest("GET", f"/coach/athletes/u1/{tail}"), **COACH)) == 404


def test_run_hidden_by_athlete_is_hidden_from_the_coach(api, patched_api, fake_bucket):
    _coached(api, patched_api, fake_bucket)
    _seed_run_details(fake_bucket)
    assert _status(api(FakeRequest("GET", "/coach/athletes/u1/runs/1/details"), **COACH)) == 200

    assert _status(api(FakeRequest("DELETE", "/", args={"id": "1"}))) == 200
    runs = json.loads(api(FakeRequest("GET", "/coach/athletes/u1/runs"), **COACH)[0])
    assert [r["id"] for r in runs] == [2]
    assert _status(api(FakeRequest("GET", "/coach/athletes/u1/runs/1/details"), **COACH)) == 404


def test_coach_gets_404_for_unknown_plan_of_own_athlete(api, patched_api, fake_bucket):
    _coached(api, patched_api, fake_bucket)
    for tail in ("weeks", "compliance", "weather"):
        path = f"/coach/athletes/u1/plans/no-such-plan/{tail}"
        assert _status(api(FakeRequest("GET", path), **COACH)) == 404


# ── Тренер (#44, фаза 3): чат ────────────────────────────────────────────────

MY_CHAT = "/my/coach/chat"
COACH_CHAT = "/coach/athletes/u1/chat"


def _send(api, path, text, **who):
    body, code, _ = api(FakeRequest("POST", path, {"text": text}), **who)
    assert code == 201, body
    return json.loads(body)["message"]


def _chat(api, path, args=None, **who):
    body, code, _ = api(FakeRequest("GET", path, args=args), **who)
    assert code == 200, body
    return json.loads(body)


@pytest.mark.parametrize("method,path,handler_name", [
    ("GET",  "/my/coach/chat",                  "h_my_chat_get"),
    ("POST", "/my/coach/chat",                  "h_my_chat_post"),
    ("POST", "/my/coach/chat/read",             "h_my_chat_read"),
    ("GET",  "/coach/athletes/u-1/chat",        "h_coach_chat_get"),
    ("POST", "/coach/athletes/u-1/chat",        "h_coach_chat_post"),
    ("POST", "/coach/athletes/u-1/chat/read",   "h_coach_chat_read"),
])
def test_chat_paths_resolve(api_module, method, path, handler_name):
    route, _, allow = api_module.match_route(path, method)
    assert allow is None and route[2].__name__ == handler_name


def test_athlete_and_coach_talk_in_one_thread(api, patched_api, fake_bucket):
    _coached(api, patched_api, fake_bucket)
    _send(api, MY_CHAT, "Как бежать воскресенье?")
    _send(api, COACH_CHAT, "Спокойно, по пульсу", **COACH)
    _send(api, MY_CHAT, "Понял")

    seen_by_athlete = _chat(api, MY_CHAT)["messages"]
    seen_by_coach = _chat(api, COACH_CHAT, **COACH)["messages"]
    assert seen_by_athlete == seen_by_coach
    assert [(m["from_role"], m["text"]) for m in seen_by_coach] == [
        ("athlete", "Как бежать воскресенье?"),
        ("coach", "Спокойно, по пульсу"),
        ("athlete", "Понял"),
    ]
    assert [m["from_sub"] for m in seen_by_coach] == ["u1", "c1", "u1"]


def test_unread_reaches_both_sides_and_clears_on_read(api, patched_api, fake_bucket):
    _coached(api, patched_api, fake_bucket)
    last = _send(api, MY_CHAT, "вопрос")

    athletes = _chat(api, "/coach/athletes", **COACH)["athletes"]
    assert athletes == [{"sub": "u1", "name": "Runner", "can_edit": True, "unread": 1}]
    assert _chat(api, "/my/coach")["unread"] == 0          # своё — не непрочитанное

    body, code, _ = api(FakeRequest("POST", COACH_CHAT + "/read", {"last_id": last["id"]}), **COACH)
    assert code == 200 and json.loads(body) == {"unread": 0}
    assert _chat(api, "/coach/athletes", **COACH)["athletes"][0]["unread"] == 0

    _send(api, COACH_CHAT, "ответ", **COACH)
    assert _chat(api, "/my/coach")["unread"] == 1
    body, _, _ = api(FakeRequest("POST", MY_CHAT + "/read", {}))
    assert json.loads(body) == {"unread": 0}


def test_chat_polls_with_after_cursor(api, patched_api, fake_bucket):
    _coached(api, patched_api, fake_bucket)
    first = _send(api, MY_CHAT, "раз")
    assert _chat(api, COACH_CHAT, {"after": first["id"]}, **COACH)["messages"] == []
    _send(api, MY_CHAT, "два")
    fresh = _chat(api, COACH_CHAT, {"after": first["id"]}, **COACH)["messages"]
    assert [m["text"] for m in fresh] == ["два"]


@pytest.mark.parametrize("payload", [{}, {"text": ""}, {"text": "   "}, {"text": "я" * 2001}])
def test_chat_rejects_bad_messages(api, patched_api, fake_bucket, payload):
    _coached(api, patched_api, fake_bucket)
    assert _status(api(FakeRequest("POST", MY_CHAT, payload))) == 400
    assert _status(api(FakeRequest("POST", COACH_CHAT, payload), **COACH)) == 400
    assert _chat(api, MY_CHAT)["messages"] == []


def test_chat_rejects_bad_cursor(api, patched_api, fake_bucket):
    _coached(api, patched_api, fake_bucket)
    for args in ({"after": "../registry"}, {"before": "x"}):
        assert _status(api(FakeRequest("GET", MY_CHAT, args=args))) == 400
    assert _status(api(FakeRequest("POST", MY_CHAT + "/read", {"last_id": "x"}))) == 400


def test_athlete_without_coach_has_no_chat(api):
    for request in (FakeRequest("GET", MY_CHAT),
                    FakeRequest("POST", MY_CHAT, {"text": "есть кто?"}),
                    FakeRequest("POST", MY_CHAT + "/read", {})):
        body, code, _ = api(request)
        assert code == 409 and json.loads(body) == {"error": "no_coach"}


def test_outsiders_cannot_read_or_write_the_thread(api, patched_api, fake_bucket):
    _coached(api, patched_api, fake_bucket)
    _send(api, MY_CHAT, "личное")
    _make_coach(api, "c2")
    _register(api, "u2")
    outsiders = [{"sub": "c2", "email": "c2@example.com"},
                 {"sub": "u2", "email": "u2@example.com"}, ADMIN]
    for who in outsiders:
        for request in (FakeRequest("GET", COACH_CHAT),
                        FakeRequest("POST", COACH_CHAT, {"text": "влез"}),
                        FakeRequest("POST", COACH_CHAT + "/read", {})):
            body, code, _ = api(request, **who)
            assert (code, body) == (403, FORBIDDEN), who
    assert [m["text"] for m in _chat(api, MY_CHAT)["messages"]] == ["личное"]


def test_coach_cannot_write_into_the_thread_as_the_athlete(api, patched_api, fake_bucket):
    """У тренера нет своего тренера: его /my/coach/chat — не ветка спортсмена."""
    _coached(api, patched_api, fake_bucket)
    assert _status(api(FakeRequest("POST", MY_CHAT, {"text": "я спортсмен"}), **COACH)) == 409
    sent = _send(api, COACH_CHAT, "я тренер", **COACH)
    assert sent["from_role"] == "coach" and sent["from_sub"] == "c1"


def test_changing_coach_starts_a_new_thread(api, patched_api, fake_bucket):
    """Прежний тренер теряет ветку, новый её не получает: у него своя, пустая."""
    _coached(api, patched_api, fake_bucket)
    _send(api, MY_CHAT, "первому тренеру")
    _make_coach(api, "c2")
    second = {"sub": "c2", "email": "c2@example.com"}
    assert _status(api(FakeRequest("POST", "/my/coach", {"coach_sub": "c2"}))) == 200

    assert _status(api(FakeRequest("GET", COACH_CHAT), **COACH)) == 403
    assert _status(api(FakeRequest("POST", COACH_CHAT, {"text": "ещё тут?"}), **COACH)) == 403
    assert _chat(api, COACH_CHAT, **second)["messages"] == []
    assert _chat(api, MY_CHAT)["messages"] == []

    _send(api, MY_CHAT, "второму тренеру")
    assert [m["text"] for m in _chat(api, COACH_CHAT, **second)["messages"]] == ["второму тренеру"]
    # старая ветка не удалена — политика хранилища запрещает физическое удаление
    assert any("coach_chat/c1/m/" in name for name in fake_bucket._store)


def test_returning_to_a_coach_brings_the_old_thread_back(api, patched_api, fake_bucket):
    _coached(api, patched_api, fake_bucket)
    _send(api, MY_CHAT, "до паузы")
    api(FakeRequest("POST", "/my/coach", {"coach_sub": None}))
    assert _status(api(FakeRequest("GET", MY_CHAT))) == 409
    api(FakeRequest("POST", "/my/coach", {"coach_sub": "c1"}))
    assert [m["text"] for m in _chat(api, COACH_CHAT, **COACH)["messages"]] == ["до паузы"]


def test_chat_ends_when_the_coach_is_revoked(api, patched_api, fake_bucket):
    _coached(api, patched_api, fake_bucket)
    api(FakeRequest("POST", "/admin/users/coach", {"sub": "c1", "is_coach": False}), **ADMIN)
    assert _status(api(FakeRequest("POST", MY_CHAT, {"text": "алло"}))) == 409
    assert _status(api(FakeRequest("GET", COACH_CHAT), **COACH)) == 403


# ── Тренер (#60): правка планов спортсмена ───────────────────────────────────
# Первое место, где один пользователь пишет в данные другого. Как и в #44,
# проверяется прежде всего, что все остальные не могут.

COACH_PLANS = "/coach/athletes/u1/plans"
EDIT_FORBIDDEN = json.dumps({"error": "edit_not_allowed"})
PLAN_EDIT = "/my/coach/plan-edit"


def _coach_writes(plan_id, athlete="u1"):
    """Каждый маршрут записи тренера с телом, которое прошло бы проверку."""
    base = f"/coach/athletes/{athlete}/plans"
    return [(base, {"race_name": "Осенний марафон", "weeks": W1}),
            (f"{base}/{plan_id}/meta", {"target_time": "1:35"}),
            (f"{base}/{plan_id}/weeks", {"weeks": W2, "base_version": 1})]


def _athlete_store(fake_bucket, athlete="u1"):
    return {k: v for k, v in fake_bucket._store.items() if k.startswith(f"users/{athlete}/")}


def _assert_writes_refused(api, fake_bucket, plan_id, who, expected=FORBIDDEN, athlete="u1"):
    before = _athlete_store(fake_bucket, athlete)
    for path, body in _coach_writes(plan_id, athlete):
        got, code, _ = api(FakeRequest("POST", path, body), **who)
        assert (code, got) == (403, expected), path
    assert _athlete_store(fake_bucket, athlete) == before


def _stored_json(fake_bucket, path):
    return json.loads(fake_bucket._store[path])


def _manifest(fake_bucket, plan_id, athlete="u1"):
    return _stored_json(fake_bucket, f"users/{athlete}/plans/{plan_id}/manifest.json")


def _index(fake_bucket, athlete="u1"):
    return _stored_json(fake_bucket, f"users/{athlete}/plans/index.json")


@pytest.mark.parametrize("method,path,handler_name", [
    ("POST", "/coach/athletes/u-1/plans",                  "h_coach_plan_create"),
    ("POST", "/coach/athletes/u-1/plans/abc-1/meta",       "h_coach_plan_meta"),
    ("POST", "/coach/athletes/u-1/plans/abc-1/weeks",      "h_coach_plan_weeks_post"),
    ("GET",  "/coach/athletes/u-1/plans/abc-1/history",    "h_coach_plan_history"),
    ("GET",  "/plans/abc-1/history",                       "h_plan_history"),
    ("POST", "/my/coach/plan-edit",                        "h_my_coach_plan_edit"),
])
def test_coach_plan_paths_resolve(api_module, method, path, handler_name):
    route, _, allow = api_module.match_route(path, method)
    assert allow is None and route[2].__name__ == handler_name


def test_coach_edits_the_weeks_of_an_athletes_plan(api, patched_api, fake_bucket):
    plan_id = _coached(api, patched_api, fake_bucket)
    seen = _chat(api, f"{COACH_PLANS}/{plan_id}/weeks", {"meta": "1"}, **COACH)
    assert (seen["plan_id"], seen["version"]) == (plan_id, 1)

    body, code, _ = api(FakeRequest("POST", f"{COACH_PLANS}/{plan_id}/weeks",
                                    {"weeks": W2, "base_version": 1,
                                     "change_reason": "Длительную сократил"}), **COACH)
    assert code == 201
    assert json.loads(body)["version"] == 2 and json.loads(body)["notified"] is True

    # спортсмен видит ровно то, что записал тренер
    own = _plan_meta(api, f"/plans/{plan_id}/weeks")
    assert own == {"plan_id": plan_id, "version": 2, "weeks": W2}
    manifest = _manifest(fake_bucket, plan_id)
    assert manifest["author"] == {"role": "coach", "sub": "c1"}
    assert manifest["created_by"] == "c1@example.com"
    assert manifest["change_reason"] == "Длительную сократил"
    version = _stored_json(fake_bucket, manifest["gcs_object_path"])
    assert version["author"] == {"role": "coach", "sub": "c1"}
    assert version["supersedes_version"] == 1
    # прежняя версия цела
    assert _versions(fake_bucket, plan_id) == [1, 2]


def test_coach_write_needs_the_version_it_was_based_on(api, patched_api, fake_bucket):
    plan_id = _coached(api, patched_api, fake_bucket)
    path = f"{COACH_PLANS}/{plan_id}/weeks"
    for body in ({"weeks": W2}, {"weeks": W2, "base_version": None}):
        got, code, _ = api(FakeRequest("POST", path, body), **COACH)
        assert code == 400 and "base_version" in got
    for bad in ("1", 1.5, True, -1):
        got, code, _ = api(FakeRequest("POST", path, {"weeks": W2, "base_version": bad}), **COACH)
        assert code == 400 and "base_version" in got
    assert _status(api(FakeRequest("POST", path, {"base_version": 1}), **COACH)) == 400
    assert _versions(fake_bucket, plan_id) == [1]


def test_coach_and_athlete_do_not_overwrite_each_other(api, patched_api, fake_bucket):
    plan_id = _coached(api, patched_api, fake_bucket)
    # спортсмен сохранил свою правку, пока у тренера был открыт редактор
    assert _status(api(FakeRequest("POST", f"/plans/{plan_id}/weeks",
                                   {"weeks": W3, "base_version": 1}))) == 201
    before = _plan_objects(fake_bucket, plan_id)

    body, code, _ = api(FakeRequest("POST", f"{COACH_PLANS}/{plan_id}/weeks",
                                    {"weeks": W2, "base_version": 1}), **COACH)
    assert code == 409 and json.loads(body) == {"error": "plan_stale"}
    assert _plan_objects(fake_bucket, plan_id) == before
    assert _manifest(fake_bucket, plan_id)["author"] == {"role": "athlete", "sub": "u1"}

    # и наоборот: правка тренера делает устаревшим открытый конструктор спортсмена
    assert _status(api(FakeRequest("POST", f"{COACH_PLANS}/{plan_id}/weeks",
                                   {"weeks": W2, "base_version": 2}), **COACH)) == 201
    body, code, _ = api(FakeRequest("POST", "/plan", {"weeks": W1, "base_plan_id": plan_id,
                                                     "base_version": 2}))
    assert code == 409 and _plan_meta(api)["weeks"] == W2


def test_coach_creates_a_plan_without_taking_over_the_active_one(api, patched_api, fake_bucket):
    plan_id = _coached(api, patched_api, fake_bucket)
    body, code, _ = api(FakeRequest("POST", COACH_PLANS,
                                    {"race_name": "Осенний марафон", "race_date": "2026-11-01",
                                     "weeks": W1, "change_reason": "План на осень"}), **COACH)
    assert code == 201
    created = json.loads(body)
    new_id = created["plan"]["id"]
    assert created["version"] == 1 and created["notified"] is True
    assert created["plan"]["created_by_role"] == "coach"
    assert created["plan"]["created_by_sub"] == "c1"

    index = json.loads(api(FakeRequest("GET", "/plans"))[0])
    assert index["active_plan_id"] == plan_id                 # какой план вести — решает спортсмен
    assert [p["id"] for p in index["plans"]] == [plan_id, new_id]
    assert _plan_meta(api, f"/plans/{new_id}/weeks") == {"plan_id": new_id, "version": 1,
                                                          "weeks": W1}
    assert _manifest(fake_bucket, new_id)["author"] == {"role": "coach", "sub": "c1"}
    assert _manifest(fake_bucket, new_id)["change_reason"] == "План на осень"


def test_coach_plan_becomes_active_when_the_athlete_has_none(api, patched_api, fake_bucket):
    _make_coach(api)
    assert _status(api(FakeRequest("POST", "/my/coach", {"coach_sub": "c1"}))) == 200
    body, code, _ = api(FakeRequest("POST", COACH_PLANS, {"race_name": "Первый старт"}), **COACH)
    assert code == 201 and json.loads(body)["version"] == 0      # недель не прислали
    plan_id = json.loads(body)["plan"]["id"]
    assert json.loads(api(FakeRequest("GET", "/plans"))[0])["active_plan_id"] == plan_id
    assert not _plan_objects(fake_bucket, plan_id)               # версий недель нет


def test_coach_plan_card_is_validated(api, patched_api, fake_bucket):
    plan_id = _coached(api, patched_api, fake_bucket)
    before = _athlete_store(fake_bucket)
    for path, body, field in [(COACH_PLANS, {"race_name": ["x"]}, "race_name"),
                              (COACH_PLANS, {"race_name": "A", "weeks": "строка"}, "weeks"),
                              (f"{COACH_PLANS}/{plan_id}/meta", {"plan_start": True}, "plan_start"),
                              (f"{COACH_PLANS}/{plan_id}/weeks",
                               {"weeks": [{"w": True}], "base_version": 1}, "weeks[0].w")]:
        got, code, _ = api(FakeRequest("POST", path, body), **COACH)
        assert code == 400 and field in json.loads(got)["fields"], path
    assert _athlete_store(fake_bucket) == before


def test_coach_edits_the_race_card(api, patched_api, fake_bucket):
    plan_id = _coached(api, patched_api, fake_bucket)
    body, code, _ = api(FakeRequest("POST", f"{COACH_PLANS}/{plan_id}/meta",
                                    {"target_time": "1:35"}), **COACH)
    assert code == 200
    plan = json.loads(body)["plan"]
    assert (plan["race_name"], plan["target_time"]) == ("HM", "1:35")   # меняется только пришедшее
    assert (plan["updated_by_role"], plan["updated_by_sub"]) == ("coach", "c1")
    own = json.loads(api(FakeRequest("GET", "/plans"))[0])["plans"][0]
    assert own["target_time"] == "1:35"


def test_unchanged_race_card_is_not_reported_as_a_change(api, patched_api, fake_bucket):
    """Форма шлёт все поля: «Сохранить» без правок не пишет событие и не шлёт
    спортсмену «Тренер изменил карточку»."""
    plan_id = _coached(api, patched_api, fake_bucket)
    card = {"race_name": "HM", "race_date": "", "target_time": "", "plan_start": "2026-08-17"}
    before = _athlete_store(fake_bucket)
    body, code, _ = api(FakeRequest("POST", f"{COACH_PLANS}/{plan_id}/meta", card), **COACH)
    assert code == 200 and json.loads(body)["changed"] is False
    assert json.loads(body)["notified"] is False
    assert _athlete_store(fake_bucket) == before
    assert _chat(api, MY_CHAT)["messages"] == []


def test_failed_weeks_write_does_not_leave_an_empty_plan(api, patched_api, fake_bucket,
                                                         monkeypatch):
    plan_id = _coached(api, patched_api, fake_bucket)

    def broken(*args, **kwargs):
        raise RuntimeError("GCS недоступен")

    monkeypatch.setattr(patched_api, "save_plan_weeks", broken)
    body, code, _ = api(FakeRequest("POST", COACH_PLANS,
                                    {"race_name": "Осень", "weeks": W1}), **COACH)
    assert code == 500
    index = json.loads(api(FakeRequest("GET", "/plans"))[0])
    created = [p for p in index["plans"] if p["id"] != plan_id]
    # план остался только логически удалённым — повтор не даст двух одноимённых
    assert len(created) == 1 and created[0]["archived"] is True
    assert index["active_plan_id"] == plan_id
    assert _chat(api, MY_CHAT)["messages"] == []


def test_plans_index_contention_is_a_retryable_503(api, patched_api, fake_bucket, monkeypatch):
    _coached(api, patched_api, fake_bucket)

    def busy(*args, **kwargs):
        raise patched_api.PlansIndexBusy()

    monkeypatch.setattr(patched_api, "create_plan", busy)
    for who, path in (({}, "/plans"), (COACH, COACH_PLANS)):
        body, code, _ = api(FakeRequest("POST", path, {"race_name": "X"}), **who)
        assert (code, json.loads(body)) == (503, {"error": "plans_busy"}), path


def test_coach_cannot_edit_unknown_or_archived_plans(api, patched_api, fake_bucket):
    plan_id = _coached(api, patched_api, fake_bucket)
    for tail, body in (("meta", {"target_time": "1:35"}), ("weeks", {"weeks": W2, "base_version": 1})):
        path = f"{COACH_PLANS}/no-such-plan/{tail}"
        assert _status(api(FakeRequest("POST", path, body), **COACH)) == 404

    assert _status(api(FakeRequest("POST", f"/plans/{plan_id}/archive"))) == 200
    before = _athlete_store(fake_bucket)
    for tail, body in (("meta", {"target_time": "1:35"}), ("weeks", {"weeks": W2, "base_version": 1})):
        path = f"{COACH_PLANS}/{plan_id}/{tail}"
        assert _status(api(FakeRequest("POST", path, body), **COACH)) == 404
    assert _athlete_store(fake_bucket) == before


def test_coach_has_no_say_in_the_active_plan_or_the_archive(api, patched_api, fake_bucket):
    plan_id = _coached(api, patched_api, fake_bucket)
    for path in (f"{COACH_PLANS}/active", f"{COACH_PLANS}/{plan_id}/archive"):
        assert _status(api(FakeRequest("POST", path, {"plan_id": plan_id}), **COACH)) == 404


def test_nobody_else_writes_into_the_athletes_plans(api, patched_api, fake_bucket):
    plan_id = _coached(api, patched_api, fake_bucket)
    _make_coach(api, "c2")
    _register(api, "u2")
    for who in ({"sub": "c2", "email": "c2@example.com"},     # чужой тренер
                {"sub": "u2", "email": "u2@example.com"},     # не тренер
                ADMIN):                                        # у админа чёрного хода нет
        _assert_writes_refused(api, fake_bucket, plan_id, who)


def test_coach_cannot_write_to_users_who_did_not_choose_them(api, patched_api, fake_bucket):
    """Чужой спортсмен, человек без тренера и несуществующий sub отвечают
    одинаково — и на запись тоже."""
    plan_id = _coached(api, patched_api, fake_bucket)
    _register(api, "u2")
    for sub in ("u2", "ghost", "admin-sub", "c1"):
        _assert_writes_refused(api, fake_bucket, plan_id, COACH, athlete=sub)


def test_write_access_ends_with_the_link(api, patched_api, fake_bucket):
    plan_id = _coached(api, patched_api, fake_bucket)
    api(FakeRequest("POST", "/my/coach", {"coach_sub": None}))
    _assert_writes_refused(api, fake_bucket, plan_id, COACH)

    api(FakeRequest("POST", "/my/coach", {"coach_sub": "c1"}))
    api(FakeRequest("POST", "/admin/users/coach", {"sub": "c1", "is_coach": False}), **ADMIN)
    _assert_writes_refused(api, fake_bucket, plan_id, COACH)


def test_athlete_switches_plan_editing_off_and_on(api, patched_api, fake_bucket):
    plan_id = _coached(api, patched_api, fake_bucket)
    assert _chat(api, "/my/coach")["can_edit_plans"] is True          # по умолчанию включено

    body, code, _ = api(FakeRequest("POST", PLAN_EDIT, {"allow": False}))
    assert code == 200 and json.loads(body) == {"can_edit_plans": False}
    assert _chat(api, "/my/coach")["can_edit_plans"] is False
    assert _chat(api, "/coach/athletes", **COACH)["athletes"][0]["can_edit"] is False

    _assert_writes_refused(api, fake_bucket, plan_id, COACH, expected=EDIT_FORBIDDEN)
    # смотреть тренер по-прежнему может
    for path in _athlete_paths(plan_id) + [f"{COACH_PLANS}/{plan_id}/history"]:
        assert _status(api(FakeRequest("GET", path), **COACH)) in (200, 404), path
    assert _status(api(FakeRequest("GET", f"{COACH_PLANS}/{plan_id}/weeks"), **COACH)) == 200

    assert json.loads(api(FakeRequest("POST", PLAN_EDIT, {"allow": True}))[0]) == \
           {"can_edit_plans": True}
    assert _status(api(FakeRequest("POST", f"{COACH_PLANS}/{plan_id}/meta",
                                   {"target_time": "1:35"}), **COACH)) == 200


@pytest.mark.parametrize("payload", [{}, {"allow": "no"}, {"allow": 0}, {"allow": None}])
def test_plan_edit_switch_payload_is_validated(api, patched_api, fake_bucket, payload):
    _coached(api, patched_api, fake_bucket)
    assert _status(api(FakeRequest("POST", PLAN_EDIT, payload))) == 400
    assert _chat(api, "/my/coach")["can_edit_plans"] is True


def test_plan_edit_switch_needs_a_coach(api):
    body, code, _ = api(FakeRequest("POST", PLAN_EDIT, {"allow": False}))
    assert code == 409 and json.loads(body) == {"error": "no_coach"}


def test_new_coach_starts_with_the_default(api, patched_api, fake_bucket):
    """Разрешение давалось конкретному тренеру: новому — снова по умолчанию."""
    plan_id = _coached(api, patched_api, fake_bucket)
    api(FakeRequest("POST", PLAN_EDIT, {"allow": False}))
    _make_coach(api, "c2")
    body, _, _ = api(FakeRequest("POST", "/my/coach", {"coach_sub": "c2"}))
    assert json.loads(body)["can_edit_plans"] is True
    assert _status(api(FakeRequest("POST", f"/coach/athletes/u1/plans/{plan_id}/meta",
                                   {"target_time": "1:35"}),
                       sub="c2", email="c2@example.com")) == 200


def test_switching_off_on_another_instance_is_immediate(api, patched_api, fake_bucket):
    plan_id = _coached(api, patched_api, fake_bucket)
    assert _chat(api, "/coach/athletes", **COACH)["athletes"][0]["can_edit"] is True

    blob = fake_bucket.blob("users/registry.json")
    remote = json.loads(blob.download_as_text())
    remote["users"]["u1"]["coach_plan_edit"] = False
    blob.upload_from_string(json.dumps(remote))           # «соседний инстанс»

    _assert_writes_refused(api, fake_bucket, plan_id, COACH, expected=EDIT_FORBIDDEN)


def test_athlete_hears_about_every_coach_change_in_the_chat(api, patched_api, fake_bucket):
    plan_id = _coached(api, patched_api, fake_bucket)
    api(FakeRequest("POST", f"{COACH_PLANS}/{plan_id}/weeks",
                    {"weeks": W2, "base_version": 1, "change_reason": "Меньше объёма"}), **COACH)
    api(FakeRequest("POST", f"{COACH_PLANS}/{plan_id}/meta", {"target_time": "1:35"}), **COACH)
    created = json.loads(api(FakeRequest("POST", COACH_PLANS, {"race_name": "Осень"}), **COACH)[0])

    messages = _chat(api, MY_CHAT)["messages"]
    assert [(m["from_role"], m["text"]) for m in messages] == [
        ("coach", "Тренер изменил план «HM»: Меньше объёма"),
        ("coach", "Тренер изменил карточку гонки плана «HM»"),
        ("coach", "Тренер создал план «Осень»"),
    ]
    assert [(m["kind"], m["change"], m["plan_id"]) for m in messages] == [
        ("plan_change", "weeks", plan_id), ("plan_change", "meta", plan_id),
        ("plan_change", "create", created["plan"]["id"])]
    assert messages[0]["plan_version"] == 2 and "plan_version" not in messages[1]
    assert _chat(api, "/my/coach")["unread"] == 3
    assert _chat(api, "/coach/athletes", **COACH)["athletes"][0]["unread"] == 0


def test_chat_failure_does_not_undo_the_change(api, patched_api, fake_bucket, monkeypatch):
    plan_id = _coached(api, patched_api, fake_bucket)

    def broken(*args, **kwargs):
        raise RuntimeError("GCS недоступен")

    monkeypatch.setattr(patched_api, "notify_plan_change", broken)
    body, code, _ = api(FakeRequest("POST", f"{COACH_PLANS}/{plan_id}/weeks",
                                    {"weeks": W2, "base_version": 1}), **COACH)
    assert code == 201 and json.loads(body)["notified"] is False
    assert _plan_meta(api)["weeks"] == W2


def test_plan_history_shows_who_changed_what(api, patched_api, fake_bucket):
    plan_id = _coached(api, patched_api, fake_bucket)
    api(FakeRequest("POST", f"/plans/{plan_id}/weeks",
                    {"weeks": W2, "base_version": 1, "change_reason": "manual edit"}))
    api(FakeRequest("POST", f"{COACH_PLANS}/{plan_id}/weeks",
                    {"weeks": W3, "base_version": 2, "change_reason": "Сдвинул длительную"}),
        **COACH)

    body, code, _ = api(FakeRequest("GET", f"/plans/{plan_id}/history"))
    assert code == 200
    history = json.loads(body)
    assert history["plan_id"] == plan_id and history["has_more"] is False
    assert [(v["version"], v["author_role"], v["author_sub"], v["change_reason"])
            for v in history["versions"]] == [
        (3, "coach", "c1", "Сдвинул длительную"),
        (2, "athlete", "u1", "manual edit"),
        (1, "athlete", "u1", "seed"),            # до #60 автора не писали
    ]
    assert "@" not in body                         # почты авторов история не раскрывает
    # тренер видит ту же историю
    coach_body, coach_code, _ = api(FakeRequest("GET", f"{COACH_PLANS}/{plan_id}/history"),
                                    **COACH)
    assert (coach_code, coach_body) == (200, body)


def test_plan_history_of_an_unknown_plan_is_404(api, patched_api, fake_bucket):
    _coached(api, patched_api, fake_bucket)
    assert _status(api(FakeRequest("GET", "/plans/no-such-plan/history"))) == 404
    assert _status(api(FakeRequest("GET", f"{COACH_PLANS}/no-such-plan/history"), **COACH)) == 404


def test_plan_history_is_closed_to_outsiders(api, patched_api, fake_bucket):
    plan_id = _coached(api, patched_api, fake_bucket)
    _make_coach(api, "c2")
    body, code, _ = api(FakeRequest("GET", f"{COACH_PLANS}/{plan_id}/history"),
                        sub="c2", email="c2@example.com")
    assert (code, body) == (403, FORBIDDEN)


def test_own_writes_are_signed_by_the_athlete(api, patched_api, fake_bucket):
    plan_id = _new_plan(api, patched_api, fake_bucket)
    api(FakeRequest("POST", "/plan", {"weeks": W2, "base_version": 1}))
    assert _manifest(fake_bucket, plan_id)["author"] == {"role": "athlete", "sub": "u1"}
    created = json.loads(api(FakeRequest("POST", "/plans", {"race_name": "Свой"}))[0])
    assert (created["created_by_role"], created["created_by_sub"]) == ("athlete", "u1")


# ── Нагрузка (#66) ────────────────────────────────────────────────────────────

def _recent(days_ago):
    return (date.today() - timedelta(days=days_ago)).isoformat()


def _post_run(api, run_id, days_ago, **who):
    body = {"id": run_id, "date": _recent(days_ago), "dist": 8.0, "time": "40:00",
            "pace": "5:00", "hr": 140, "type": "easy"}
    assert _status(api(FakeRequest("POST", "/", json_body=body), **who)) == 201


def test_load_counts_only_own_runs(api):
    other = {"sub": "u2", "email": "u2@example.com"}
    _post_run(api, 1, 3)
    _post_run(api, 2, 10, **other)
    mine = json.loads(api(FakeRequest("GET", "/load"))[0])
    theirs = json.loads(api(FakeRequest("GET", "/load"), **other)[0])
    assert list(mine["runs"]) == ["1"] and list(theirs["runs"]) == ["2"]


def test_load_without_profile_says_what_is_missing(api):
    _post_run(api, 1, 3)
    load = json.loads(api(FakeRequest("GET", "/load"))[0])
    assert load["internal"]["method"] is None and load["external"]["method"] is None
    assert all(w["int"] is None and w["ext"] is None for w in load["weeks"])
    assert load["runs"]["1"] == {"int": None, "int_est": False, "ext": None, "ext_est": False}


def test_profile_get_returns_the_threshold_estimate(api):
    race = {"name": "Осенний 10К", "date": _recent(20), "dist_label": "10km", "time": "45:30"}
    assert _status(api(FakeRequest("POST", "/races", race))) == 201
    derived = json.loads(api(FakeRequest("GET", "/profile"))[0])["derived"]
    assert derived["threshold_pace_auto"]["pace_sec"] == 277
    assert (derived["threshold_pace_sec"], derived["threshold_source"]) == (277, "races")

    saved = json.loads(api(FakeRequest("POST", "/profile",
                                       {"profile": {"threshold_pace_sec": "4:20"}}))[0])
    assert saved["profile"]["threshold_pace_sec"] == 260
    assert (saved["derived"]["threshold_pace_sec"], saved["derived"]["threshold_source"]) == \
           (260, "manual")
    assert saved["derived"]["threshold_pace_auto"]["pace_sec"] == 277       # подсказка у поля


def _coached_with_load(api, patched_api, fake_bucket):
    """Спортсмен u1 с тренером c1, профилем и четырьмя свежими пробежками."""
    _coached(api, patched_api, fake_bucket)
    profile = {"hr_max": 190, "threshold_pace_sec": "4:40"}
    assert _status(api(FakeRequest("POST", "/profile", {"profile": profile}))) == 201
    for run_id, days_ago in ((10, 2), (11, 4), (12, 9), (13, 11)):
        _post_run(api, run_id, days_ago)


def test_coach_sees_the_athletes_load(api, patched_api, fake_bucket):
    _coached_with_load(api, patched_api, fake_bucket)
    own = json.loads(api(FakeRequest("GET", "/load"))[0])
    body, code, _ = api(FakeRequest("GET", "/coach/athletes/u1/load"), **COACH)
    assert code == 200
    assert json.loads(body) == json.loads(json.dumps(patched_api.coach_load_view(own)))
    assert own["runs"]["10"]["int"] and own["runs"]["10"]["ext"]


def test_view_only_coach_sees_the_load(api, patched_api, fake_bucket):
    _coached_with_load(api, patched_api, fake_bucket)
    assert _status(api(FakeRequest("POST", "/my/coach/plan-edit", {"allow": False}))) == 200
    assert _status(api(FakeRequest("GET", "/coach/athletes/u1/load"), **COACH)) == 200


def test_hidden_runs_are_not_in_the_coachs_load(api, patched_api, fake_bucket):
    _coached_with_load(api, patched_api, fake_bucket)
    assert _status(api(FakeRequest("DELETE", "/", args={"id": "10"}))) == 200
    load = json.loads(api(FakeRequest("GET", "/coach/athletes/u1/load"), **COACH)[0])
    assert "10" not in load["runs"] and "11" in load["runs"]


def test_coach_request_writes_nothing_to_the_athlete(api, patched_api, fake_bucket):
    _coached_with_load(api, patched_api, fake_bucket)
    runs = patched_api.read_runs(fake_bucket, "u1")
    runs[0]["details_available"] = True
    put_json(fake_bucket, "users/u1/runs.json", runs)
    _seed_run_details(fake_bucket, run_id=runs[0]["id"])

    def athlete_data():
        return {k: v for k, v in fake_bucket._store.items() if k.startswith("users/u1/")}

    before = athlete_data()
    body, code, _ = api(FakeRequest("GET", "/coach/athletes/u1/load"), **COACH)
    assert code == 200 and json.loads(body)["pending"] == 1
    assert athlete_data() == before
    api(FakeRequest("GET", "/load"))                       # а сам спортсмен кэш дописывает
    assert fake_bucket.blob("users/u1/derived/run_hist.json").exists()


# ── Погода (#72): поиск места и поля профиля ─────────────────────────────────

MOSCOW = {"name": "Москва", "lat": 55.75, "lon": 37.62}
WEATHER_PROFILE = {"location": MOSCOW, "run_time": "07:30", "venues": ["manege"],
                   "cold_sensitivity": "cold"}


def test_geocode_validates_the_query(api):
    body, code, _ = api(FakeRequest("GET", "/weather/geocode", args={"q": "М"}))
    assert code == 400 and "q" in json.loads(body)["fields"]
    assert _status(api(FakeRequest("GET", "/weather/geocode"))) == 400


def test_geocode_reports_provider_failure(api):
    """Сеть в тестах выключена — как упавший геокодер."""
    body, code, _ = api(FakeRequest("GET", "/weather/geocode", args={"q": "Москва"}))
    assert code == 502 and json.loads(body)["error"] == "geocoder_unavailable"


def test_geocode_returns_places(api, monkeypatch):
    import weather
    monkeypatch.setattr(weather, "_http_get", lambda url, params: {"results": [
        {"name": "Москва", "latitude": 55.75204, "longitude": 37.61781,
         "country": "Россия", "admin1": "Москва"}]})
    body, code, _ = api(FakeRequest("GET", "/weather/geocode", args={"q": "Москва"}))
    assert code == 200
    assert json.loads(body)["results"] == [{**MOSCOW, "admin1": "Москва", "country": "Россия"}]


def test_profile_saved_by_an_old_tab_keeps_weather_fields(api):
    """Вкладка до #72 полей погоды не знает и шлёт профиль без них."""
    assert _status(api(FakeRequest("POST", "/profile", {"profile": WEATHER_PROFILE}))) == 201
    old_tab = {"hr_max": 185}
    saved = json.loads(api(FakeRequest("POST", "/profile", {"profile": old_tab}))[0])["profile"]
    assert saved["hr_max"] == 185
    assert {k: saved[k] for k in WEATHER_PROFILE} == WEATHER_PROFILE


def test_explicit_empty_weather_fields_reset_them(api):
    assert _status(api(FakeRequest("POST", "/profile", {"profile": WEATHER_PROFILE}))) == 201
    cleared = {"location": None, "run_time": "", "venues": [], "cold_sensitivity": ""}
    saved = json.loads(api(FakeRequest("POST", "/profile", {"profile": cleared}))[0])["profile"]
    assert {k: saved[k] for k in cleared} == cleared


def _local_today():
    """Сегодня по Москве — так же, как его считает weather по utc_offset."""
    from datetime import datetime
    return (datetime.utcnow() + timedelta(hours=3)).date()


def _plan_for_this_week(patched_api, fake_bucket, sub="u1"):
    """План, первая строка которого начинается сегодня: день 0 — «6×1 км»."""
    today = _local_today()
    plan = patched_api.create_plan(fake_bucket, sub, {"race_name": "HM",
                                                      "plan_start": today.isoformat()})
    field = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"][today.weekday()]
    patched_api.save_plan_weeks(fake_bucket, sub, plan["id"], [
        {"w": 1, "start": today.isoformat(), field: "6×1 км по 4:30"}], "seed")
    return plan["id"]


def _forecast_online(monkeypatch):
    import weather
    from test_weather import raw_forecast
    first = _local_today() - timedelta(days=1)
    monkeypatch.setattr(weather, "_http_get", lambda url, params: raw_forecast(first=first))


def test_plan_weather_unknown_plan_is_404(api):
    assert _status(api(FakeRequest("GET", "/plans/no-such-plan/weather"))) == 404


def test_plan_weather_without_location(api, patched_api, fake_bucket):
    plan_id = _plan_for_this_week(patched_api, fake_bucket)
    body, code, _ = api(FakeRequest("GET", f"/plans/{plan_id}/weather"))
    report = json.loads(body)
    assert code == 200
    assert (report["status"], report["days"], report["plan_id"]) == ("no_location", [], plan_id)


def test_plan_weather_when_provider_is_down(api, patched_api, fake_bucket):
    plan_id = _plan_for_this_week(patched_api, fake_bucket)
    assert _status(api(FakeRequest("POST", "/profile", {"profile": WEATHER_PROFILE}))) == 201
    report = json.loads(api(FakeRequest("GET", f"/plans/{plan_id}/weather"))[0])
    assert report["status"] == "unavailable"


def test_plan_weather_gives_advice_for_plan_days(api, patched_api, fake_bucket, monkeypatch):
    plan_id = _plan_for_this_week(patched_api, fake_bucket)
    assert _status(api(FakeRequest("POST", "/profile", {"profile": WEATHER_PROFILE}))) == 201
    _forecast_online(monkeypatch)
    def athlete_data():
        return {k: v for k, v in fake_bucket._store.items() if k.startswith("users/u1/")}

    before = athlete_data()
    report = json.loads(api(FakeRequest("GET", f"/plans/{plan_id}/weather"))[0])
    assert report["status"] == "ok" and report["run_time"] == "07:30"
    assert report["location"] == MOSCOW and len(report["days"]) == 7
    today = report["days"][0]
    assert (today["date"], today["kind"], today["week_idx"]) == \
        (_local_today().isoformat(), "quality", 0)
    assert today["venue"]["code"] == "outdoor" and today["clothing"]["top"]
    assert athlete_data() == before                         # погода в GCS не пишется


# ── Погода у тренера (#72) ────────────────────────────────────────────────────

def _coached_with_weather(api, patched_api, fake_bucket, monkeypatch):
    _coached(api, patched_api, fake_bucket)
    plan_id = _plan_for_this_week(patched_api, fake_bucket)
    assert _status(api(FakeRequest("POST", "/profile", {"profile": WEATHER_PROFILE}))) == 201
    _forecast_online(monkeypatch)
    return plan_id


def test_coach_sees_weather_with_the_city_but_without_coordinates(api, patched_api,
                                                                   fake_bucket, monkeypatch):
    plan_id = _coached_with_weather(api, patched_api, fake_bucket, monkeypatch)
    body, code, _ = api(FakeRequest("GET", f"/coach/athletes/u1/plans/{plan_id}/weather"), **COACH)
    report = json.loads(body)
    assert code == 200 and report["status"] == "ok"
    assert report["location"] == {"name": "Москва"}
    assert "55.75" not in body and "37.62" not in body
    own = json.loads(api(FakeRequest("GET", f"/plans/{plan_id}/weather"))[0])
    assert report["days"] == own["days"]


def test_view_only_coach_sees_the_weather(api, patched_api, fake_bucket, monkeypatch):
    plan_id = _coached_with_weather(api, patched_api, fake_bucket, monkeypatch)
    assert _status(api(FakeRequest("POST", "/my/coach/plan-edit", {"allow": False}))) == 200
    path = f"/coach/athletes/u1/plans/{plan_id}/weather"
    assert _status(api(FakeRequest("GET", path), **COACH)) == 200


def test_stranger_gets_no_weather_of_the_athlete(api, patched_api, fake_bucket, monkeypatch):
    plan_id = _coached_with_weather(api, patched_api, fake_bucket, monkeypatch)
    path = f"/coach/athletes/u1/plans/{plan_id}/weather"
    assert _status(api(FakeRequest("GET", path), sub="x9", email="x9@example.com")) != 200
