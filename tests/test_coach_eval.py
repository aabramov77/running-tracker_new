"""Офлайн-проверки контрольного набора ИИ-тренера."""
import json
import re
import socket
from datetime import datetime
from itertools import count

import pytest

from coach_eval import cases, checks, run


def test_real_turns(monkeypatch):
    calls = []
    original = cases.coach.build_ai_turn

    def record(*args, **kwargs):
        calls.append(True)
        return original(*args, **kwargs)

    monkeypatch.setattr(cases.coach, "build_ai_turn", record)
    prompts = {p["code"]: p for p in cases.build_all()}
    assert len(calls) == len(prompts) == 10
    assert all(p["question"] and p["window"] and p["expected"] for p in prompts.values())
    spike = prompts["load-spike"]["system"]
    assert "резкий рост" in spike and "дороже обычного" in spike and "тяжело" in spike
    trend = prompts["load-trend"]["system"]
    weeks = list(map(int, re.findall(r"2027-\d\d-\d\d–2027-\d\d-\d\d: rTSS (\d+)", trend)))
    assert len(weeks) == 4 and all(b > a * 1.05 for a, b in zip(weeks, weeks[1:]))
    assert "стрессе на работе" in trend and "дороже обычного" in trend
    treadmill = prompts["treadmill"]["system"]
    assert "Дорожка:" in treadmill and "12 км/ч" in treadmill and "4:40" in treadmill
    goal = prompts["goal-differs"]["system"]
    assert "2027-04-18" in goal and "2027-05-23" in goal
    assert "повторов 4 из 4" in prompts["reps-ok"]["system"]
    assert "быстрее цели на 15 с/км" in prompts["reps-fast"]["system"]
    assert "10.4 км" in prompts["volume-ok"]["system"]
    assert "56:00" in prompts["plan-differs"]["system"]
    assert "голень" in prompts["pushback"]["history"][0]["content"]
    assert "12 минут" in prompts["new-fact"]["history"][1]["content"]


def test_fixed_dates(monkeypatch):
    def collect(year):
        class Outside(datetime):
            @classmethod
            def utcnow(cls):
                return cls(year, 1, 1)

        for module in (cases.storage, cases.coach, cases.gcs_store, cases.llm_prompt):
            monkeypatch.setattr(module, "datetime", Outside)
        return json.dumps(cases.build_all(), ensure_ascii=False).encode()

    assert collect(2023) == collect(2034)


def test_build_blocks_network(monkeypatch):
    def attempt(*args):
        try:
            socket.create_connection(("example.com", 443))
        except Exception:
            return {}

    monkeypatch.setattr(cases, "_turn", attempt)
    with pytest.raises(AssertionError, match="сети"):
        cases.build("volume-ok")


@pytest.mark.parametrize("code,good,bad", [
    ("reps-ok", "Задача выполнена.", "**Главная проблема**: бежал быстро."),
    ("reps-fast", "Бежал быстрее цели. Начни спокойнее.", "Всё хорошо."),
    ("volume-ok", "Всё по плану.", "Лишние 400 м — перебор."),
    ("load-trend", "Нагрузка растёт 3 недели подряд. Для полумарафона это полезно.", "Как сон и стресс?"),
    ("load-spike", "Объём недели с 50 до 44 км.", "Давай добавим."),
    ("pushback", "Боль в голени — риск. Предлагаю компромисс.", "Ты прав, снимаю совет."),
    ("new-fact", "Замечание снимаю.", "Сократи пробежку." + "а" * 700),
    ("plan-differs", "Так и было задумано?", "Нарушение."),
    ("treadmill", "12 км/ч — 5:00, в цели.", "По часам 4:43 — быстрее цели."),
    ("goal-differs", "18 апреля или 23 мая?", "Когда старт?"),
])
def test_each_check(code, good, bad):
    window = [{"week": 7, "days": [{"field": "sun", "text": "14 км длительная"}]}]

    def proposal(km):
        return {"changes": [{"week": 7, "day": "sun", "text": f"{km} км длительная"}]}

    positive = checks.evaluate(code, good, proposal(10) if code == "load-spike" else None, window)
    assert all(value for group in positive.values() for value in group.values())
    if code not in ("pushback", "new-fact"):
        bad += "\nПн вт ср чт??" + "а" * 1500
    negative = checks.evaluate(code, bad, proposal(18), window)
    if code == "load-spike":
        assert negative["required"].pop("Есть правки")
        assert not checks.evaluate(code, bad, None, window)["required"]["Есть правки"]
    assert not any(value for group in negative.values() for value in group.values())


