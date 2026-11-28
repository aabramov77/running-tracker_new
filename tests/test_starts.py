"""Старты из планов и лента новостей (#30). Модуль чистый — без GCS и сети."""
import re
from datetime import date, timedelta

import pytest

import starts as s

TODAY = date(2026, 11, 20)
F = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]


def _weeks(first, count, days=None):
    """Недели с подписями «ДД.ММ»; days — {(индекс недели, поле): текст}."""
    out = []
    for i in range(count):
        ws = first + timedelta(days=7 * i)
        row = {"w": i + 1, "start": ws.strftime("%d.%m"), "end": (ws + timedelta(days=6)).strftime("%d.%m")}
        row.update({f: "" for f in F})
        out.append(row)
    for (i, field), text in (days or {}).items():
        out[i][field] = text
    return out


def _card(pid="p1", **fields):
    return {"id": pid, "race_name": "", "race_date": "", "plan_start": "", "created_at": "2026-10-15T09:00:00Z",
            "archived": False, **fields}


# ── Старты из планов ──────────────────────────────────────────────────────────

def test_main_start_comes_from_the_plan_card():
    got = s.collect_starts([(_card(race_name="Московский полумарафон", race_date="2027-04-26"), [])], TODAY)
    assert [(x["kind"], x["name"], x["date"]) for x in got] == [("main", "Московский полумарафон", date(2027, 4, 26))]
    assert got[0]["plans"] == [{"id": "p1", "name": "Московский полумарафон", "kind": "main"}]
    assert got[0]["days_left"] == 157


def test_intermediate_start_comes_from_a_start_day():
    weeks = _weeks(date(2026, 10, 19), 13, {(5, "sat"): "СТАРТ 10 КМ"})
    got = s.collect_starts([(_card(plan_start="2026-10-19"), weeks)], TODAY)
    assert [(x["kind"], x["name"], x["date"], x["distance_km"]) for x in got] == \
        [("intermediate", "Старт 10 км", date(2026, 11, 28), 10.0)]


def test_undated_plan_gives_no_intermediate_starts():
    weeks = [{"w": 1, "mon": "СТАРТ 10 км"}]
    assert s.collect_starts([(_card(created_at=""), weeks)], TODAY) == []


def test_archived_plan_gives_no_starts():
    card = _card(race_name="Весенний полумарафон", race_date="2027-04-26", archived=True)
    assert s.collect_starts([(card, [])], TODAY) == []


def test_general_plan_without_race_date_has_no_main_start():
    weeks = _weeks(date(2026, 11, 16), 4)
    assert s.collect_starts([(_card(plan_start="2026-11-16"), weeks)], TODAY) == []


# ── Склейка ───────────────────────────────────────────────────────────────────

def test_own_and_coach_plan_for_the_same_race_merge():
    own = _card("p1", race_name="Московский полумарафон", race_date="2027-04-26")
    coach = _card("p2", race_name="Московский полумарафон 2027", race_date="2027-04-26")
    got = s.collect_starts([(own, []), (coach, [])], TODAY)
    assert len(got) == 1 and [p["id"] for p in got[0]["plans"]] == ["p1", "p2"]


def test_race_day_in_the_weeks_does_not_duplicate_the_main_start():
    # 22 недели с 23.11.2026: воскресенье последней — 25.04.2027
    weeks = _weeks(date(2026, 11, 23), 22, {(21, "sun"): "СТАРТ полумарафон 21,1 км"})
    card = _card(race_name="Московский полумарафон", race_date="2027-04-25")
    got = s.collect_starts([(card, weeks)], TODAY)
    assert [(x["kind"], x["date"], x["distance_km"]) for x in got] == [("main", date(2027, 4, 25), 21.1)]


def test_race_day_a_day_off_the_card_date_is_still_the_main_start():
    """Подпись дня и дата в карточке разошлись на день — это та же гонка."""
    weeks = _weeks(date(2026, 11, 23), 22, {(21, "sun"): "СТАРТ полумарафон 21,1 км"})
    card = _card(race_name="Московский полумарафон", race_date="2027-04-26")
    got = s.collect_starts([(card, weeks)], TODAY)
    assert [(x["kind"], x["date"]) for x in got] == [("main", date(2027, 4, 26))]


