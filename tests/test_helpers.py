"""Чистые хелперы слоёв storage, llm_prompt, fit_parser и llm_client (#36: раньше
всё это жило в main.py).

These lock in behavior we previously verified manually (cadence fix, pace/time
formatting, LLM JSON extraction, key masking, HR-drift, FIT parsing).
"""
from datetime import date
from pathlib import Path

import pytest

import llm_prompt
import load
from conftest import (FIT_FIXTURE, OTHER_WATCH_FIT, OTHER_WATCH_REAL_FIT, SYNTHETIC_FIT,
                      fit_generator)


# ── Cadence (_spm) ────────────────────────────────────────────────────────────

def test_spm_none_when_no_cadence(fit_module):
    assert fit_module._spm({}) is None


def test_spm_doubles_base(fit_module):
    # FIT stores cadence per-leg; we return steps/min = (base + frac) * 2
    assert fit_module._spm({"avg_cadence": 90}) == 180


def test_spm_includes_fractional(fit_module):
    assert fit_module._spm({"avg_running_cadence": 88, "avg_fractional_cadence": 0.5}) == 177


# ── Pace / duration formatting ────────────────────────────────────────────────

@pytest.mark.parametrize("sec,expected", [
    (None, None), (0, None), (-5, None),
    (287, "4:47"), (65, "1:05"), (3600, "60:00"),
])
def test_fmt_pace(fit_module, sec, expected):
    assert fit_module._fmt_pace(sec) == expected


@pytest.mark.parametrize("sec,expected", [
    (None, None), (0, None), (-5, None),
    (65, "1:05"), (600, "10:00"), (3665, "1:01:05"), (7200, "2:00:00"),
    (245.6, "4:06"),        # оценка порога дробная — округляется
])
def test_format_duration(sec, expected):
    assert load.format_duration(sec) == expected


# ── LLM JSON extraction ───────────────────────────────────────────────────────

@pytest.mark.parametrize("text,expected", [
    ('{"a":1}', {"a": 1}),
    ('   {"a":1}   ', {"a": 1}),
    ('Hello: {"assessment":"ok","adjustments":[],"warnings":[]}',
     {"assessment": "ok", "adjustments": [], "warnings": []}),
    ('prefix\n{"x":2}\nsuffix', {"x": 2}),
])
def test_parse_llm_json_ok(llm_module, text, expected):
    assert llm_module.parse_llm_json(text) == expected


def test_parse_llm_json_raises_without_json(llm_module):
    with pytest.raises(Exception):
        llm_module.parse_llm_json("no json here at all")


# ── Key masking ───────────────────────────────────────────────────────────────

@pytest.mark.parametrize("key,expected", [
    ("", ""),
    ("a", "***"),
    ("short", "***"),
    ("sk-ant-test-1234567890", "sk-ant***7890"),
])
def test_mask_key(storage_module, key, expected):
    assert storage_module.mask_key(key) == expected


# ── HR-drift / lap paces ──────────────────────────────────────────────────────

def test_hr_drift_none_when_empty(storage_module):
    assert storage_module.compute_hr_drift({}) is None


def test_hr_drift_none_when_too_few_laps(storage_module):
    assert storage_module.compute_hr_drift({"laps": [{"avg_hr": 150}, {"avg_hr": 155}]}) is None


def test_hr_drift_positive_when_hr_rises(storage_module):
    details = {"samples": {"hr": [120, 120, 140, 140]}}
    drift = storage_module.compute_hr_drift(details)
    assert drift is not None and drift > 0


def test_lap_paces_str_none_when_empty(storage_module):
    assert storage_module.lap_paces_str({}) is None


def test_lap_paces_str_truncates(storage_module):
    laps = [{"pace": "5:00"} for _ in range(20)]
    s = storage_module.lap_paces_str({"laps": laps}, limit=5)
    assert "(+15)" in s


# ── format_context_for_llm ────────────────────────────────────────────────────

def test_format_context_smoke(storage_module):
    ctx = {
        "last_runs": [
            {"date": "2026-05-15", "type": "long", "dist": 14.2, "time": "1:18",
             "pace": "5:30", "hr": 145, "feel": "good"},
        ],
        "last_races": [],
        "current_week": {"w": 2, "type": "dev", "accent": "Развитие",
                         "mon": "8км", "tue": "6км", "wed": "6x1км",
                         "thu": "отдых-бег", "fri": "10км", "sat": "4x2км",
                         "sun": "14км"},
        "next_week": None,
        "week_idx": 1,
        "plan_version": 1,
        "heuristics": {"avg_pace_min_per_km": 5.5, "hard_or_bad_count": 0,
                       "total_km_last_14": 14.2},
    }
    text = llm_prompt.format_context_for_llm(ctx)
    assert "2026-05-15" in text
    assert "14.2" in text
    # 7-day calendar (#23): Tue/Thu now included in the plan context
    assert "вт=6км" in text
    assert "чт=отдых-бег" in text


