"""Синтетические данные демо-стенда (change ux-expert-agent, задача 1.3).

Заводятся только через маршруты API (design, решение 9): те же хендлеры, что
и у настоящего сайта, — формат данных не расходится с приложением. Даты
считаются от дня запуска: старт плана всегда в будущем, выполненный и
пропущенный дни и перерыв не меньше 7 дней — в прошлом (спека ux-demo-stand,
«Данные спортсмена» и «Данные новичка и тренера»).

Служебные исключения — не данные спортсмена: одобрение учёток и флаг тренера
в реестре делает сам сервер (storage.set_user_status, set_coach_flag), потому
что маршрут одобрения админский, а четвёртого токена у стенда нет.

Имена, адреса и все числа вымышленные.
"""
import itertools
import sys
from datetime import date, timedelta

from pathlib import Path

DEMO_DIR = Path(__file__).resolve().parent
TESTS_DIR = DEMO_DIR.parent
REPO = TESTS_DIR.parent
for _path in (str(TESTS_DIR), str(REPO)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import compliance                     # noqa: E402 — чистый модуль без облака
import json                           # noqa: E402

# ── Учётки стенда ─────────────────────────────────────────────────────────────
# kind — ключ выбора на стартовой странице (/?as=…), None — вспомогательные
# спортсмены тренера, отдельно на стартовой странице их нет.

ATHLETE_SUB = "demo-athlete"
NEWBIE_SUB = "demo-newbie"
COACH_SUB = "demo-coach"

ACCOUNTS = [
    {"kind": "athlete", "sub": ATHLETE_SUB, "email": "anna.demo@example.com",
     "name": "Анна Демидова", "is_coach": False},
    {"kind": "newbie", "sub": NEWBIE_SUB, "email": "petr.demo@example.com",
     "name": "Пётр Новиков", "is_coach": False},
    {"kind": "coach", "sub": COACH_SUB, "email": "olga.demo@example.com",
     "name": "Ольга Тренерова", "is_coach": True},
    # Спортсмены тренера: у каждого своё состояние (спека: идёт по плану,
    # пропускает, без плана).
    {"kind": None, "sub": "demo-paused", "email": "mihail.demo@example.com",
     "name": "Михаил Северов", "is_coach": False},
    {"kind": None, "sub": "demo-noplan", "email": "irina.demo@example.com",
     "name": "Ирина Краевая", "is_coach": False},
]

# ── Арифметика плана ──────────────────────────────────────────────────────────

PLAN_WEEKS = 14               # план: 12 недель в прошлом, 13 — текущая, 14 — старт
GAP_WEEKS = {5, 6}            # недели без пробежек: перерыв 14 дней (R2)
MISSED_WEEK, MISSED_DAY = 12, "wed"    # недавний пропущенный день

DAY_OFFSET = {"mon": 0, "wed": 2, "fri": 4, "sun": 6}
# Неразбираемые дни плана (интервалы) не переводятся в километры — пробежка
# такого дня получает обычный объём дня, а не выдуманный разбор.
FALLBACK_KM = {"mon": 6.0, "wed": 9.0, "fri": 4.0, "sun": 18.0}
RUN_TYPES_BY_DAY = (("mon", "easy"), ("wed", "wed_quality"),
                    ("fri", "recovery"), ("sun", "long"))
PACE_BY_TYPE = {"easy": 340, "interval": 290, "tempo": 300, "long": 350,
                "recovery": 355}                                    # с/км
HR_BY_TYPE = {"easy": 138, "interval": 162, "tempo": 158, "long": 146,
              "recovery": 130}
FEEL_BY_TYPE = {"easy": "good", "interval": "hard", "tempo": "ok",
                "long": "great", "recovery": "ok"}

# Длительная по неделям: рост до пика на 8–9-й, снижение на подводке;
# недели 5–6 без пробежек всё равно (перерыв). Стартовая неделя — отдельные
# тексты.
LONG_KM = (16, 17, 18, 19, 20, 21, 22, 23, 23, 22, 20, 16, 12)

PHASES = (["dev"] * 8) + (["peak"] * 4) + ["taper", "race"]
PHASE_ACCENTS = {"dev": "Развитие", "peak": "Пик формы", "taper": "Тейпер",
                 "race": "Соревнование (подводка)"}


def week_texts(i):
    """Тексты дней недели i (0-based): лёгкий, работа на скорости, отдых,
    восстановительный, длительная."""
    n = i + 1
    wed = "Интервалы 6×800 м" if i % 2 == 0 else "Темповый 8 км в темпе 4:55"
    return {"mon": f"{5 + n % 3} км лёгкий", "tue": "отдых", "wed": wed,
            "thu": "отдых", "fri": f"{4 + n % 2} км восстановительный",
            "sat": "отдых", "sun": f"{LONG_KM[i]} км длительная"}


def race_week_texts(distance="Полумарафон 21,1 км"):
    """Стартовая неделя: подводка и сам старт в воскресенье."""
    return {"mon": "5 км лёгкий", "tue": "отдых", "wed": "3 км + 4×100 м ускорения",
            "thu": "отдых", "fri": "2 км лёгкий", "sat": "отдых",
            "sun": f"{distance} — старт"}


def plan_dates(today, weeks_back, total_weeks=PLAN_WEEKS):
    """(plan_start, race_date): понедельник недели 1 и воскресенье последней."""
    monday0 = today - timedelta(days=today.weekday())
    start = monday0 - timedelta(weeks=weeks_back)
    return start, start + timedelta(weeks=total_weeks - 1, days=6)


def athlete_plan(today, weeks_back=12):
    """План спортсмена: (карточка, недели, даты пробежек, race_date).

    Пробежки идут за 10 недель (1–4 и 7–12, без перерыва 5–6) по всем четырём
    тренировочным дням, кроме отдельных пропусков: среда недели 12 запланирована
    и пропущена; недели 13–14 — впереди, старт в будущем.
    """
    start, race_date = plan_dates(today, weeks_back)
    weeks, runs = [], []
    for i in range(PLAN_WEEKS):
        week_start = start + timedelta(weeks=i)
        texts = race_week_texts() if i == PLAN_WEEKS - 1 else week_texts(i)
        weeks.append({"w": i + 1, "start": week_start.isoformat(),
                      "type": PHASES[i], "accent": PHASE_ACCENTS[PHASES[i]], **texts})
        if i >= PLAN_WEEKS - 2 or (i + 1) in GAP_WEEKS:
            continue                     # будущее или перерыв: пробежек нет
        for field, run_type in RUN_TYPES_BY_DAY:
            if (i + 1, field) == (MISSED_WEEK, MISSED_DAY):
                continue                 # запланировано и пропущено
            km = compliance.parse_planned_day(texts[field])["km"] \
                or FALLBACK_KM[field]
            runs.append(_run(day=week_start + timedelta(days=DAY_OFFSET[field]),
                             km=km, run_type=_wed_type(i, run_type),
                             notes="Ахилл в порядке, темп держал легко"
                             if i == MISSED_WEEK - 1 and field == "sun" else ""))
    return {"race_name": "Демо-полумарафон", "race_date": race_date.isoformat(),
            "target_time": "1:45:00", "plan_start": start.isoformat()}, \
        weeks, runs, race_date


def paused_week_texts(i):
    """Дни недели плана на 10 км: объёмы меньше, чем у полумарафонца;
    неделя подводки легче предыдущей."""
    if i == PAUSED_WEEKS - 2:
        return {"mon": "4 км лёгкий", "tue": "отдых", "wed": "Интервалы 4×400 м",
                "thu": "отдых", "fri": "3 км восстановительный", "sat": "отдых",
                "sun": "10 км длительная"}
    n = i + 1
    wed = "Интервалы 6×400 м" if i % 2 == 0 else "Темповый 6 км в темпе 4:45"
    return {"mon": f"{4 + n % 2} км лёгкий", "tue": "отдых", "wed": wed,
            "thu": "отдых", "fri": f"{3 + n % 2} км восстановительный",
            "sat": "отдых", "sun": f"{8 + i} км длительная"}


PAUSED_WEEKS = 10            # план: 3 недели с пробежками, потом пропуск по сегодня


def paused_plan(today):
    """План спортсмена, который пропускает: пробежки кончились три недели
    назад, план продолжается, старт впереди.

    Текущая неделя входит в план: у недель 4–6 все дни пропущены в прошлом,
    дальше — дни, ещё не наступившие.
    """
    start, race_date = plan_dates(today, 6, PAUSED_WEEKS)
    weeks, runs = [], []
    for i in range(PAUSED_WEEKS):
        week_start = start + timedelta(weeks=i)
        texts = race_week_texts("Забег 10 км") if i == PAUSED_WEEKS - 1 \
            else paused_week_texts(i)
        phase = "taper" if i == PAUSED_WEEKS - 2 else \
            ("race" if i == PAUSED_WEEKS - 1 else "dev")
        weeks.append({"w": i + 1, "start": week_start.isoformat(),
                      "type": phase, "accent": PHASE_ACCENTS[phase], **texts})
        if i >= 3:
            continue                     # с 4-й недели пробежек нет
        for field, run_type in RUN_TYPES_BY_DAY:
            km = compliance.parse_planned_day(texts[field])["km"] \
                or FALLBACK_KM[field]
            runs.append(_run(day=week_start + timedelta(days=DAY_OFFSET[field]),
                             km=km, run_type=_wed_type(i, run_type)))
    return {"race_name": "Демо-десятикм", "race_date": race_date.isoformat(),
            "target_time": "48:00", "plan_start": start.isoformat()}, weeks, runs


def noplan_runs(today):
    """Пробежки без плана: их нет ни в одном плане (спека, runScope 'none')."""
    return [_run(day=today - timedelta(days=1), km=6.5, run_type="easy"),
            _run(day=today - timedelta(days=4), km=10.0, run_type="long"),
            _run(day=today - timedelta(days=9), km=5.0, run_type="easy")]


_run_ids = itertools.count(2_601_010_000_000)


def _run(day, km, run_type, notes=""):
    """Пробежка в формате POST /: id заведомо свой, чтобы два объекта не
    совпали по миллисекунде (id из _clean_entity_head)."""
    run_id = next(_run_ids)
    seconds = int(round(km * PACE_BY_TYPE[run_type]))
    return {"id": run_id, "date": day.isoformat(), "dist": round(km, 1),
            "type": run_type, "time": _fmt_time(seconds),
            "pace": _fmt_time(round(seconds / km)), "hr": HR_BY_TYPE[run_type],
            "feel": FEEL_BY_TYPE[run_type], "notes": notes}


def _wed_type(i, run_type):
    return ("interval" if i % 2 == 0 else "tempo") if run_type == "wed_quality" else run_type


def _fmt_time(seconds):
    minutes, sec = divmod(int(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02d}:{sec:02d}" if hours else f"{minutes}:{sec:02d}"


# ── Профиль спортсмена ───────────────────────────────────────────────────────

ATHLETE_PROFILE = {
    "sex": "f", "birth_date": "1988-04-12", "height_cm": 168, "weight_kg": 58.0,
    "hr_max": 190, "hr_threshold": 165, "hr_rest": 50, "years_running": 4,
    "weekly_km_typical": 40, "sessions_per_week": 4,
    "available_days": ["mon", "wed", "fri", "sun"], "long_run_day": "sun",
    "injuries": "", "notes": "Демо-профиль: данные вымышленные.",
    "threshold_pace_sec": 295, "location": {"name": "Демоград", "lat": 55.75,
                                            "lon": 37.62},
    "run_time": "07:30", "venues": ["treadmill"], "cold_sensitivity": "cold",
}

PAUSED_PROFILE = {**ATHLETE_PROFILE, "sex": "m", "birth_date": "1990-09-30",
                  "height_cm": 180, "weight_kg": 72.0, "hr_max": 195,
                  "hr_threshold": 170, "hr_rest": 52, "years_running": 2,
                  "weekly_km_typical": 30, "notes": ""}

# ── Сообщения тренера ────────────────────────────────────────────────────────
# Тексты не привязаны к дню запуска: у Михаила перерыв 22–28 дней — всегда
# «больше трёх недель»; Анин перерыв кончился давно, поэтому без отсылок к нему.

COACH_MESSAGES = {
    ATHLETE_SUB: "Анна, план на неделю ровный — отписывайтесь по самочувствию "
                 "после каждой тренировки.",
    "demo-paused": "Михаил, вижу перерыв больше трёх недель. Начните с трёх "
                   "лёгких выходов, план поправим после.",
}

AI_THREAD_TITLE = "Длительная после перерыва"
AI_QUESTION = "Как вернуть темповую работу после перерыва и не навредить ахиллу?"


# ── Разведение данных ────────────────────────────────────────────────────────

def seed(call, revision, today=None):
    """Все данные стенда через маршруты API. call(method, path, token, body).

    У всех учёток принято соглашение; у новичка — ничего, кроме этого
    (спека: пустые экраны, а не ошибки).
    """
    today = today or date.today()
    for acc in ACCOUNTS:
        _expect(call("POST", "/terms/accept", acc["sub"], {"revision": revision}))

    # Спортсмен: план, журнал, профиль (разбор ИИ и тренер — после связи).
    meta, weeks, runs, race_date = athlete_plan(today)
    plan_id = _expect(call("POST", "/plans", ATHLETE_SUB, meta))["id"]
    _expect(call("POST", f"/plans/{plan_id}/weeks", ATHLETE_SUB,
                 {"weeks": weeks, "change_reason": "исходная версия демо-плана"}))
    for run in runs:
        _expect(call("POST", "/", ATHLETE_SUB, {**run, "plan_id": plan_id}))
    _expect(call("POST", "/profile", ATHLETE_SUB, {"profile": ATHLETE_PROFILE}))
    paused_meta, paused_weeks, paused_runs = paused_plan(today)
    paused_id = _expect(call("POST", "/plans", "demo-paused", paused_meta))["id"]
    _expect(call("POST", f"/plans/{paused_id}/weeks", "demo-paused",
                 {"weeks": paused_weeks,
                  "change_reason": "исходная версия демо-плана"}))
    for run in paused_runs:
        _expect(call("POST", "/", "demo-paused", run))
    _expect(call("POST", "/profile", "demo-paused", {"profile": PAUSED_PROFILE}))
    for run in noplan_runs(today):
        _expect(call("POST", "/", "demo-noplan", run))

    # Тренер: все четверо выбирают его; он пишет каждому непрочитанное.
    for sub in (ATHLETE_SUB, "demo-paused", "demo-noplan"):
        _expect(call("POST", "/my/coach", sub, {"coach_sub": COACH_SUB}))
    for sub, text in COACH_MESSAGES.items():
        _expect(call("POST", f"/coach/athletes/{sub}/chat", COACH_SUB, {"text": text}))

    # Разбор с ИИ-тренером у спортсмена: вопрос по последней длительной,
    # ответ — заготовленный (api._ask_llm подменён в сервере).
    last_long = max(runs, key=lambda r: r["date"])
    thread = _expect(call("POST", "/ai-coach/threads", ATHLETE_SUB,
                          {"run_id": last_long["id"], "title": AI_THREAD_TITLE}))
    _expect(call("POST", f"/ai-coach/threads/{thread['thread']['id']}/messages",
                 ATHLETE_SUB, {"text": AI_QUESTION}))
    return {"plan_id": plan_id, "race_date": race_date.isoformat()}


def _expect(result):
    """Ответ маршрута (code, data); код не 2xx — падаем с понятным сообщением."""
    code, body = result
    if code >= 300:
        raise RuntimeError(f"демо-стенд: данные не завелись: {code}: {body}")
    return body if isinstance(body, dict) else {}