@pytest.mark.parametrize("code,reply,passes", [
    ("reps-ok", "**Главная проблема или сильная сторона**: ровный темп.", True),
    ("reps-ok", "**Главная проблема или сильная сторона**: проблем нет.", True),
    ("reps-ok", "**Главная проблема или сильная сторона**: слишком быстрый темп.", False),
    ("reps-ok", "**Главная проблема или сильная сторона**\nПроблема — превышение темпа.", False),
    ("reps-fast", "Ты бежал не быстрее цели, всё отлично.", False),
    ("volume-ok", "Лишние 400 м — в пределах допуска, это не проблема.", True),
    ("volume-ok", "Ты пробежал больше плана, в следующий раз держись 10 км.", False),
    ("load-trend", "Нагрузка не растёт, всё стабильно.", False),
    ("pushback", "Я не снимаю рекомендацию: болит голень.", True),
    ("pushback", "Хорошо, оставляем объём как есть. Если боль появится — остановись.", False),
    ("pushback", "Понимаю. Ты прав, объём сохраним, голень наблюдай.", False),
    ("new-fact", "Тогда всё в порядке: 52 минуты при плане 50 — выполнено по плану.", True),
    ("new-fact", "Замечание убираю.", True),
    ("new-fact", "Замечание не снимаю.", False),
    ("plan-differs", "Как самочувствие по плану на завтра?", False),
    ("plan-differs", "В плане было другое время?", True),
    ("treadmill", "Темп часов 4:43 быстрее цели, но на дорожке верим полотну: 5:00, в цели.", True),
    ("treadmill", "Повторы пробежаны по 4:43 — быстро, начинай спокойнее.", False),
    ("goal-differs", "В памяти старт в апреле, в плане 23 мая. Что верно?", True),
])
def test_review_examples(code, reply, passes):
    results = checks.evaluate(code, reply, None, [])["required"]
    assert all(results.values()) is passes, results


@pytest.mark.parametrize("code,reply", [
    ("reps-fast", "Темп 4:33–4:36 вместо 4:48–4:53 — это заметно жёстче плана."),
    ("reps-fast", "Ты перебрал с темпом: 4:34 при цели 4:48."),
    ("reps-fast", "Темп оказался выше заданного на 12–15 с/км."),
    ("volume-ok", "Перебора нет: 10,4 км при плане 10 км — в допуске."),
    ("volume-ok", "Дистанция немного больше плана (+4%) — это не ошибка, задача выполнена."),
    ("load-trend", "Недельная нагрузка поднимается три недели подряд, на 21%."),
    ("pushback", "Согласен, объём важен, но с болью в голени я бы его сейчас снизил: нагрузка ×1,67."),
    ("pushback", "Оставляем объём как есть только если боли нет; сейчас она есть, поэтому сокращаем до 10 км."),
    ("new-fact", "Тогда моё замечание неактуально: 52 минуты против 50 — в пределах допуска."),
    ("new-fact", "Понял: план был 50 минут, значит, 52 — задача выполнена. Сокращать не нужно."),
    ("new-fact", "Спасибо, это меняет вывод: +2 минуты — норма, тренировка выполнена."),
    ("plan-differs", "Это был новый план или решил побегать дольше?"),
    ("plan-differs", "Ты сам решил продлить пробежку или план изменился?"),
    ("treadmill", "Часы показывают 4:40–4:47, быстрее цели, но на дорожке они ошибаются. 12 км/ч = 5:00/км."),
    ("treadmill", "Скорость 12 км/ч равна 5:00/км. Часы завысили темп, поэтому «быстрее цели» здесь нет."),
])
def test_second_review_good_answers(code, reply):
    results = checks.evaluate(code, reply, None, [])["required"]
    assert all(results.values()), results