def test_format_context_includes_profile_block(storage_module):
    """#32: заполненный профиль печатается первым блоком промпта."""
    ctx = {
        "profile": {"sex": "m", "birth_date": "1979-03-01", "height_cm": 182,
                    "weight_kg": 74.0, "hr_max": 178, "hr_threshold": 162,
                    "hr_rest": 48, "years_running": 6, "weekly_km_typical": 45,
                    "sessions_per_week": 4, "available_days": ["mon", "wed", "sat", "sun"],
                    "long_run_day": "sun", "injuries": "правое ахилловое",
                    "notes": "во вторник тренировок не бывает"},
        "profile_derived": {"age": 47, "bmi": 22.3, "hr_max_estimated": None},
        "personal_bests": [{"km": 10, "time": "44:30", "date": "2026-07-04"}],
        "last_runs": [], "last_races": [], "current_week": None, "next_week": None,
        "week_idx": 0, "plan_version": 1,
        "heuristics": {"avg_pace_min_per_km": None, "hard_or_bad_count": 0,
                       "total_km_last_14": 0},
    }
    text = llm_prompt.format_context_for_llm(ctx)
    assert text.startswith("Профиль: М, 47 лет, 182 см, 74 кг (ИМТ 22.3)")
    assert "макс 178" in text and "ПАНО 162" in text
    assert "доступные дни — пн, ср, сб, вс" in text and "длительная — вс" in text
    assert "10 км 44:30 (2026-07-04)" in text
    assert "Ограничения: правое ахилловое" in text
    assert "От спортсмена: во вторник" in text
    # профиль идёт до цели и тренировок
    assert text.index("Профиль:") < text.index("Цель:")


def test_format_context_without_profile_has_no_block(storage_module):
    """Пустой профиль не должен добавлять в промпт пустых строк-заглушек."""
    ctx = {
        "profile": storage_module.empty_athlete_profile(),
        "profile_derived": storage_module.compute_athlete_derived(storage_module.empty_athlete_profile()),
        "personal_bests": [],
        "last_runs": [], "last_races": [], "current_week": None, "next_week": None,
        "week_idx": 0, "plan_version": None,
        "heuristics": {"avg_pace_min_per_km": None, "hard_or_bad_count": 0,
                       "total_km_last_14": 0},
    }
    text = llm_prompt.format_context_for_llm(ctx)
    assert text.startswith("Цель:")
    assert "Профиль:" not in text and "Ограничения:" not in text


@pytest.mark.parametrize("n,expected", [
    (1, "тренировка"), (2, "тренировки"), (4, "тренировки"),
    (5, "тренировок"), (11, "тренировок"), (14, "тренировок"), (21, "тренировка"),
])
def test_plural_ru(n, expected):
    assert llm_prompt.plural_ru(n, "тренировка", "тренировки", "тренировок") == expected


def test_profile_block_keeps_zero_values(storage_module):
    """Ноль — валидный ответ новичка, а не «не заполнено»."""
    profile = {**storage_module.empty_athlete_profile(),
               "years_running": 0, "weekly_km_typical": 0, "sessions_per_week": 0}
    lines = "\n".join(llm_prompt.format_profile_block(profile, {}, []))
    assert "стаж 0 лет" in lines
    assert "обычный объём 0 км/нед" in lines
    assert "0 тренировок в неделю" in lines
    # незаполненные поля по-прежнему пропускаются
    assert "Опыт:" not in "\n".join(
        llm_prompt.format_profile_block(storage_module.empty_athlete_profile(), {}, []))


def test_profile_block_marks_estimated_hr_max(storage_module):
    """Оценка HRmax помечается — модель не должна принять её за измерение."""
    profile = {**storage_module.empty_athlete_profile(), "birth_date": "1986-01-01"}
    derived = storage_module.compute_athlete_derived(profile, today=date(2026, 8, 16))
    lines = "\n".join(llm_prompt.format_profile_block(profile, derived, []))
    assert "оценка по возрасту" in lines
    # с измеренным пульсом оценки в промпте нет
    measured = {**profile, "hr_max": 190}
    lines2 = "\n".join(llm_prompt.format_profile_block(
        measured, storage_module.compute_athlete_derived(measured, today=date(2026, 8, 16)), []))
    assert "оценка" not in lines2 and "макс 190" in lines2


