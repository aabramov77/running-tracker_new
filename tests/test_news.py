"""Лента новостей (#30): события стартов из своих данных и сезонные факты."""
import json
from datetime import date, timedelta

import pytest

import starts as s

TODAY = date(2026, 11, 20)


def _start(days_left, **kw):
    day = TODAY + timedelta(days=days_left)
    return {"key": f"{day.isoformat()}-abc", "name": "Московский полумарафон", "date": day.isoformat(),
            "days_left": days_left, "has_result": False, "kind": "main", **kw}


# ── События старта ────────────────────────────────────────────────────────────

def test_countdown_shows_the_real_number_of_days_dated_by_the_last_mark():
    item = s.countdown_item(_start(10), TODAY)
    assert item["title"] == "До старта 10 дней"
    assert item["date"] == (TODAY - timedelta(days=4)).isoformat()       # оставалось 14
    assert item["id"].endswith("-14")


@pytest.mark.parametrize("left,title", [(0, "Сегодня старт"), (1, "До старта 1 день"),
                                        (3, "До старта 3 дня"), (60, "До старта 60 дней")])
def test_countdown_titles(left, title):
    assert s.countdown_item(_start(left), TODAY)["title"] == title


@pytest.mark.parametrize("left", [61, 90, -1])
def test_no_countdown_far_away_or_after_the_start(left):
    assert s.countdown_item(_start(left), TODAY) is None


def test_checklist_in_the_race_week_only():
    checklist = ["Получите стартовый пакет заранее"]
    assert s.checklist_item(_start(4), TODAY, checklist)["items"] == checklist
    assert s.checklist_item(_start(8), TODAY, checklist) is None
    assert s.checklist_item(_start(4), TODAY, []) is None


def test_result_news_only_without_a_result():
    assert s.result_item(_start(-3), TODAY)["kind"] == "result"
    assert s.result_item(_start(-3, has_result=True), TODAY) is None
    assert s.result_item(_start(2), TODAY) is None


def test_news_order_nearest_start_first_then_season():
    far, near, past = _start(30), _start(3), _start(-2)
    items = [s.countdown_item(far, TODAY), s.countdown_item(near, TODAY), s.result_item(past, TODAY)]
    season = [{"id": "season-x", "kind": "season"}]
    got = s.assemble_news(items, season, TODAY)
    assert [i["start_date"] for i in got[:3]] == [past["date"], near["date"], far["date"]]
    assert got[-1]["kind"] == "season"


# ── Сезонные факты ────────────────────────────────────────────────────────────

FACTS = [
    {"id": "frost", "title": "Мороз", "text": "т", "source_name": "S", "source_url": "https://s.example.org",
     "months": [11, 12, 1, 2], "condition": "frost"},
    {"id": "plain-nov", "title": "Ноябрь", "text": "т", "source_name": "S", "source_url": "https://s.example.org",
     "months": [11]},
    {"id": "plain-nov-2", "title": "Ноябрь 2", "text": "т", "source_name": "S",
     "source_url": "https://s.example.org", "months": [11]},
    {"id": "heat", "title": "Жара", "text": "т", "source_name": "S", "source_url": "https://s.example.org",
     "months": [6, 7, 8], "condition": "heat"},
]


def test_conditions_from_the_forecast():
    wx = {"feels": -8, "t": -4, "flags": ["slippery", "wind"], "public": {"t_max": -2}}
    assert s.weather_conditions(TODAY, wx) == {"frost", "ice", "wind", "dark"}
    assert s.weather_conditions(date(2026, 7, 10), {"feels": 26, "t": 27, "flags": [],
                                                    "public": {"t_max": 29}}) == {"heat"}
    assert s.weather_conditions(date(2026, 5, 1)) == set()


def test_first_frost_brings_the_frost_fact_first():
    got = s.pick_facts(FACTS, TODAY, {"frost", "dark"}, "u1")
    assert got[0]["id"] == "frost" and len(got) == 2


def test_without_a_city_facts_follow_the_month_only():
    got = s.pick_facts(FACTS, TODAY, s.weather_conditions(TODAY), "u1")
    assert {f["id"] for f in got} == {"plain-nov", "plain-nov-2"}         # «мороз» без прогноза не берётся


def test_facts_stay_the_same_within_a_day():
    a = s.pick_facts(FACTS, TODAY, set(), "u1")
    assert a == s.pick_facts(FACTS, TODAY, set(), "u1")


# ── Сборка ленты ──────────────────────────────────────────────────────────────

def _offline_forecast(monkeypatch, first):
    """Ответ Open-Meteo той же формы, что в test_weather."""
    import weather
    from test_weather import raw_forecast
    raw = raw_forecast(first=first)
    monkeypatch.setattr(weather, "_http_get", lambda url, params: raw)


def _profile(starts_store_module, monkeypatch, **fields):
    profile = {"location": {"name": "Москва", "lat": 55.75, "lon": 37.62}, "run_time": "08:00", **fields}
    monkeypatch.setattr(starts_store_module, "read_athlete_profile", lambda bucket, sub: (profile, 1))