def test_unnamed_start_merges_with_a_named_one_on_the_same_day():
    a = (_card("p1", plan_start="2026-10-19"), _weeks(date(2026, 10, 19), 13, {(5, "sat"): "СТАРТ 10 КМ"}))
    b = (_card("p2", plan_start="2026-10-19"),
         _weeks(date(2026, 10, 19), 13, {(5, "sat"): "СТАРТ Зелёный марафон 10 км"}))
    got = s.collect_starts([a, b], TODAY)
    assert len(got) == 1 and got[0]["name"] == "Зелёный марафон" and len(got[0]["plans"]) == 2


def test_different_starts_on_one_day_stay_apart():
    a = (_card("p1", race_name="Белые ночи", race_date="2027-06-27"), [])
    b = (_card("p2", race_name="Казанский марафон", race_date="2027-06-27"), [])
    assert len(s.collect_starts([a, b], TODAY)) == 2


# ── Дистанция ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("name,km", [
    ("Полумарафон Северная столица", 21.1),
    ("Московский марафон", 42.2),
    ("Осенний 10К", 10.0),
    ("Забег 5 км", 5.0),
    ("Забег в парке", None),
])
def test_distance_from_the_name(name, km):
    got = s.collect_starts([(_card(race_name=name, race_date="2027-04-26"), [])], TODAY)
    assert got[0]["distance_km"] == km


def test_distance_from_the_start_day_beats_the_name():
    weeks = _weeks(date(2027, 4, 12), 3, {(1, "sun"): "СТАРТ 21,1 км"})
    card = _card(race_name="Московский марафон", race_date="2027-04-25", plan_start="2027-04-12")
    assert s.collect_starts([(card, weeks)], TODAY)[0]["distance_km"] == 21.1


# ── Окно и ключи ──────────────────────────────────────────────────────────────

def test_window_keeps_recent_past_starts_only():
    recent = _card("p1", race_name="Осенний полумарафон", race_date="2026-11-10")
    old = _card("p2", race_name="Летний полумарафон", race_date="2026-10-01")
    got = s.collect_starts([(recent, []), (old, [])], TODAY)
    assert [(x["name"], x["days_left"]) for x in got] == [("Осенний полумарафон", -10)]


def test_starts_are_sorted_by_date_and_keys_are_path_safe():
    weeks = _weeks(date(2026, 10, 19), 13, {(5, "sat"): "СТАРТ 10 КМ", (8, "sun"): "Забег 5 км"})
    card = _card(race_name="Полумарафон «Новогодний»!", race_date="2027-01-17", plan_start="2026-10-19")
    got = s.collect_starts([(card, weeks)], TODAY)
    assert [x["date"] for x in got] == sorted(x["date"] for x in got)
    assert all(re.fullmatch(r"[0-9a-z-]+", x["key"]) for x in got)
    assert len({x["key"] for x in got}) == len(got)


@pytest.mark.parametrize("text,expected", [
    ("СТАРТ 10 КМ", True), ("Забег 5 км", True), ("Полумарафон", True),
    ("3×1 км в темпе гонки", False), ("Разминка перед стартом 3 км", False),
    ("12 км в марафонском темпе", False), ("8 км легко", False), ("", False),
])
def test_start_day(text, expected):
    assert s.is_start_day(text) is expected


# ── Каталог ───────────────────────────────────────────────────────────────────

CATALOG = [
    {"id": "moscow-half", "names": ["Московский полумарафон", "Moscow Half Marathon"], "city": "Москва",
     "lat": 55.75, "lon": 37.62, "months": [4, 5], "site": "https://example.org/half", "checked": "2026-11-28"},
]


@pytest.mark.parametrize("name,day,hit", [
    ("Московский полумарафон", date(2027, 4, 26), True),
    ("Московский полумарафон 2027", date(2027, 4, 26), True),
    ("moscow half marathon", date(2027, 5, 3), True),
    ("Московский полумарафон", date(2027, 10, 4), False),     # другой месяц — другой старт
    ("Полумарафон в Москве-реке", date(2027, 4, 26), False),   # вариант не входит целиком
])
def test_catalog_match_needs_the_whole_name_and_the_month(name, day, hit):
    assert (s.match_catalog(name, day, CATALOG) is not None) is hit