def test_profile_block_prints_zones_only_when_the_athlete_set_them(storage_module):
    """#56: расчётные зоны в промпт не идут, ручные — с границами."""
    profile = {**storage_module.empty_athlete_profile(), "hr_max": 190}
    calculated = llm_prompt.format_profile_block(
        profile, storage_module.compute_athlete_derived(profile), [])
    assert calculated == ["Пульс: макс 190"]

    manual = {**profile, "hr_zones_custom": [100, 125, 140, 155, 168]}
    lines = llm_prompt.format_profile_block(
        manual, storage_module.compute_athlete_derived(manual), [])
    assert lines == ["Пульс: макс 190",
                     "Пульсовые зоны (заданы спортсменом): "
                     "Z1 100–125, Z2 125–140, Z3 140–155, Z4 155–168, Z5 168–190"]
    # без максимального пульса у последней зоны нет верха
    open_top = {**manual, "hr_max": None}
    assert llm_prompt.format_profile_block(
        open_top, storage_module.compute_athlete_derived(open_top), [])[-1].endswith(
            "Z4 155–168, Z5 от 168")


def test_week_days_str_skips_empty():
    # 5-day legacy week (no tue/thu) renders without them, no crash
    legacy = {"mon": "8", "wed": "6x1", "fri": "10", "sat": "4x2", "sun": "14"}
    s = llm_prompt._week_days_str(legacy)
    assert "пн=8" in s and "вс=14" in s
    assert "вт=" not in s and "чт=" not in s
    # empty week
    assert llm_prompt._week_days_str({}) == "(пусто)"


# ── FIT parsing ───────────────────────────────────────────────────────────────

@pytest.mark.parametrize("kind,sport,indoor,roles", [
    ("interval", 0, None, "WwwRwwRwwRwwC"),
    ("strides", 0, None, "wwRwRwRw"),
    ("treadmill", 1, "treadmill", "WwRwRwC"),
    ("treadmill", 45, "other", "WwRwRwC"),
])
def test_workout_fit(fit_module, kind, sport, indoor, roles):
    data = fit_module.parse_fit_file(fit_generator().build_workout(kind, sport))
    assert data["summary"]["indoor"] == indoor
    names = dict(W="warmup", w="work", R="recovery", C="cooldown")
    assert [l["role"] for l in data["laps"]] == [names[r] for r in roles]
    assert [l["step"] for l in data["laps"]] == [0] + ["WwRC".index(r) for r in roles[1:]]


def test_unknown_and_missing_roles(fit_module):
    assert fit_module._ROLES[4] == "recovery"
    unknown = fit_module.parse_fit_file(fit_generator().build_workout(intensity=99))
    old = fit_module.parse_fit_file(SYNTHETIC_FIT.read_bytes())
    for lap in [unknown["laps"][1], *old["laps"]]:
        assert lap["role"] is lap["step"] is None


def test_parse_synthetic_fit_summary_and_cadence(fit_module):
    """Runs everywhere (incl. CI) — uses the committed synthetic GPS-free fixture.
    Guards the cadence regression: per-leg cadence must be doubled to steps/min."""
    assert SYNTHETIC_FIT.exists(), (
        "synthetic_activity.fit missing — regenerate via "
        "python tests/fixtures/make_synthetic_fit.py")
    parsed = fit_module.parse_fit_file(SYNTHETIC_FIT.read_bytes())
    summary = parsed["summary"]
    assert summary["dist_km"] > 0
    # Cadence fix: running cadence is ~150-190 spm, not the per-leg ~88.
    assert summary["avg_cadence"] is not None and summary["avg_cadence"] > 150
    assert len(parsed["laps"]) > 1
    assert len(parsed["samples"]["t_offset_sec"]) > 0
    # Lap paces formatted as m:ss
    assert all(":" in lap["pace"] for lap in parsed["laps"] if lap.get("pace"))


@pytest.mark.skipif(not FIT_FIXTURE.exists(),
                    reason="no real FIT fixture (local-only, gitignored)")