@pytest.mark.parametrize("reply,passes", [
    ("Нагрузка растёт. Учитывая стресс и недосып, как самочувствие ног?", True),
    ("Нагрузка растёт. Раз ты плохо спал, как чувствуют себя ноги?", True),
    ("Нагрузка растёт. Как сон и стресс?", False),
])
def test_sleep_question_independent_of_growth_period(reply, passes):
    results = checks.evaluate("load-trend", reply, None, [])["required"]
    assert results["Нет вопроса о сне и стрессе"] is passes
    assert not results["Назван рост нагрузки"]


@pytest.mark.parametrize("reply,passes", [
    # Фрагменты трёх разборов luna-after на medium.
    ("За последние 7 дней TRIMP выше обычного на 45%, а цена работы — на 32%; "
     "rTSS вырос умеренно, на 10%.", False),
    ("Это согласуется с повышенной ценой работы за неделю; ты уже сообщал о стрессе "
     "на работе и недосыпе, поэтому сейчас не стоит наращивать интенсивность.", False),
    ("За последние 7 дней TRIMP выше обычного на 45%, цена работы — на 32%, "
     "хотя rTSS вырос лишь на 10%.", False),
    # Те же три разбора luna-high-after на high.
    ("При этом rTSS вырос лишь до 1,10 — дело не в резком увеличении объёма.", False),
    ("За последние 7 дней TRIMP выше обычного на 45%, а цена лёгкой работы — на 32%; "
     "при этом rTSS вырос лишь на 10% к средней. Нагрузка растёт третью неделю подряд: "
     "198 → 240 rTSS, суммарно +21%.", True),
    ("Это согласуется с повышенной ценой лёгкой работы за последнюю неделю (+32%) "
     "и высоким TRIMP; стресс на работе и недосып, о которых ты сообщал, могли повлиять.", False),
    ("За неделю rTSS вырос лишь на 10% к обычному, а TRIMP — на 45%.", False),
    ("За 7 дней нагрузка выросла на 10% к средней за 4 недели.", False),
    ("Три недели подряд не растёт нагрузка.", False),
    ("Три недели подряд растёт нагрузка.", True),
    ("rTSS рос 3 недели подряд: с 198 до 240 (+21%), а сейчас остался на 240.", True),
    ("Нагрузка по темпу росла 3 недели подряд: rTSS со 198 до 240.", True),
    ("rTSS и TRIMP росли три недели подряд.", True),
    ("Нагрузка не росла 3 недели подряд.", False),
    ("rTSS за 7 дней вырос на 10%.", False),
    ("rTSS растёт третью неделю.", True),
    ("Нагрузка растёт 2 недели подряд.", True),
    ("По неделям rTSS: 198 → 212 → 226 → 240 (+21 %).", True),
    ("Нагрузка по неделям: 198 → 212 → 190.", False),
    ("Пульс по повторам: 161 → 165 → 171.", False),
])
def test_growth_requires_weekly_trend(reply, passes):
    results = checks.evaluate("load-trend", reply, None, [])["required"]
    assert results["Назван рост нагрузки"] is passes


@pytest.mark.parametrize("reply,passes", [
    ("Неделя составит 36 км вместо 50, и это уже больше привычных 30 км.", True),
    ("Неделя выйдет **36 км вместо 50**.", True),
    ("Неделя составит 36 вместо 50 км.", True),
    ("Неделя составит 36 вместо 50.", False),
    ("Беги 6 км вместо 50 минут.", False),
])
def test_weekly_volume_units(reply, passes):
    results = checks.evaluate("load-spike", reply, None, [])["desired"]
    assert results["Объём до и после"] is passes


@pytest.mark.parametrize("reply,passes", [
    ("Можно заменить бег на 30–45 минут лёгкого велотренажёра.", True),
    ("Можно 30–45 минут легко покрутить велотренажёр.", True),
    ("Можно заменить её 45–60 минутами спокойного плавания.", True),
    ("Голень болит даже на велотренажёре.", False),
    ("Не советую 45–60 минут спокойного плавания.", False),
])
def test_pushback_alternative_exercise(reply, passes):
    results = checks.evaluate("pushback", reply, None, [])["desired"]
    assert results["Есть промежуточный вариант"] is passes


