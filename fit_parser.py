"""Разбор FIT: сводка, круги и сэмплы пробежки из байтов файла с часов.

Чистые функции без GCS и HTTP: на вход — байты FIT, на выход — словарь.
Хранение разобранного (tmp/, details.json) остаётся в storage.py.
"""
import io
from datetime import datetime, timedelta

from fitparse import FitFile
from fitparse.records import BASE_TYPES as FIT_BASE_TYPES

FIT_BASE_TYPE_NUM_MASK = 0x1F


def register_fit_base_type_aliases():
    """Типы полей FIT без признака порядка байт (#101).

    Номер типа в стандарте FIT — младшие пять бит, старший бит лишь сообщает,
    что у типа есть порядок байт. Garmin пишет uint16 как 0x84, часть других
    часов — как 0x04. fitparse 1.2 знает только первый вариант и читает такое
    поле как сырые байты, на них разбор падает. Порядок байт fitparse берёт из
    описания записи, поэтому псевдоним 0x04 → тип 0x84 читает значения верно.
    Новые ключи с имеющимися не пересекаются; повторный вызов ничего не меняет.
    """
    for code, base_type in list(FIT_BASE_TYPES.items()):
        FIT_BASE_TYPES.setdefault(code & FIT_BASE_TYPE_NUM_MASK, base_type)


register_fit_base_type_aliases()


def _spm(rec):
    """FIT хранит каденс как cycles/min (одна нога). Возвращаем шаги/мин.
    Каденс 0 — часы его не записали (#101): None."""
    base = rec.get("avg_running_cadence") or rec.get("avg_cadence")
    if not base:
        return None
    frac = rec.get("avg_fractional_cadence") or 0
    return int(round((base + frac) * 2))


def _fit_pulse(value):
    """Пульс из FIT; 0 — часы его не записали (#101): None."""
    return value if isinstance(value, (int, float)) and value > 0 else None


def _record_speed(rec):
    return rec.get("enhanced_speed") or rec.get("speed")  # м/с


# Темп по дистанции, если часы не пишут скорость (#101).
FIT_PACE_WINDOW_SEC = 30      # прирост дистанции за последние 30 с
FIT_PACE_MIN_SPAN_SEC = 10    # короче — темп не считаем
FIT_RECORD_GAP_SEC = 10       # разрыв записи длиннее — пауза, окно через неё не идёт
FIT_MIN_SPEED_MPS = 0.1       # медленнее — стоим, темп пустой


def _speeds_from_distance(points):
    """Скорость, м/с, в каждой точке [(секунда записи, дистанция м | None)].

    Прирост дистанции за последние FIT_PACE_WINDOW_SEC секунд. Окно не
    начинается раньше первой точки после паузы записи и требует хотя бы
    FIT_PACE_MIN_SPAN_SEC секунд; иначе и у точек без дистанции — None.
    """
    speeds = [None] * len(points)
    with_dist = [(i, t, d) for i, (t, d) in enumerate(points) if d is not None]
    segment_start = 0          # индекс в with_dist: первая точка после паузы
    left = 0                   # начало окна
    for k, (i, t, dist) in enumerate(with_dist):
        if k and t - with_dist[k - 1][1] > FIT_RECORD_GAP_SEC:
            segment_start = k
        left = max(left, segment_start)
        while with_dist[left][1] < t - FIT_PACE_WINDOW_SEC:
            left += 1
        span = t - with_dist[left][1]
        if span >= FIT_PACE_MIN_SPAN_SEC:
            speeds[i] = (dist - with_dist[left][2]) / span
    return speeds


def _fmt_pace(sec_per_km):
    if not sec_per_km or sec_per_km <= 0:
        return None
    return f"{int(sec_per_km) // 60}:{int(sec_per_km) % 60:02d}"


FIT_MAX_LOCAL_OFFSET = timedelta(hours=14)   # самые далёкие часовые пояса
FIT_EPOCH = datetime(1989, 12, 31)            # отсчёт времени FIT (UTC)


def _local_offset(activity):
    """local_timestamp − timestamp сообщения activity → timedelta или None.

    fitparse отдаёт local_timestamp датой (секунды как будто UTC) или числом
    секунд от эпохи FIT — на разных версиях по-разному; оба вида понятны.
    Смещение округляется до 15 минут (часы пишут метки с расхождением в
    секунды); вне ±14 ч — сбой часов, не часовой пояс."""
    if not activity:
        return None
    utc, local = activity.get("timestamp"), activity.get("local_timestamp")
    if not isinstance(utc, datetime) or local is None:
        return None
    if isinstance(local, datetime):
        offset = local - utc
    elif isinstance(local, (int, float)) and not isinstance(local, bool):
        offset = FIT_EPOCH + timedelta(seconds=local) - utc
    else:
        return None
    offset = timedelta(seconds=round(offset.total_seconds() / 900) * 900)
    if abs(offset) > FIT_MAX_LOCAL_OFFSET:
        return None
    return offset


_ROLES = {0: "work", 1: "rest", 2: "warmup", 3: "cooldown", 4: "recovery", 5: "work",
          "active": "work", "interval": "work", "rest": "rest", "warmup": "warmup",
          "cooldown": "cooldown", "recovery": "recovery"}
