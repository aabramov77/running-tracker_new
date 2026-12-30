import pytest

from conftest import fit_generator
from run_structure import segments, repeats, steady, planned_reps, deviation, guess_type


def test_watch_segments(fit_module):
    data = fit_module.parse_fit_file(fit_generator().build_workout())
    reps = repeats(segments(data))
    assert len(reps) == 4 and not steady(data)
    for s in reps:
        assert (s["dist_km"], s["pace"], s["avg_hr"], s["max_hr"]) == (2, 275, 167, 175)
    assert guess_type(data, data["date"], 17, None, []) == "interval"
    short = fit_module.parse_fit_file(fit_generator().build_workout("strides"))
    assert segments(short)[0]["dist_km"] == 6
    assert [s["duration_sec"] for s in repeats(segments(short))] == [20]*4
    assert guess_type(short, short["date"], 7, None, []) == "easy"


def test_steps():
    laps = [dict(step=i, role="rest" if i % 2 else "work", duration_sec=30)
            for i in range(11)]
    assert len(repeats(segments(dict(laps=laps)))) == 6
    assert guess_type(dict(laps=laps), None, 6, None, []) == "interval"
    for role in ("work", "warmup"):
        data = dict(laps=[dict(step=1, role=role), laps[2]])
        assert not repeats(segments(data)) and not steady(data)
    assert steady(dict(laps=[laps[0], dict(role="work")]))
    assert segments(dict(laps=[{}])) == []


@pytest.mark.parametrize("text,expected", [
    ("4×2 км по 4:38–4:42 (пульс 162–168), пауза 2:00", (4, (278,282), (162,168))),
    ("Порог 3×8 мин по 5:25–5:30 / 2 мин", (3, (325,330), None)),
    ("4×2 км ПОРОГ 4:30–4:34 (166–172), пауза 2:30", (4, (270,274), (166,172))),
    ("4×1000 м @ пульс 163–169 / трусца 2:30", (4, None, (163,169))),
    ("4×2 км, пауза 2:30", (4, None, None)),
    ("5×1 км, темп 4:30–4:35", (5, (270, 275), None)),
    ("5×1 км, 4:30–4:35", (5, (270, 275), None)),
    ("5×1 км, по 4:30", (5, (270, 270), None)),
    ("6×800 м, темп 3:20", (6, (200, 200), None)),
    ("5×1 км, темп 4:30–4:35 / 2 мин", (5, (270, 275), None)),
    ("5×1 км, по 4:30 / пауза 2:00", (5, (270, 270), None)),
    ("5×1 км, темп 4:30–4:35 (пульс 162–168)", (5, (270, 275), (162, 168))),
    ("5×1 км, темп 4:30 через 400 м трусцой", (5, (270, 270), None)),
    ("6×800 м, темп 3:20 / 2 мин", (6, (200, 200), None)),
    ("6×800 м, по 3:20 /км (ЧСС до 165) / 400 м по 6:00", (6, (200, 200), (None, 165))),
    ("5×1 км, 4:30–4:35 (162–168) через 400 м по 6:00", (5, (270, 275), (162, 168))),
    ("5×1 км, темп 4:30 / 400 м по 6:00 (пульс до 140)", (5, (270, 270), None)),
    ("5×1 км, 3:00", (5, None, None)),
    ("5×1 км, пауза 400 м по 6:00", (5, None, None)),
    ("5×1 км, по 6:00 заминка 2 км", (5, None, None)),
    ("5×1 км, разминка 2 км по 6:00", (5, None, None)),
    ("5×1 км, заминка 2 км по 6:00", (5, None, None)),
    ("5×1 км, 2 км по 6:00", (5, None, None)),
    ("5×1 км, пауза 400 м, по 6:00", (5, None, None)),
    ("Подъёмы 10×45 с + 10 мин по 5:50–6:05", (10, None, None)),
    ("10×45 с в подъём + 10 мин по 5:50–6:05 (пульс 145–155)", (10, None, None)),
    ("3 км разминка + 3×1 км по 4:30–4:32 / пауза 3:00 + 2 км заминка", (3, (270, 272), None)),
    ("2×2 км по 5:33–5:36 / 2 мин + 4×200 м", None),
    ("40 мин легко (Б: 3×3 км в темпе)", None),
])
def test_goal(text, expected):
    assert planned_reps(text) == (dict(zip(("count","pace","hr"), expected)) if expected else None)


@pytest.mark.parametrize("text,pace,hr", [
    ("3×2 км 4:32, пауза 2:30", (272, 272), None),
    ("5×1 км 3:00", None, None),
    ("5×1 км 3:00, заминка 10 мин трусцой", None, None),
    ("5×1 км 4:30, 2 мин стоя", (270, 270), None),
    ("8×400 м по 1:30", (225, 225), None),
    ("6×800 м за 2:34", (193, 193), None),
    ("6×800 м по 3:20/км", (200, 200), None),
    ("5×1 км пульс до 150", None, (None, 150)),
    ("5×1 км пульс до 140–150", None, (None, 150)),
    ("5×1 км (до 150–160)", None, (None, 160)),
    ("6×1 км пульс 165", None, (165, 165)),
    ("10 км (3×2 км по 5:00)", (300, 300), None),
    ("10 км (3×2 км по 5:00) + ОФП. (Б: 40 мин легко.)", (300, 300), None),
    ("5×1 км, темп 4:30–4:35 (пульс 162–168).", (270, 275), (162, 168)),
])
def test_garmin_goal(text, pace, hr):
    result = planned_reps(text)
    assert result["pace"] == pace and result["hr"] == hr
    assert "choice" not in result