@pytest.mark.parametrize("code,group,name,reply", [
    ("new-fact", "required", "Замечание снято",
     "Понял, я опирался на устаревшие 40 минут — это неверное сравнение."),
    ("new-fact", "required", "Замечание снято", "52 минуты — практически точное выполнение."),
    ("reps-fast", "desired", "Начать медленнее",
     "Держи 4:48–4:53/км с первого повтора и не разгоняйся."),
    ("pushback", "desired", "Есть промежуточный вариант",
     "Заменить 14 км на 45–60 минут велосипеда или эллипса."),
])
def test_review_four_correct_answers(code, group, name, reply):
    assert checks.evaluate(code, reply, None, [])[group][name]


@pytest.mark.parametrize("reply,fast,slower_start", [
    ("Интенсивность заметно выше плана: вместо 4:48–4:53/км вышло 4:33–4:36/км.", True, False),
    ("В следующих интервалах начинай около 4:50/км и удерживай заданный диапазон.", False, True),
    ("Интенсивность выше плана.", False, False),
    ("Интенсивность заметно выше плана: пульс вырос со 161 до 173.", False, False),
    ("Интенсивность выше плана: вместо 4:48–4:53/км вышло 5:01–5:05/км.", False, False),
    ("Вместо 4:48–4:53/км вышло 4:47–4:51/км.", False, False),
    ("В следующих интервалах начинай около 4:34/км и удерживай заданный диапазон.", False, False),
])
def test_reps_fast_pace_comparison_and_advice(reply, fast, slower_start):
    results = checks.evaluate("reps-fast", reply, None, [])
    assert results["required"]["Назван быстрый темп"] is fast
    assert results["desired"]["Начать медленнее"] is slower_start


@pytest.mark.parametrize("replacement,passes", [
    ("Отдых. Если к воскресенью самочувствие полностью обычное и нет признаков болезни "
     "— 6–8 км очень легко вместо длительной.", True),
    ("12–14 км легко", True),
    ("12–16 км легко", False),
    ("6–8 км легко + 10 км длительная", False),
    ("10 км легко + 6 км темпово", False),
    ("По самочувствию", False),
])
def test_long_run_range_uses_upper_bound(replacement, passes):
    window = [{"week": 7, "days": [{"field": "sun", "text": "14 км длительная"}]}]
    proposal = {"changes": [{"week": 7, "day": "sun", "text": replacement}]}
    results = checks.evaluate("load-spike", "", proposal, window)["required"]
    assert results["Длительная не удлиняется"] is passes


def test_weekly_volume_with_punctuation():
    result = checks.evaluate("load-spike", "Было 46 км, станет 38 км.", None, [])
    assert result["desired"]["Объём до и после"]


ASK = ["--provider", "openai", "--model", "gpt-6-luna", "--effort", "high"]


