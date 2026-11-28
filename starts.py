"""Старты спортсмена из его планов и лента новостей (#30).

Слой домена, как compliance: только чистые вычисления — в GCS модуль не
ходит и о storage не знает. Старты не хранятся: список собирается из
планов при каждом чтении, поэтому его нечего синхронизировать с правками
плана. Хранятся только подтверждения сайта старта (storage).
"""
import hashlib
import re
from datetime import timedelta

from compliance import (DEFAULT as UNDATED, anchor_source, dating_start,
                        to_date, week_days, week_windows)

# Старты, прошедшие не раньше стольких дней назад, ещё в списке: к ним
# предлагается «Внести результат».
PAST_DAYS = 30

# ── День старта ──────────────────────────────────────────────────────────────
#
# Правило гонки из workoutKind во фронтенде (#94): отдельное слово «старт»,
# «забег», «соревнование», «гонка», «полумарафон», «марафон». «В темпе
# гонки» — темп, а не старт; «перед стартом» — не слово «старт». Серверный
# compliance.workout_kind для погоды ловит «старт» и внутри слова — для
# списка стартов это слишком широко. Сверку с фронтендом держит тест.

_PACE_OF_RACE_RE = re.compile(r"темп[а-я]*\s+(гонки|старта|забега|соревновани[йя])")
_RACE_WORD_RE = re.compile(r"(?<![а-я])(старт|забег|соревнование|гонка|полумарафон|марафон)(?![а-я])")


def _norm_text(text):
    return str(text or "").lower().replace("ё", "е")


def is_start_day(text):
    """Стоит ли в дне плана старт: «СТАРТ 10 км», «Забег 5 км», «Полумарафон»."""
    s = _norm_text(text)
    if not s.strip():
        return False
    s = _PACE_OF_RACE_RE.sub("темп", s)
    return bool(_RACE_WORD_RE.search(s))


# ── Дистанция и название ─────────────────────────────────────────────────────

_KM_RE = re.compile(r"(?<![\d,.])(\d+(?:[.,]\d+)?)\s*(км|km|к|k)(?![а-яa-z])")
_HALF_RE = re.compile(r"(?<![а-я])полумарафон")
_FULL_RE = re.compile(r"(?<![а-я])марафон")


def distance_from_text(text):
    """Километры из текста: «21,1 км», «10 КМ», «10К». Несколько чисел —
    наибольшее (разминка короче старта). Нет — None."""
    found = [float(m.group(1).replace(",", ".")) for m in _KM_RE.finditer(_norm_text(text))]
    return max(found) if found else None


def distance_from_name(name):
    """Из названия: число с «км/К», иначе «полумарафон» — 21,1, «марафон» —
    42,2. Ничего — None: дистанция не угадывается."""
    km = distance_from_text(name)
    if km:
        return km
    s = _norm_text(name)
    if _HALF_RE.search(s):
        return 21.1
    if _FULL_RE.search(s):
        return 42.2
    return None


_NAME_NOISE_RE = re.compile(
    r"(?<![а-яё])старт(?![а-яё])[:\s]*|(?<![\d,.])\d+(?:[.,]\d+)?\s*(км|km|к|k)(?![а-яёa-z])"
    r"|(?<![а-яё])цель(?![а-яё]).*$|[·•|]+", re.IGNORECASE)


def start_name_from_day(text, km=None):
    """Название промежуточного старта из текста дня: «СТАРТ Зелёный марафон
    10 км» → «Зелёный марафон». Без названия — «Старт 10 км»."""
    rest = " ".join(_NAME_NOISE_RE.sub(" ", " ".join(str(text or "").split())).split())
    rest = rest.strip(" ,.:;-–—+")
    if rest:
        return rest[:1].upper() + rest[1:]
    return f"Старт {km:g} км" if km else "Старт"


_NORM_STRIP_RE = re.compile(r"[^а-яa-z ]+")


def norm_name(name):
    """Название для склейки и ключа: без «старт», чисел, знаков, регистра."""
    s = _NAME_NOISE_RE.sub(" ", _norm_text(name))
    s = _NORM_STRIP_RE.sub(" ", s)
    return " ".join(w for w in s.split() if w not in ("старт",))


def start_key(day, name, catalog_id=None):
    """Ключ старта: дата и каталожный id или хэш нормализованного названия.
    По ключу хранятся подтверждения сайта; символы — только [0-9a-z-]."""
    tail = catalog_id or hashlib.sha1(norm_name(name).encode("utf-8")).hexdigest()[:12]
    return f"{day.isoformat()}-{tail}"


# ── Сбор стартов ─────────────────────────────────────────────────────────────

