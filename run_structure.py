"""Структура тренировки по разметке часов и цель из ячейки плана."""
import re
from datetime import date as Date, timedelta
from itertools import groupby

from compliance import DAY_FIELDS


def segments(details):
    laps = details.get("laps") or []
    if not any(lap.get("role") for lap in laps):
        return []
    result = []
    for (role, step), group in groupby(laps, lambda l: (l.get("role"), l.get("step"))):
        part = list(group)
        km = sum(l.get("dist_km") or 0 for l in part)
        sec = sum(l.get("duration_sec") or 0 for l in part)
        measured = [l for l in part if l.get("avg_hr") and l.get("duration_sec")]
        weight = sum(l["duration_sec"] for l in measured)
        result.append(dict(
            role=role, step=step, dist_km=km, duration_sec=sec,
            pace=round(sec / km) if km and sec else None,
            avg_hr=round(sum(l["avg_hr"] * l["duration_sec"] for l in measured) / weight)
            if weight else None,
            max_hr=max((l["max_hr"] for l in part if l.get("max_hr")), default=None),
            laps=part))
    return result


def _training_steps(parts):
    """Хвост без шага отделим только у часов, записавших номера шагов."""
    for i in range(len(parts) - 1, -1, -1):
        if parts[i]["step"] is not None:
            return parts[:i + 1]
    return parts


def repeats(parts):
    parts = _training_steps(parts)
    work = [s for i, s in enumerate(parts) if s["role"] == "work"
            and any(parts[j]["role"] in ("rest", "recovery")
                    for j in (i-1, i+1) if 0 <= j < len(parts))]
    # Одиночная длинная часть перед ускорениями — обычная работа.
    if sum(s["duration_sec"] >= 30 for s in work) < 2:
        work = [s for s in work if s["duration_sec"] < 30]
    return work if len(work) >= 2 else []


def steady(details):
    return len(_training_steps(segments(details))) <= 1


_SERIES = re.compile(r"\b(\d+)\s*[×хx*]\s*\d+(?:[.,]\d+)?", re.I)
_TIME = r"(\d{1,2}:[0-5]\d)"
_DASH = r"\s*[-–—]\s*"


def planned_reps(text):
    text = (text or "").lower()
    # Сохраняем позиции: цель по пульсу читается из исходных скобок.
    plain = re.sub(r"\([^()]*\)", lambda m: " " * len(m[0]), text)
    series = list(_SERIES.finditer(plain))
    if len(series) != 1:
        return None
    match = series[0]
    target = re.split(r"\+|\s+/\s+|пауза|отдых|трусц|через", text[match.end():], 1)[0]
    pace = hr = None
    times = re.search(r"(?<![\d:])" + _TIME + _DASH + _TIME + r"|\bпо\s+" + _TIME
                      + r"(?!\s*[-–—]\s*\d)", target)
    if times:
        values = [int(t.split(":")[0])*60 + int(t[-2:]) for t in times.groups() if t]
        if all(150 <= v <= 540 for v in values):
            pace = min(values), max(values)
    pulse = re.search(r"(?:пульс|чсс)\s*:?\s*(\d{3})" + _DASH + r"(\d{3})\b"
                      r"|\(\s*(\d{3})" + _DASH + r"(\d{3})\s*\)", target)
    if pulse:
        hr = tuple(sorted(int(v) for v in pulse.groups() if v))
    return dict(count=int(match[1]), pace=pace, hr=hr)


PACE_TOLERANCE_SEC = 5
HR_TOLERANCE_BPM = 3


def deviation(value, goal, metric):
    if not goal or value is None:
        return ""
    low, high = goal
    if low <= value <= high:
        return "в цели"
    if metric == "pace":
        direction, unit = ("быстрее" if value < low else "медленнее"), "с/км"
        tolerance = PACE_TOLERANCE_SEC
    else:
        direction, unit = ("ниже" if value < low else "выше"), "уд/мин"
        tolerance = HR_TOLERANCE_BPM
    delta = max(low - value, value - high)
    prefix = "в допуске: " if delta <= tolerance else ""
    return f"{prefix}{direction} цели на {delta} {unit}"


def guess_type(details, date, dist, long_run_day, recent_runs):
    if sum(s["duration_sec"] >= 30 for s in repeats(segments(details))) >= 2:
        return "interval"
    if dist >= 16:
        return "long"
    if date and long_run_day:
        day = Date.fromisoformat(date)
        start = (day - timedelta(days=6)).isoformat()
        if DAY_FIELDS[day.weekday()] == long_run_day and all(
                dist > (r.get("dist") or 0) for r in recent_runs
                if not r.get("deleted") and start <= (r.get("date") or "") < date):
            return "long"
    return "easy"