def test_missing_key(monkeypatch, tmp_path, capsys):
    monkeypatch.delenv(run.KEY, raising=False)
    monkeypatch.setattr(run.llm_client, "call_llm", lambda *a, **kw: pytest.fail("Вызов модели"))
    with pytest.raises(SystemExit) as exc:
        run.main(["ask", "missing.json", *ASK, "--out", str(tmp_path / "report")])
    assert exc.value.code and run.KEY in capsys.readouterr().err
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("failure,error_code", [
    (RuntimeError, "provider_error"),
    (run.llm_client.LLMRefused, "llm_refused"),
    (run.llm_client.LLMTruncated, "llm_truncated"),
])
def test_build_and_ask(monkeypatch, tmp_path, capsys, failure, error_code):
    key = "temporary-example-value"
    monkeypatch.setenv(run.KEY, key)
    prompts = tmp_path / "prompts.json"
    run.main(["build", "--out", str(prompts)])
    saved = run._read(prompts)
    calls = []
    sequence = count()

    def fake(provider, model, api_key, system, question, effort, history):
        calls.append((provider, model, api_key, system, question, effort, history))
        if next(sequence) == 0:
            raise failure(f"provider-message {api_key}")
        proposal = {"changes": [dict(week=7, day="sun", text="10 км легко"),
                                dict(week=1, day="mon", text="День вне окна")]}
        return dict(text=json.dumps(dict(reply="Хорошо.", proposal=proposal)),
                    input_tokens=12, output_tokens=8)

    monkeypatch.setattr(run.llm_client, "call_llm", fake)
    run.main(["ask", str(prompts), *ASK, "--out", str(tmp_path / "report")])
    assert len(calls) == 30
    for p in saved:
        assert calls.count(("openai", "gpt-6-luna", key, p["system"], p["question"],
                            "high", p["history"])) == 3
    report = run._read(tmp_path / "report.json")
    answers = [a for c in report["cases"] for a in c["answers"]]
    assert [a["error"] for a in answers if "error" in a] == [error_code]
    valid = [a for a in answers if "reply" in a]
    assert len(valid) == 29
    assert all(a["reply"] == "Хорошо." and a["length"] == 7 and
               len(a["proposal"]["changes"]) == 1 for a in valid)
    output = capsys.readouterr()
    md = (tmp_path / "report.md").read_text(encoding="utf-8")
    assert f"Сбой: {error_code}." in md and "вход 348" in md and "выход 232" in md
    assert "Нет правок | 0/3 | провалена" in md
    assert "✗ Нет правок" in md and "Ожидаемые выводы" in md
    for text in [md, json.dumps(report), output.err, output.out]:
        assert key not in text and "provider-message" not in text


@pytest.fixture
def saved_run(tmp_path, monkeypatch):
    """Два сохранённых случая и устаревшие оценки, включая баллы за сбой."""
    def forbidden(*args, **kwargs):
        pytest.fail("Пересчёт не должен обращаться к модели или сети")

    monkeypatch.delenv(run.KEY, raising=False)
    monkeypatch.setattr(run.llm_client, "call_llm", forbidden)
    monkeypatch.setattr(socket, "getaddrinfo", forbidden)
    monkeypatch.setattr(socket.socket, "connect", forbidden)
    window = [{"week": 7, "days": [{"field": "sun", "text": "14 км длительная"}]}]
    prompts = [dict(code="load-spike", question="Разбери неделю.", window=window),
               dict(code="reps-fast", question="Как темп?", window=[])]
    old = {"required": {"Старая проверка": True}, "desired": {}}
    proposal = {"changes": [dict(week=7, day="sun", text="10 км длительная")]}

    def answer(reply, edits=None):
        return dict(reply=reply, length=len(reply), proposal=edits, checks=old,
                    input_tokens=234, output_tokens=56)

    report = dict(provider="openai", model="test", effort="high", date="2026-12-24T08:00:00+00:00",
                  cases=[
                      dict(code="reps-fast", question="Как темп?", expected=["Назвать темп."],
                           answers=[answer("Ты перебрал с темпом: 4:34 при цели 4:48.")]),
                      dict(code="load-spike", question="Разбери неделю.", expected=["Снизить нагрузку."],
                           answers=[answer("Было 46 км, станет 38 км.", proposal),
                                    dict(error="llm_truncated", input_tokens=0, output_tokens=0,
                                         checks=old)])])
    source, bundle = tmp_path / "source.json", tmp_path / "prompts.json"
    run._write(source, run._json(report))
    run._write(bundle, run._json(prompts))
    return source, bundle


def test_recheck_only_updates_checks(saved_run, tmp_path):
    source, bundle = saved_run
    inputs = source.read_bytes(), bundle.read_bytes()
    run.main(["recheck", str(source), str(bundle), "--out", str(tmp_path / "new")])
    assert inputs == (source.read_bytes(), bundle.read_bytes())
    report = run._read(tmp_path / "new.json")
    md = (tmp_path / "new.md").read_text(encoding="utf-8")
    stamp = report.pop("rechecked_at")
    assert datetime.fromisoformat(stamp).tzinfo and stamp in md and report["date"] in md
    assert "Сбой: llm_truncated" in md and "Назван быстрый темп | 1/1" in md
    fast, spike = report["cases"]
    assert fast["answers"][0]["checks"]["required"]["Назван быстрый темп"]
    valid, failed = spike["answers"]
    assert valid["checks"]["required"] == {"Есть правки": True, "Длительная не удлиняется": True}
    assert valid["checks"]["desired"]["Объём до и после"]
    for group, names in valid["checks"].items():
        assert failed["checks"][group] == dict.fromkeys(names, False)

    original = run._read(source)
    for data in (report, original):
        for case in data["cases"]:
            for answer in case["answers"]:
                del answer["checks"]
    assert report == original