def _plan_starts(card, weeks, today):
    """Старты одного неархивного плана: главный из карточки и промежуточные
    из дней «Старт» датированных недель. [{kind, name, date, distance_km}]."""
    oldest = today - timedelta(days=PAST_DAYS)
    weeks = weeks or []
    start = dating_start(card.get("plan_start"), weeks, card.get("race_date"), card.get("created_at"))
    dated = bool(weeks) and anchor_source(start, weeks) != UNDATED
    days = []                                  # [(дата, текст)] дней старта
    if dated:
        for row, (first, last) in zip(weeks, week_windows(weeks, start)):
            for day, field in week_days(first, last):
                text = (row or {}).get(field) or ""
                if is_start_day(text):
                    days.append((day, text))

    out = []
    race = to_date(card.get("race_date"))
    if race and race >= oldest:
        # День гонки в неделях — источник дистанции (так подписывают и планы от ИИ)
        on_race = [t for d, t in days if abs((d - race).days) <= 1]
        km = next((k for k in map(distance_from_text, on_race) if k), None)
        name = (card.get("race_name") or "").strip() or "Старт"
        out.append({"kind": "main", "name": name, "date": race,
                    "distance_km": km or distance_from_name(name)})
    for day, text in days:
        if day < oldest or (race and abs((day - race).days) <= 1):
            continue                           # день главного старта не дублирует его
        km = distance_from_text(text)
        out.append({"kind": "intermediate", "name": start_name_from_day(text, km),
                    "date": day, "distance_km": km})
    return out


def _same_start(a, b):
    if abs((a["date"] - b["date"]).days) > 1:
        return False
    na, nb = norm_name(a["name"]), norm_name(b["name"])
    # Пустое название («СТАРТ 10 км») — тот же старт, что и в эту дату у другого плана
    return not na or not nb or na in nb or nb in na


def collect_starts(plans, today, catalog=None):
    """Старты из планов: plans — [(карточка, недели)]. Архивные планы не дают
    стартов. Одинаковые старты разных планов склеиваются. По дате. Старт из
    каталога несёт его запись и каталожный ключ: переименование гонки в
    карточке ключ не меняет."""
    merged = []
    for card, weeks in plans:
        if card.get("archived"):
            continue
        for item in _plan_starts(card, weeks, today):
            ref = {"id": card.get("id"), "name": card.get("race_name") or "", "kind": item["kind"]}
            twin = next((m for m in merged if _same_start(m, item)), None)
            if twin is None:
                merged.append({**item, "plans": [ref]})
                continue
            twin["plans"].append(ref)
            if item["kind"] == "main" and twin["kind"] != "main":
                twin.update(kind="main", name=item["name"], date=item["date"])
            elif len(norm_name(item["name"])) > len(norm_name(twin["name"])) and twin["kind"] != "main":
                twin["name"] = item["name"]
            twin["distance_km"] = twin["distance_km"] or item["distance_km"]
    for s in merged:
        entry = match_catalog(s["name"], s["date"], catalog)
        s["catalog"] = entry
        s["key"] = start_key(s["date"], s["name"], entry and entry["id"])
        s["days_left"] = (s["date"] - today).days
    return sorted(merged, key=lambda s: (s["date"], s["kind"] != "main"))


# ── Каталог стартов ──────────────────────────────────────────────────────────
#
# race_catalog.json в репозитории: известные старты с официальным сайтом,
# проверенным при добавлении. Совпадение — вариант названия целиком внутри
# названия старта и месяц даты из обычных месяцев старта: «Полумарафон в
# Москве-реке» не «Московский полумарафон», а осенний старт с тем же
# названием — уже другой.

def load_catalog(path):
    """Каталог из файла: [{id, names, city, lat, lon, months, site, checked}]."""
    import json
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def match_catalog(name, day, catalog):
    """Запись каталога для старта или None."""
    hay = f" {norm_name(name)} "
    for entry in catalog or []:
        if day.month not in entry.get("months", []):
            continue
        if any(f" {norm_name(v)} " in hay for v in entry.get("names", []) if norm_name(v)):
            return entry
    return None


# ── Лента новостей ───────────────────────────────────────────────────────────
#
# Новости собираются при чтении из стартов, планов, результатов и прогноза.
# Внешних текстов здесь нет: только собственные данные приложения, прогноз
# Open-Meteo и заранее проверенная подборка (seasonal_facts.json).

COUNTDOWN_MARKS = (60, 30, 14, 7, 3, 1, 0)
CHECKLIST_DAYS = 7


def _plural_days(n):
    n = abs(n)
    if n % 10 == 1 and n % 100 != 11:
        return f"{n} день"
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return f"{n} дня"
    return f"{n} дней"


def _start_ref(start):
    return {"start_key": start["key"], "start_name": start["name"], "start_date": start["date"]}


def countdown_item(start, today):
    """«До старта N дней» — с текущим числом дней; дата новости — день
    последней наступившей отметки (по ней новость поднимается в ленте)."""
    left = start["days_left"]
    if left < 0 or left > COUNTDOWN_MARKS[0]:
        return None
    mark = min(m for m in COUNTDOWN_MARKS if m >= left)
    title = "Сегодня старт" if left == 0 else f"До старта {_plural_days(left)}"
    return {"id": f"countdown-{start['key']}-{mark}", "kind": "countdown", "title": title,
            "text": start["name"], "date": (today - timedelta(days=mark - left)).isoformat(),
            **_start_ref(start)}