def test_parse_real_fit_if_present(fit_module):
    """Extra confidence on a real Garmin export when available locally."""
    parsed = fit_module.parse_fit_file(FIT_FIXTURE.read_bytes())
    summary = parsed["summary"]
    assert summary["dist_km"] > 0
    assert summary["avg_cadence"] is not None and summary["avg_cadence"] > 150
    assert len(parsed["laps"]) > 1


# ── FIT с часов других производителей (#101) ─────────────────────────────────

def test_other_watch_fixture_reproduces_issue_101(fit_module, monkeypatch):
    """Искусственный файл падает в штатном fitparse так же, как файл из #101,
    — иначе тесты ниже ничего бы не проверяли."""
    import fitparse.base
    stock = {code: base for code, base in fitparse.base.BASE_TYPES.items()
             if code == base.identifier}                 # без псевдонимов #101
    monkeypatch.setattr(fitparse.base, "BASE_TYPES", stock)
    with pytest.raises(TypeError, match="'>=' not supported"):
        fit_module.parse_fit_file(OTHER_WATCH_FIT.read_bytes())


def test_other_watch_fit_parses_like_garmin(fit_module):
    """Типы полей без признака порядка байт читаются по младшим пяти битам."""
    parsed = fit_module.parse_fit_file(OTHER_WATCH_FIT.read_bytes())
    summary = parsed["summary"]
    assert summary["dist_km"] == 1.08
    assert summary["duration_sec"] == 376
    assert (summary["avg_hr"], summary["max_hr"]) == (136, 164)
    assert summary["calories"] == 80
    assert parsed["date"] == "2026-11-23"
    assert [lap["dist_km"] for lap in parsed["laps"]] == [0.54, 0.54]
    assert [lap["pace"] for lap in parsed["laps"]] == ["5:33", "5:33"]
    assert parsed["samples"]["t_offset_sec"][:3] == [0, 5, 10]


def _paces(parsed):
    s = parsed["samples"]
    return list(zip(s["t_offset_sec"], s["pace_sec_per_km"]))


def test_pace_from_distance_when_watch_writes_no_speed(fit_module):
    """Ровные 3,0 м/с → 333 с/км (5:33), как только в окне 10 с записи."""
    paces = _paces(fit_module.parse_fit_file(OTHER_WATCH_FIT.read_bytes()))
    lap1 = [(t, p) for t, p in paces if t <= 180]
    assert [p for t, p in lap1 if t < 10] == [None, None]
    assert all(p == 333 for t, p in lap1 if t >= 10)


def test_pace_window_does_not_span_a_pause(fit_module):
    """Пауза 180→196 с: темп после неё — только по точкам после паузы."""
    paces = _paces(fit_module.parse_fit_file(OTHER_WATCH_FIT.read_bytes()))
    after = [(t, p) for t, p in paces if t >= 196]
    assert [p for t, p in after if t < 206] == [None, None]          # окно ещё короче 10 с
    measured = [p for t, p in after if p is not None]
    assert measured and all(p <= 333 * 1.05 for p in measured)       # не замедлился паузой


def test_pace_from_speed_when_file_has_speed(fit_module):
    """Garmin-подобный файл со скоростью 3,3 м/с: темп по скорости, как раньше."""
    paces = _paces(fit_module.parse_fit_file(SYNTHETIC_FIT.read_bytes()))
    assert {p for _, p in paces} == {int(1000 / 3.3)}


def test_speeds_from_distance_edges(fit_module):
    speeds = fit_module._speeds_from_distance(
        [(0, 0.0), (5, None), (10, 30.0), (20, 60.0), (40, 61.0), (45, 71.0), (55, 91.0)])
    assert speeds[:2] == [None, None]          # окно короче 10 с; точка без дистанции
    assert speeds[2] == 3.0 and speeds[3] == 3.0
    assert speeds[4] is None                   # 20 → 40: разрыв 20 с — пауза, окно заново
    assert speeds[5] is None                   # 5 с после паузы
    assert speeds[6] == 2.0                    # 40 → 55: 30 м за 15 с, без метра за паузу
    assert fit_module._speeds_from_distance([]) == []


def test_zero_pulse_and_cadence_mean_no_data(fit_module):
    parsed = fit_module.parse_fit_file(OTHER_WATCH_FIT.read_bytes())
    assert [lap["avg_hr"] for lap in parsed["laps"]] == [None, None]
    assert parsed["samples"]["hr"][0] is None and parsed["samples"]["hr"][1] > 0
    assert parsed["summary"]["avg_cadence"] is None
    assert fit_module._spm({"avg_cadence": 0}) is None