def test_race_day_forecast_for_a_start_within_the_window(starts_store_module, patched_api, fake_bucket, monkeypatch):
    today = date.today()
    _offline_forecast(monkeypatch, today - timedelta(days=1))
    _profile(starts_store_module, monkeypatch)
    patched_api.create_plan(fake_bucket, "u1", {"race_name": "Забег в парке",
                                                "race_date": (today + timedelta(days=5)).isoformat()})
    items = starts_store_module.build_user_news(fake_bucket, "u1", today)
    forecast = next(i for i in items if i["kind"] == "forecast")
    assert forecast["title"] == "Прогноз на старт «Забег в парке» · Москва"
    assert forecast["source"]["url"] == "https://open-meteo.com/" and forecast["clothing"]


def test_forecast_uses_the_catalog_city_before_the_profile(starts_store_module, patched_api, fake_bucket, monkeypatch):
    today = date.today()
    day = today + timedelta(days=5)
    _offline_forecast(monkeypatch, today - timedelta(days=1))
    _profile(starts_store_module, monkeypatch)                                   # в профиле — Москва
    monkeypatch.setattr(starts_store_module, "_race_catalog", [{
        "id": "valencia-half", "names": ["Полумарафон Валенсия"], "city": "Валенсия",
        "lat": 39.47, "lon": -0.38, "months": [day.month], "site": "https://example.org/", "checked": "2026-11-28"}])
    asked = []
    import weather
    real = weather._http_get
    monkeypatch.setattr(weather, "_http_get", lambda url, params: asked.append(params) or real(url, params))
    patched_api.create_plan(fake_bucket, "u1", {"race_name": "Полумарафон Валенсия", "race_date": day.isoformat()})
    forecast = next(i for i in starts_store_module.build_user_news(fake_bucket, "u1", today) if i["kind"] == "forecast")
    assert forecast["title"] == "Прогноз на старт «Полумарафон Валенсия» · Валенсия"
    assert any(float(p.get("latitude", 0)) == 39.47 for p in asked)


def test_no_forecast_without_a_city(starts_store_module, patched_api, fake_bucket, monkeypatch):
    today = date.today()
    _offline_forecast(monkeypatch, today - timedelta(days=1))
    monkeypatch.setattr(starts_store_module, "read_athlete_profile", lambda bucket, sub: ({}, 1))
    monkeypatch.setattr(starts_store_module, "_seasonal_facts", {"facts": [], "race_week": ["Стартовый пакет"]})
    patched_api.create_plan(fake_bucket, "u1", {"race_name": "Забег в парке",
                                                "race_date": (today + timedelta(days=5)).isoformat()})
    kinds = [i["kind"] for i in starts_store_module.build_user_news(fake_bucket, "u1", today)]
    assert kinds == ["countdown", "checklist"]                # прогноза без города нет


def test_taper_news_in_a_taper_week(starts_store_module, patched_api, fake_bucket, monkeypatch):
    monkeypatch.setattr(starts_store_module, "read_athlete_profile", lambda bucket, sub: ({}, 1))
    monday = TODAY - timedelta(days=TODAY.weekday())
    first = monday - timedelta(weeks=2)
    weeks = []
    for i, kind in enumerate(["dev", "dev", "taper", "race"]):
        ws = first + timedelta(weeks=i)
        weeks.append({"w": i + 1, "start": ws.strftime("%d.%m"), "end": (ws + timedelta(days=6)).strftime("%d.%m"),
                      "type": kind, "mon": "8 км легко", "wed": "6 км легко", "sat": "20 км легко"})
    plan = patched_api.create_plan(fake_bucket, "u1", {"race_name": "Московский полумарафон",
                                                       "race_date": (first + timedelta(weeks=3, days=6)).isoformat(),
                                                       "plan_start": first.isoformat()})
    patched_api.save_plan_weeks(fake_bucket, "u1", plan["id"], weeks, "seed")
    taper = next(i for i in starts_store_module.build_user_news(fake_bucket, "u1", TODAY) if i["kind"] == "taper")
    assert taper["title"] == "Началась подводка к старту «Московский полумарафон»"
    assert "34 км по плану" in taper["text"]


def test_news_route_without_plans_gives_only_season_and_writes_nothing(api, patched_api, fake_bucket,
                                                                      starts_store_module, monkeypatch):
    from conftest import FakeRequest
    # Маршрут берёт настоящую дату, а в FACTS факты без условия — только
    # ноябрьские: без круглогодичного факта лента пуста 11 месяцев из 12.
    all_year = {"id": "plain-all-year", "title": "Круглый год", "text": "т", "source_name": "S",
                "source_url": "https://s.example.org", "months": list(range(1, 13))}
    monkeypatch.setattr(starts_store_module, "_seasonal_facts",
                        {"facts": FACTS + [all_year], "race_week": []})
    monkeypatch.setattr(starts_store_module, "read_athlete_profile", lambda bucket, sub: ({}, 1))
    api(FakeRequest("GET", "/plans"))                       # регистрация и реестр — до замера
    before = dict(fake_bucket._store)
    body, code, _ = api(FakeRequest("GET", "/news"))
    items = json.loads(body)["items"]
    assert code == 200 and items and all(i["kind"] == "season" for i in items)
    added = set(fake_bucket._store) - set(before)
    assert not [n for n in added if "/starts/" in n or "news" in n]