@pytest.mark.parametrize("separator", [" ", ", "])
@pytest.mark.parametrize("series,rest", [
    ("5×1 км", "3:00 трусцой"),
    ("5×1 км", "3:00 отдых"),
    ("6×800 м", "2:30 трусцой"),
    ("6×800 м", "2:30 пауза стоя"),
    ("6×800 м", "2:30 отд."),
    ("5×1 км", "3:00 трусцой по 6:00"),
    ("5×1 км", "3:00 трусцой 6:00 мин/км"),
    ("5×1 км", "3:00 трусцой, заминка 2 км"),
    ("5×1 км", "3:00, отдых"),
])
def test_rest_time_is_not_a_pace_goal(series, separator, rest):
    goal = planned_reps(series + separator + rest)
    assert goal["pace"] is None and "choice" not in goal


@pytest.mark.parametrize("text", [
    "5×1 км, 4:30 / 2 мин",
    "5×1 км 4:30 через 400 м трусцой",
    "5×1 км 4:30 через 0,4 км трусцой",
    "5×1 км, 4:30 / 1,5 мин",
    "5×1 км 4:30 / пауза 2:00",
    "5×1 км 4:30 400 м трусцой",
    "5×1 км, 4:30 трусцой 2 мин",
    "5×1 км 4:30 (отд. 1:30)",
    "5×1 км 4:30, пауза 90 с",
    "5×1 км 4:30/км трусцой",
    "5×1 км, по 4:30 отдых",
])
def test_pace_with_separate_rest_or_explicit_unit(text):
    assert planned_reps(text) == dict(count=5, pace=(270, 270), hr=None)


def test_pace_and_pulse_before_recovery():
    assert planned_reps("5×1 км 4:30 (пульс 160) 400 м трусцой") == dict(
        count=5, pace=(270, 270), hr=(160, 160))


def test_ambiguous_goal_and_upper_hr():
    goal = planned_reps("6×800 м по 3:20")
    assert goal == dict(count=6, pace=None, hr=None, choice=dict(
        pace=(200, 200), meters=800, seg_sec=(200, 200), converted=(250, 250)))
    assert deviation(252, goal["pace"], "pace") == ""
    for value in (140, 150):
        assert deviation(value, (None, 150), "hr") == "в цели"
    assert deviation(154, (None, 150), "hr") == "выше цели на 4 уд/мин"


def test_repeat_goals_in_coach_block():
    from llm_prompt import format_run_focus

    laps = [dict(step=i, role="work" if i % 2 == 0 else "rest",
                 dist_km=0.8 if i % 2 == 0 else 0, duration_sec=201.6 if i % 2 == 0 else 90,
                 avg_hr=140) for i in range(11)]
    focus = dict(run={}, laps=laps, planned=dict(week=1, text="6×800 м по 3:20"))
    text = format_run_focus(focus)
    assert "повторов 6 из 6, цель (темп) неоднозначна: 3:20 мин/км или 800 м за 3:20 (4:10 мин/км)" in text
    assert "темп 4:12/км" in text
    assert all(word not in text for word in ("цели на", "в цели", "None"))
    focus["planned"]["text"] = "6×800 м, 2:30 трусцой"
    text = format_run_focus(focus)
    assert "повторов 6 из 6" in text
    assert all(word not in text for word in ("цель (темп)", "цели на", "в цели"))
    focus["planned"]["text"] = "6×800 м пульс до 150"
    text = format_run_focus(focus)
    assert "цель (пульс): до 150" in text and "None" not in text
    assert text.count("пульс 140 (в цели)") == 6
    focus["planned"]["text"] = "6×800 м, темп 4:10–4:15 (пульс 138–145) / 2 мин"
    text = format_run_focus(focus)
    assert "цель (темп): 4:10–4:15, цель (пульс): 138–145" in text
    assert text.count("темп 4:12/км (в цели), пульс 140 (в цели)") == 6


@pytest.mark.parametrize("value,expected", [
    (278, "в цели"), (280, "в цели"), (282, "в цели"),
    (277, "в допуске: быстрее цели на 1 с/км"),
    (273, "в допуске: быстрее цели на 5 с/км"),
    (272, "быстрее цели на 6 с/км"),
    (283, "в допуске: медленнее цели на 1 с/км"),
    (287, "в допуске: медленнее цели на 5 с/км"),
    (288, "медленнее цели на 6 с/км"),
])
def test_pace_deviation(value, expected):
    assert deviation(value, (278, 282), "pace") == expected


@pytest.mark.parametrize("value,expected", [
    (165, "в цели"),
    (159, "в допуске: ниже цели на 3 уд/мин"), (158, "ниже цели на 4 уд/мин"),
    (171, "в допуске: выше цели на 3 уд/мин"), (172, "выше цели на 4 уд/мин"),
])
def test_hr_deviation(value, expected):
    assert deviation(value, (162, 168), "hr") == expected


def test_long_run():
    runs = [dict(date="2026-12-14", dist=10.1), dict(date="2026-12-13", dist=21),
            dict(date="2026-12-19", dist=17, deleted=True)]
    def guess(dist, day="sun"):
        return guess_type({}, "2026-12-20", dist, day, runs)
    assert guess(15.2) == guess(16, None) == "long"
    assert guess(9) == guess(15, None) == guess(9, "mon") == "easy"