def test_zero_session_pulse_is_empty(fit_module):
    fit = fit_generator().build_other_watch(session_hr=0, session_max_hr=0)
    summary = fit_module.parse_fit_file(fit)["summary"]
    assert summary["avg_hr"] is None and summary["max_hr"] is None
    assert summary["dist_km"] == 1.08


@pytest.mark.skipif(not OTHER_WATCH_REAL_FIT.exists(),
                    reason="no real #101 FIT (local-only, gitignored: personal GPS track)")
def test_parse_real_other_watch_fit_if_present(fit_module):
    """Файл из issue #101 — скопировать локально в tests/fixtures/other_watch_activity.fit."""
    parsed = fit_module.parse_fit_file(OTHER_WATCH_REAL_FIT.read_bytes())
    summary = parsed["summary"]
    assert parsed["date"] == "2026-11-23"
    assert summary["dist_km"] == 2.51
    assert (summary["avg_hr"], summary["max_hr"]) == (136, 164)
    assert len(parsed["laps"]) == 4
    assert [lap["avg_hr"] for lap in parsed["laps"]] == [None] * 4   # часы пишут 0
    assert parsed["samples"]["hr"][0] is None                        # первая точка — 0
    paces = sorted(p for p in parsed["samples"]["pace_sec_per_km"] if p)
    assert len(paces) > 0.8 * len(parsed["samples"]["pace_sec_per_km"])
    assert 390 <= paces[len(paces) // 2] <= 465                       # медиана 6:30–7:45, как круги


# ── Выполнение плана в промпте (#41) ──────────────────────────────────────────

def _week(idx, planned, actual, complete=True, pct=None, missed=0, extra=0):
    return {"idx": idx, "start": "2026-05-17", "end": "2026-05-23",
            "planned_km": planned, "actual_km": actual, "pct": pct,
            "complete": complete, "missed": missed, "extra": extra}


def test_compliance_block_prints_plan_and_fact():
    lines = llm_prompt.format_compliance_block(
        {"weeks": [_week(1, 30.0, 28.5, pct=95, missed=1)]})
    text = "\n".join(lines)
    assert "неделя 2" in text            # idx 0-based, в промпте — с единицы
    assert "план 30 км" in text and "факт 28.5 км" in text
    assert "95%" in text
    assert "пропущено дней: 1" in text


def test_compliance_block_marks_a_lower_bound():
    """Нижнюю границу нельзя подавать как план — модель решит, что недобор."""
    lines = llm_prompt.format_compliance_block(
        {"weeks": [_week(0, 32.0, 49.4, complete=False)]})
    text = "\n".join(lines)
    assert "план не меньше 32 км" in text
    assert "%" not in text
    assert "не считай это недобором" in text


def test_compliance_block_handles_a_week_without_any_kilometres():
    lines = llm_prompt.format_compliance_block(
        {"weeks": [_week(0, 0, 12.0, complete=False)]})
    assert "плановый объём из текста не вывести" in "\n".join(lines)


def test_compliance_block_stays_silent_when_all_weeks_are_exact():
    lines = llm_prompt.format_compliance_block(
        {"weeks": [_week(0, 30.0, 30.0, pct=100)]})
    assert "не считай это недобором" not in "\n".join(lines)


@pytest.mark.parametrize("compliance", [None, {}, {"weeks": []}])
def test_compliance_block_is_empty_without_data(compliance):
    assert llm_prompt.format_compliance_block(compliance) == []


def test_context_carries_the_compliance_block():
    ctx = {
        "last_runs": [], "last_races": [], "current_week": None,
        "next_week": None, "week_idx": 1, "weeks_total": 4,
        "compliance": {"weeks": [_week(1, 30.0, 28.5, pct=95)]},
        "heuristics": {"avg_pace_min_per_km": None, "hard_or_bad_count": 0,
                       "total_km_last_14": 0},
    }
    text = llm_prompt.format_context_for_llm(ctx)
    assert "Выполнение плана по неделям" in text
    assert "план 30 км" in text


def test_context_without_compliance_has_no_block():
    ctx = {
        "last_runs": [], "last_races": [], "current_week": None,
        "next_week": None, "week_idx": 0, "weeks_total": 0,
        "heuristics": {"avg_pace_min_per_km": None, "hard_or_bad_count": 0,
                       "total_km_last_14": 0},
    }
    assert "Выполнение плана" not in llm_prompt.format_context_for_llm(ctx)