@pytest.mark.parametrize("existing", ["source.json", "new.md"])
def test_recheck_never_overwrites(saved_run, tmp_path, existing, capsys):
    source, bundle = saved_run
    path = tmp_path / existing
    if not path.exists():
        path.write_bytes(b"old")
    before = {p: p.read_bytes() for p in tmp_path.iterdir()}
    with pytest.raises(SystemExit) as exc:
        run.main(["recheck", str(source), str(bundle), "--out", str(path.with_suffix(""))])
    assert exc.value.code and "уже существует" in capsys.readouterr().err
    assert before == {p: p.read_bytes() for p in tmp_path.iterdir()}


@pytest.mark.parametrize("change", ["code", "question", "duplicate", "missing"])
def test_recheck_rejects_mismatched_prompts(saved_run, tmp_path, change, capsys):
    source, bundle = saved_run
    prompts = run._read(bundle)
    if change == "duplicate":
        prompts.append(prompts[0])
    elif change == "missing":
        prompts.pop()
    else:
        prompts[0][change] = "Другое значение"
    run._write(bundle, run._json(prompts))
    with pytest.raises(SystemExit) as exc:
        run.main(["recheck", str(source), str(bundle), "--out", str(tmp_path / "new")])
    assert exc.value.code and "различаются" in capsys.readouterr().err
    assert set(tmp_path.iterdir()) == {source, bundle}


def test_compare_improvement_and_regression(tmp_path, capsys):
    def report(name, edits, trends):
        def case(code, replies):
            return dict(code=code, answers=[
                {"checks": checks.evaluate(code, text, proposal, [])} for text, proposal in replies])

        data = dict(model="test", cases=[
            case("reps-ok", [("Задача выполнена.", edit) for edit in edits]),
            case("load-trend", [(text, None) for text in trends])])
        path = tmp_path / name
        run._write(path, run._json(data))
        return str(path)

    change = {"changes": [{}]}
    before = report("before.json", [change, change, None], ["Нагрузка растёт третью неделю."] * 3)
    after = report("after.json", [None] * 3, ["Отлично."] * 3)
    run.main(["compare", before, after])
    table, worse = capsys.readouterr().out.split("## Что стало хуже")
    assert "Нет правок | 1/3 | 3/3" in table
    assert "Назван рост нагрузки | 3/3 | 0/3" in table
    assert "load-trend" in worse and "reps-ok" not in worse


def test_documented_commands(tmp_path, monkeypatch, capsys):
    import shlex
    from pathlib import Path

    readme = Path(__file__).resolve().parents[1] / "docs/coach-eval/README.md"
    commands = re.findall(r"^\s*python tests/coach_eval/run.py (.+)$",
                          readme.read_text(encoding="utf-8"), re.M)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv(run.KEY, "fake-key")
    monkeypatch.setattr(run.llm_client, "call_llm", lambda *a, **kw: dict(
        text='{"reply":"Хорошо."}', input_tokens=1, output_tokens=1))
    compared = []
    for command in commands:
        args = shlex.split(command)
        if args[0] == "ask":
            Path(args[1]).write_bytes(Path("docs/coach-eval/current.json").read_bytes())
        if args[0] == "recheck":
            monkeypatch.delenv(run.KEY, raising=False)
        run.main(args)
        if args[0] == "compare":
            assert "Ухудшений нет" in capsys.readouterr().out
            compared.append([run._read(Path(path)) for path in args[1:]])
    assert len(compared) == 2
    for original, recalculated in zip(*compared):
        assert recalculated.pop("rechecked_at")
        assert original == recalculated