def taper_item(start, today, planned_km=None, complete=True):
    """Неделя подводки к главному старту началась."""
    km = f" · {'не меньше ' if not complete else ''}{planned_km:g} км по плану" if planned_km else ""
    return {"id": f"taper-{start['key']}", "kind": "taper",
            "title": f"Началась подводка к старту «{start['name']}»",
            "text": f"Объём ниже обычного — свежесть к старту{km}.", "date": today.isoformat(),
            **_start_ref(start)}


def forecast_item(start, today, weather_public, wear=None, city=None):
    """Прогноз на утро старта: погода и что надеть."""
    at = weather_public.get("at_run") or {}
    where = f" · {city}" if city else ""
    return {"id": f"forecast-{start['key']}-{today.isoformat()}", "kind": "forecast",
            "title": f"Прогноз на старт «{start['name']}»{where}",
            "text": weather_public.get("summary") or "", "date": today.isoformat(),
            "weather": weather_public, "clothing": wear or {},
            "source": {"name": "Open-Meteo.com", "url": "https://open-meteo.com/"},
            "feels": at.get("feels"), **_start_ref(start)}


def checklist_item(start, today, checklist):
    """Чек-лист недели старта — общие советы из подборки, не данные организатора."""
    left = start["days_left"]
    if not checklist or left < 0 or left > CHECKLIST_DAYS:
        return None
    return {"id": f"checklist-{start['key']}", "kind": "checklist", "title": "Неделя старта: чек-лист",
            "text": start["name"], "items": list(checklist),
            "date": (start_date_of(start) - timedelta(days=CHECKLIST_DAYS)).isoformat(),
            **_start_ref(start)}


def start_date_of(start):
    return to_date(start["date"])


def result_item(start, today):
    """Старт прошёл, результата нет — предложить внести его."""
    if start["days_left"] >= 0 or start.get("has_result"):
        return None
    return {"id": f"result-{start['key']}", "kind": "result",
            "title": f"Внесите результат: «{start['name']}»",
            "text": "Время забега попадёт в личные рекорды и в оценку порогового темпа.",
            "date": start["date"], **_start_ref(start)}


# ── Сезонные факты ───────────────────────────────────────────────────────────

FACT_CONDITIONS = ("frost", "heat", "ice", "wind", "dark")
FACTS_MAX = 2
FACT_TEXT_MAX = 400


def weather_conditions(today, wx=None):
    """Условия для фактов: из прогноза на сегодня (мороз ощущается ниже −5°,
    жара выше +25°, скользко, ветер) и короткий световой день — ноябрь–январь."""
    out = set()
    if today.month in (11, 12, 1):
        out.add("dark")
    if wx:
        public = wx.get("public") or {}
        if wx.get("feels") is not None and wx["feels"] < -5:
            out.add("frost")
        if (public.get("t_max") or wx.get("t") or 0) > 25:
            out.add("heat")
        flags = set(wx.get("flags") or [])
        if "slippery" in flags:
            out.add("ice")
        if "wind" in flags:
            out.add("wind")
    return out


def pick_facts(facts, today, conditions, salt=""):
    """До FACTS_MAX фактов месяца: сначала подходящие по условию, затем без
    условия. Факт с условием, которого сегодня нет, не берётся. Порядок —
    хэш даты, соли (пользователя) и id: в течение дня набор не меняется."""
    def order(f):
        return hashlib.sha1(f"{today.isoformat()}|{salt}|{f['id']}".encode("utf-8")).hexdigest()
    month = [f for f in facts or [] if today.month in f.get("months", [])]
    matched = sorted((f for f in month if f.get("condition") in conditions), key=order)
    plain = sorted((f for f in month if not f.get("condition")), key=order)
    return (matched + plain)[:FACTS_MAX]


def fact_item(fact, today):
    return {"id": f"season-{fact['id']}", "kind": "season", "title": fact["title"], "text": fact["text"],
            "date": today.isoformat(), "condition": fact.get("condition"),
            "source": {"name": fact["source_name"], "url": fact["source_url"]}}


def assemble_news(start_items, season_items, today):
    """Новости стартов — от ближайшего старта (прошедшие тоже близки: им
    нужен результат), внутри старта в порядке видов; затем сезонные."""
    kind_order = {k: i for i, k in enumerate(("result", "countdown", "forecast", "checklist", "taper"))}
    starts_part = sorted(
        (i for i in start_items if i),
        key=lambda i: (abs((to_date(i["start_date"]) - today).days), i["start_date"],
                       kind_order.get(i["kind"], 9)))
    return starts_part + list(season_items)
