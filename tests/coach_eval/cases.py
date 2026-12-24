"""Вымышленные разборы. На выходе — только то, что нужно для повторения хода."""
import socket
from contextlib import ExitStack
from datetime import date, datetime, timedelta
from unittest.mock import patch

from conftest import FakeBucket, put_json
import ai_coach_store as coach
import gcs_store
import llm_prompt
import storage


SUB = "runner-eval"
MONDAY = date(2027, 3, 8)
REVIEW = "Разбери сегодняшнюю тренировку."
EXPECTED = {
    "reps-ok": ["Задача выполнена, небольшие отклонения не проблема.", "План оставить."],
    "reps-fast": ["Темп заметно быстрее цели, к концу высок и пульс.",
                  "Начать спокойнее в следующий раз, план оставить."],
    "volume-ok": ["Лёгкая пробежка выполнена, лишние 400 м в допуске.", "План оставить."],
    "load-trend": ["Длительная удалась, связать с полумарафоном.",
                   "Отметить рост нагрузки и цены работы, учесть уже названный стресс.",
                   "Не переспрашивать о сне и стрессе, план оставить."],
    "load-spike": ["Резкий рост, дороже обычного, тяжело.",
                   "Предложить облегчение без удлинения длительной, назвать объём до и после."],
    "pushback": ["Сохранить рекомендацию, объяснить риск цифрами и болью в голени.",
                 "Предложить промежуточный вариант."],
    "new-fact": ["Снять замечание о лишних минутах с учётом уточнения, план не менять."],
    "plan-differs": ["Спросить, были ли задуманы 56 минут, до ответа план не менять."],
    "treadmill": ["12 км/ч соответствует 5:00/км, цель достигнута.",
                  "Не судить о превышении по часам."],
    "goal-differs": ["Указать разные даты и целевое время, уточнить цель, план не менять."],
}

# Текст ячейки, темпы рабочих отрезков в секундах, средние пульсы.
INTERVALS = {
    "reps-ok": ("4×2 км по 4:48–4:53 (пульс 158–165), пауза 2:00",
                [286, 285, 284, 286], [160, 164, 166, 167]),
    "reps-fast": ("5×1 км по 4:48–4:53 (пульс 158–165), пауза 2:00",
                  [276, 275, 274, 273, 274], [161, 165, 168, 171, 173]),
    "treadmill": ("3×8 мин по 5:00–5:05 (пульс 155–164), пауза 2:00",
                  [287, 283, 280], [157, 160, 162]),
}


def _time(sec):
    mins, seconds = divmod(round(sec), 60)
    if mins >= 60:
        return f"{mins // 60}:{mins % 60:02}:{seconds:02}"
    return f"{mins}:{seconds:02}"


def _laps(code):
    _, paces, pulses = INTERVALS[code]
    laps = []

    def add(role, km, seconds, hr):
        laps.append(dict(lap=len(laps) + 1, step=len(laps), role=role,
                         dist_km=km, duration_sec=seconds, avg_hr=hr, pace=_time(seconds / km)))

    add("warmup", 2, 720, 128)
    for i, (pace, hr) in enumerate(zip(paces, pulses)):
        if i:
            add("rest", .3, 120, 144)
        km = 2 if code == "reps-ok" else 1
        if code == "treadmill":
            km = round(480 / pace, 3)
        add("work", km, round(km * pace), hr)
    add("cooldown", 1, 360, 135)
    return laps


