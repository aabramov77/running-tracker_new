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
    ("Подъёмы 10×45 с + 10 мин по 5:50–6:05", (10, None, None)),
    ("10×45 с в подъём + 10 мин по 5:50–6:05 (пульс 145–155)", (10, None, None)),
    ("3 км разминка + 3×1 км по 4:30–4:32 / пауза 3:00 + 2 км заминка", (3, (270, 272), None)),
    ("2×2 км по 5:33–5:36 / 2 мин + 4×200 м", None),
    ("40 мин легко (Б: 3×3 км в темпе)", None),
])
def test_goal(text, expected):
    assert planned_reps(text) == (dict(zip(("count","pace","hr"), expected)) if expected else None)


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
