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


_SERIES = re.compile(r"\b(\d+)\s*[×хx*]\s*(\d+(?:[.,]\d+)?)\s*(км|km|м\b)?", re.I)
_TIME = r"(\d{1,2}:[0-5]\d)"
_DASH = r"\s*[-–—]\s*"
_GOAL_TIME = re.compile(r"(?<![а-я\d:])(?:(по|в темпе|за|@)\s*)?" + _TIME
                        + "(?:" + _DASH + _TIME + r")?(?:\s*((?:мин)?/км))?(?![\d:])")
_REST = re.compile(r"\s+/(?!км)\s*|\b(?:через|пауза|отдых|отд)\b|\bтрусц")
_EXTRA = (r"(?:сила|силовая|офп|сфп|растяжка|йога|мобильность)"
          r"(?:\s+\d+(?:[.,]\d+)?\s*(?:мин|минут[ыа]?|ч|час|часа|часов|с|сек)\.?)?")
_WRAPPED_VOLUME = re.compile(
    rf"(?:{_EXTRA}\s*[,;+]\s*)*"
    r"\d+(?:[.,]\d+)?(?:" + _DASH + r"\d+(?:[.,]\d+)?)?\s*(?:км|km)\s*\((.*)\)"
    rf"(?:\s*[,;+]\s*{_EXTRA})*")
_PULSE = re.compile(r"\b(?:пульс|чсс)\s*:?\s*(до\s+)?(\d{2,3})(?:" + _DASH + r"(\d{2,3}))?\b"
                    r"|\(\s*(до\s+)?(\d{2,3})" + _DASH + r"(\d{2,3})\s*\)")


def _goal_hr(text):
    match = _PULSE.search(text)
    if not match:
        return None
    up, first, last = match.groups()[:3] if match[2] else match.groups()[3:]
    a, b = int(first), int(last or first)
    if 60 <= min(a, b) <= max(a, b) <= 220:
        return (None, b) if up else (min(a, b), max(a, b))
    return None


def _goal_pace(series, times, has_rest):
    """#143: те же границы до округления, что у workoutReadings в браузере."""
    prefix, first, last, per_km = times.groups()
    if not (prefix or last or per_km or has_rest):
        return None, None
    values = tuple(sorted(int(t[:-3]) * 60 + int(t[-2:]) for t in (first, last or first)))
    pace = values if prefix != "за" and 150 <= values[0] <= values[1] <= 540 else None
    if not series[3] or per_km or prefix == "в темпе":
        return pace, None
    meters = int(float(series[2].replace(",", ".")) * (1 if series[3] == "м" else 1000) + 0.5)
    if not meters or not values[0]:
        return pace, None
    if prefix != "за" and (meters == 1000 or not 180 * meters < values[0] * 1000
                           or values[1] * 1000 > 420 * meters):
        return pace, None
    # Половина секунды вверх, в том числе 2:34 на 800 м → 3:13/км.
    converted = tuple((t * 1000 + meters // 2) // meters for t in values)
    if pace:
        return None, dict(pace=pace, meters=meters, seg_sec=values, converted=converted)
    return converted, None


def _has_repeat_rest(tail):
    """Отдых с маркером или короткая пауза сразу после серии, как в карточке."""
    for i, part in enumerate(re.split(r"[,;+]\s*", tail)):
        part = part.strip(" ()")
        if _REST.match(part) or part.startswith("/"):
            return True
        if i > 1:
            continue
        length = re.fullmatch(r"(?:стоя\s+)?(\d+(?:\.\d+)?)\s*(мин|min|с|сек|sec|м|км|km)"
                              r"(?:\s+(?:стоя|трусц[а-я]*))?", part)
        if length:
            value, unit = float(length[1]), length[2]
            if unit in ("км", "km", "м"):
                return value < (1000 if unit == "м" else 1)
            return value <= (5 if unit in ("мин", "min") else 300)
    return False


def _goal_after_separator(piece):
    """#143: после запятой допустимы темп и пульс серии до начала отдыха."""
    parts = _REST.split(piece, 1)
    target = re.sub(r"^темп\s+", "в темпе ", parts[0].strip())
    times = _GOAL_TIME.match(target)
    if not times or times[1] == "за":
        return None, None, False
    # Длина или название другого этапа не должны превратить его темп в цель серии.
    pulse = target[times.end():].strip()
    if pulse.startswith("(") and pulse.endswith(")") and not _PULSE.fullmatch(pulse):
        pulse = pulse[1:-1].strip()
    if pulse and not _PULSE.fullmatch(pulse):
        return None, None, False
    return times, _goal_hr(pulse), len(parts) > 1


def planned_reps(text):
    text = " ".join((text or "").lower().split())
    # Общий объём перед скобками — не этап. Вариант «Б» не выбран.
    text = re.split(r"[(,;+]\s*б\s*:", text, 1)[0]
    wrapped = _WRAPPED_VOLUME.fullmatch(text)
    if wrapped:
        text = wrapped[1]
    plain = re.sub(r"\([^()]*\)", lambda m: " " * len(m[0]), text)
    series = list(_SERIES.finditer(plain))
    if len(series) != 1:
        return None
    match = series[0]
    tail = text[match.end():]
    # Цель отдельного отрезка, заминки или отдыха к повторам не относится.
    pieces = re.split(r"[,;+]\s*", tail)
    target = _REST.split(pieces[0], 1)
    hr = _goal_hr(target[0])
    times = _GOAL_TIME.search(target[0])
    has_rest = len(target) > 1
    if times and not has_rest:
        has_rest = _has_repeat_rest(tail[times.end():])
    elif not times and not has_rest and len(pieces) > 1:
        times, pulse, has_rest = _goal_after_separator(pieces[1])
        hr = pulse or hr
    for piece in pieces[1:]:
        if re.match(r"\(?\s*(?:пульс|чсс)\b|\(\s*(?:до\s+)?\d", piece):
            hr = _goal_hr(piece) or hr
    result = dict(count=int(match[1]), pace=None, hr=hr)
    if times:
        result["pace"], choice = _goal_pace(match, times, has_rest)
        if choice:
            result["choice"] = choice
    return result


PACE_TOLERANCE_SEC = 5
HR_TOLERANCE_BPM = 3


def deviation(value, goal, metric):
    if not goal or value is None:
        return ""
    low, high = goal
    if (low is None or low <= value) and value <= high:
        return "в цели"
    if metric == "pace":
        direction, unit = ("быстрее" if value < low else "медленнее"), "с/км"
        tolerance = PACE_TOLERANCE_SEC
    else:
        direction, unit = ("ниже" if low is not None and value < low else "выше"), "уд/мин"
        tolerance = HR_TOLERANCE_BPM
    delta = value - high if value > high else low - value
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