def test_catalog_start_gets_a_name_independent_key():
    a = s.collect_starts([(_card(race_name="Московский полумарафон", race_date="2027-04-26"), [])], TODAY, CATALOG)
    b = s.collect_starts([(_card(race_name="Московский полумарафон — цель 1:40", race_date="2027-04-26"), [])],
                         TODAY, CATALOG)
    assert a[0]["key"] == b[0]["key"] == "2027-04-26-moscow-half"
    assert a[0]["catalog"]["site"] == "https://example.org/half"


def test_start_not_in_catalog_has_no_entry():
    got = s.collect_starts([(_card(race_name="Забег в парке", race_date="2027-04-26"), [])], TODAY, CATALOG)
    assert got[0]["catalog"] is None


# ── Данные в репозитории: каталог и подборка ──────────────────────────────────

import json as _json
from pathlib import Path as _Path

_REPO = _Path(__file__).resolve().parent.parent


def test_race_catalog_entries_are_complete():
    catalog = s.load_catalog(_REPO / "race_catalog.json")
    assert catalog and len({e["id"] for e in catalog}) == len(catalog)
    for e in catalog:
        assert re.fullmatch(r"[a-z0-9-]+", e["id"]), e["id"]
        assert e["names"] and all(s.norm_name(n) for n in e["names"]), e["id"]
        assert e["site"].startswith("https://"), e["id"]
        assert e["months"] and all(1 <= m <= 12 for m in e["months"]), e["id"]
        assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", e["checked"]), e["id"]
        if e["city"]:                                     # город — с координатами для прогноза
            assert isinstance(e["lat"], float) and isinstance(e["lon"], float), e["id"]
        else:
            assert e["lat"] is None and e["lon"] is None, e["id"]
        if "series" in e:                                 # серия: название и https-ссылка на новости
            assert e["series"]["name"] and e["series"]["url"].startswith("https://"), e["id"]
    # у одного варианта названия — одна запись на месяц, иначе сайт выбирался бы наугад
    seen = {}
    for e in catalog:
        for name in e["names"]:
            for m in e["months"]:
                key = (s.norm_name(name), m)
                assert key not in seen, (key, seen.get(key), e["id"])
                seen[key] = e["id"]


@pytest.mark.parametrize("name,day,entry", [
    ("Венский полумарафон", date(2027, 4, 18), "vienna-half"),
    ("СТАРТ Пражский полумарафон 21 км", date(2027, 4, 3), "prague-half"),
    ("Polmaraton Warszawski", date(2027, 3, 14), "warsaw-half"),
    ("Венский марафон", date(2027, 4, 18), None),          # марафон — не полумарафон
    ("Рижский полумарафон", date(2027, 9, 1), None),       # не тот месяц
])
def test_real_catalog_matches(name, day, entry):
    got = s.match_catalog(name, day, s.load_catalog(_REPO / "race_catalog.json"))
    assert (got and got["id"]) == entry


def test_seasonal_facts_are_complete_and_sourced():
    data = _json.loads((_REPO / "seasonal_facts.json").read_text(encoding="utf-8"))
    facts = data["facts"]
    assert len({f["id"] for f in facts}) == len(facts)
    for f in facts:
        assert f["title"] and 0 < len(f["text"]) <= s.FACT_TEXT_MAX, f["id"]
        assert f["source_name"] and f["source_url"].startswith("https://"), f["id"]
        assert f["months"] and all(1 <= m <= 12 for m in f["months"]), f["id"]
        assert f.get("condition") in (None,) + s.FACT_CONDITIONS, f["id"]
    # в любой месяц лента не пустеет: хотя бы два факта без погодного условия
    for month in range(1, 13):
        plain = [f for f in facts if month in f["months"] and not f.get("condition")]
        assert len(plain) >= 2, month
    assert data["race_week"] and all(isinstance(x, str) and x for x in data["race_week"])