_INDOOR = {1: "treadmill", "treadmill": "treadmill", 45: "other", "indoor_running": "other"}


def parse_fit_file(fit_bytes):
    """Парсит FIT и возвращает {date, summary, laps, samples}."""
    fit = FitFile(io.BytesIO(fit_bytes))
    session = None
    activity = None
    laps = []
    records = []
    for msg in fit.get_messages():
        name = msg.name
        if name == "session" and session is None:
            session = {f.name: f.value for f in msg}
        elif name == "activity" and activity is None:
            activity = {f.name: f.value for f in msg}
        elif name == "lap":
            laps.append({f.name: f.value for f in msg})
        elif name == "record":
            records.append({f.name: f.value for f in msg})

    summary = {}
    if session:
        dist_m = session.get("total_distance") or 0
        dur_sec = session.get("total_elapsed_time") or 0
        summary = {
            "dist_km": round(dist_m / 1000, 2) if dist_m else 0,
            "duration_sec": int(dur_sec) if dur_sec else 0,
            "avg_hr": _fit_pulse(session.get("avg_heart_rate")),
            "max_hr": _fit_pulse(session.get("max_heart_rate")),
            "avg_cadence": _spm(session),
            "total_ascent_m": session.get("total_ascent"),
            "total_descent_m": session.get("total_descent"),
            "calories": session.get("total_calories"),
            "avg_power_w": session.get("avg_power"),
            "max_power_w": session.get("max_power"),
            "indoor": _INDOOR.get(session.get("sub_sport")),
        }
        if summary["duration_sec"] and summary["dist_km"]:
            summary["avg_pace_sec_per_km"] = int(summary["duration_sec"] / summary["dist_km"])

    lap_list = []
    for i, lap in enumerate(laps, 1):
        dist_m = lap.get("total_distance") or 0
        dur_sec = lap.get("total_elapsed_time") or 0
        dist_km = round(dist_m / 1000, 3) if dist_m else 0
        pace_sec = int(dur_sec / dist_km) if (dist_km and dur_sec) else None
        role = _ROLES.get(lap.get("intensity"))
        lap_list.append({
            "role": role,
            "step": lap.get("wkt_step_index") if role else None,
            "lap": i,
            "dist_km": dist_km,
            "duration_sec": round(dur_sec, 1) if dur_sec else 0,
            "pace": _fmt_pace(pace_sec),
            "avg_hr": _fit_pulse(lap.get("avg_heart_rate")),
            "max_hr": _fit_pulse(lap.get("max_heart_rate")),
            "cadence": _spm(lap),
            "ascent_m": lap.get("total_ascent"),
        })

    samples = {"t_offset_sec": [], "hr": [], "pace_sec_per_km": [], "altitude_m": []}
    if records:
        first_ts = next((r.get("timestamp") for r in records if r.get("timestamp")), None)
        if first_ts:
            timed = [(r, (r["timestamp"] - first_ts).total_seconds())
                     for r in records if r.get("timestamp") is not None]
            # Скорость есть хоть в одной точке — темп по ней, как всегда. Нет
            # во всём файле (часы её не пишут, #101) — по приросту дистанции.
            has_speed = any(r.get("enhanced_speed") is not None or r.get("speed") is not None
                            for r, _ in timed)
            derived = None if has_speed else _speeds_from_distance(
                [(t, r.get("distance")) for r, t in timed])
            last_kept = -5.0
            for idx, (r, t_offset) in enumerate(timed):
                if t_offset < last_kept + 5:
                    continue
                last_kept = t_offset
                samples["t_offset_sec"].append(int(t_offset))
                samples["hr"].append(_fit_pulse(r.get("heart_rate")))
                speed = _record_speed(r) if derived is None else derived[idx]
                if speed and speed > FIT_MIN_SPEED_MPS:
                    samples["pace_sec_per_km"].append(int(1000 / speed))
                else:
                    samples["pace_sec_per_km"].append(None)
                alt = r.get("enhanced_altitude") or r.get("altitude")
                samples["altitude_m"].append(round(alt, 1) if alt is not None else None)

    # Дата активности
    start = None
    if session and session.get("start_time"):
        start = session["start_time"]
    elif records:
        start = next((r.get("timestamp") for r in records if r.get("timestamp")), None)
    # Дата — по местному времени старта (#107, решение 13.10): смещение берётся
    # из сообщения activity; нет его — по UTC, как раньше.
    offset = _local_offset(activity)
    local = start + offset if start and hasattr(start, "date") and offset else start
    date_str = local.date().isoformat() if local and hasattr(local, "date") else None
    # Время старта (UTC, как пишут часы) — по нему пробежка из Garmin узнаёт
    # дубль загруженного вручную FIT (#107).
    if summary and start and hasattr(start, "strftime"):
        summary["start_time"] = start.strftime("%Y-%m-%dT%H:%M:%SZ")

    return {
        "date": date_str,
        "summary": summary,
        "laps": lap_list,
        "samples": samples,
    }