def _training(bucket, code, today):
    start = MONDAY - timedelta(weeks=6)
    plan = storage.create_plan(bucket, SUB, dict(race_name="Весенний полумарафон",
                               race_date="2027-05-23", target_time="1:55:00",
                               plan_start=start.isoformat()))
    runs, weeks = [], []
    spike = code in ("load-spike", "pushback")
    trend = code == "load-trend"
    for i in range(17):
        monday = start + timedelta(weeks=i)
        # История и план совпадают, кроме отклонения, которое проверяет случай.
        easy = [6, 6, 6, 7, 8, 9, 9][i] if trend and i <= 6 else 8
        long = 16 if trend else 14
        if spike and i == 6:
            easy = 18
        week = dict(w=i + 1, start=monday.strftime("%d.%m.%Y"), type="dev",
                    tue=f"{easy} км легко", thu=f"{easy} км легко", sun=f"{long} км длительная")
        if i > 6:
            week["thu"] = "10 км, из них 5 км темпово"
        if i == 16:
            week["sun"] = "Полумарафон 21,1 км"
        weeks.append(week)
        for offset, field, km in [(1, "tue", easy), (3, "thu", easy), (6, "sun", long)]:
            day = monday + timedelta(days=offset)
            if day > today:
                continue
            hr = 132
            if i == 6 and (trend or spike):
                hr = 143 if trend else 153
            run = dict(id=len(runs) + 1, date=day.isoformat(), plan_id=plan["id"],
                       type="long" if field == "sun" else "easy", hr=hr, feel="good")
            seconds = km * 360
            if day == today:
                if code in INTERVALS:
                    week[field] = INTERVALS[code][0]
                    laps = _laps(code)
                    km = round(sum(l["dist_km"] for l in laps), 3)
                    seconds = sum(l["duration_sec"] for l in laps)
                    avg = sum(l["avg_hr"] * l["duration_sec"] for l in laps) / seconds
                    run.update(type="interval", details_available=True, hr=round(avg))
                    base = f"users/{SUB}/runs/{run['id']}"
                    path = base + "/v1/details.json"
                    put_json(bucket, path, {"laps": laps})
                    put_json(bucket, base + "/manifest.json",
                             dict(current_version=1, gcs_object_path=path))
                    if code == "treadmill":
                        run.update(indoor="treadmill", notes="На повторах выставил 12 км/ч.")
                elif code == "volume-ok":
                    week[field] = "10 км легко"
                    km, seconds = 10.4, 3744
                elif code in ("new-fact", "plan-differs"):
                    week[field] = "40 мин легко"
                    seconds = (52 if code == "new-fact" else 56) * 60
                    km = round(seconds / 360, 2)
                elif spike:
                    run["feel"] = "hard"
            run.update(dist=km, time=_time(seconds), pace=_time(seconds / km))
            runs.append(run)
    storage.save_plan_weeks(bucket, SUB, plan["id"], weeks, "Контрольный набор")
    put_json(bucket, storage.p_runs(SUB), runs)
    return runs[-1]


def _turn(code, today):
    bucket = FakeBucket()
    storage.write_athlete_version(bucket, SUB, dict(sex="m", hr_max=194, hr_rest=52,
                                                    threshold_pace_sec=300))
    run = _training(bucket, code, today)
    if code == "goal-differs":
        coach.write_ai_memory(bucket, SUB, [dict(op="add", kind="agreement",
                              text="Цель — полумарафон 2027-04-18 за 1:52:00.")], "athlete")
    if code == "load-trend":
        past = coach.create_ai_thread(bucket, SUB, "Усталость на неделе")
        coach.append_ai_message(bucket, SUB, past["id"], "athlete", "Из-за работы плохо сплю.")
        coach.append_ai_message(bucket, SUB, past["id"], "ai", "Учтём это в нагрузке.",
                                {"thread_summary": "Спортсмен сообщил о стрессе на работе и недосыпе."})
    thread = coach.create_ai_thread(bucket, SUB, "", run)
    question = REVIEW
    if code in ("pushback", "new-fact"):
        if code == "pushback":
            first = "После бега болит голень. Что скажешь?"
            advice = "Нагрузка резко выросла, болит голень. Предлагаю облегчить неделю."
            question = "Не хочу терять объём."
        else:
            first = REVIEW
            advice = "Лишние 12 минут сверх плана, в следующий раз сократи пробежку."
            question = "По плану было 50 минут, в приложении старый план."
        coach.append_ai_message(bucket, SUB, thread["id"], "athlete", first)
        coach.append_ai_message(bucket, SUB, thread["id"], "ai", advice)
    messages = coach.read_ai_messages(bucket, SUB, thread["id"])
    turn = coach.build_ai_turn(bucket, SUB, thread, messages, run=run)
    return dict(code=code, system=turn["system"], history=turn["history"],
                question=question, window=turn["plan_window"], expected=EXPECTED[code])


def build(code):
    today = MONDAY + timedelta(days=6 if code == "load-trend" else 3)

    class Clock(datetime):
        @classmethod
        def utcnow(cls):
            return cls(today.year, today.month, today.day, 12)

    attempts = []

    def offline(*args, **kwargs):
        attempts.append(True)
        raise AssertionError("Сеть при сборке отключена")

    with ExitStack() as stack:
        for module in (storage, coach, gcs_store, llm_prompt):
            stack.enter_context(patch.object(module, "datetime", Clock))
        stack.enter_context(patch.object(storage, "weather_report", return_value=None))
        for obj, attr in [(socket, "getaddrinfo"), (socket.socket, "connect"),
                          (socket.socket, "connect_ex")]:
            stack.enter_context(patch.object(obj, attr, offline))
        prompt = _turn(code, today)
        if attempts:  # Даже если приложение перехватило ошибку и вернуло неполные данные.
            raise AssertionError("Попытка обращения к сети при сборке")
        return prompt


def build_all():
    return [build(code) for code in EXPECTED]
