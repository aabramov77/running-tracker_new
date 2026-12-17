"""Старты пользователя и лента новостей (#30): сайт старта, поиск сайта через
провайдера ИИ, старты для API, лента.

Вынесено из storage.py (#103). Чистые правила — в starts.py: какие старты есть
в планах, каталог, события ленты, сезонные факты. Здесь — то, что читает и
пишет бакет. Зависит от gcs_store и от чтений storage (планы, результаты,
профиль); storage этот модуль не импортирует, его вызывает только api.
"""
import json
import os
import re
import secrets as secrets_mod
from datetime import datetime

import httpx

from compliance import (DEFAULT as UNDATED, WORKOUT_RACE, anchor_source, current_week_idx,
                        plan_compliance, to_date)
from gcs_store import StorageBusy, WRITE_ATTEMPTS, create_json, create_unique_json, upfx
from starts import (assemble_news, checklist_item, collect_starts, countdown_item,
                    fact_item, forecast_item, load_catalog, pick_facts, result_item,
                    taper_item, weather_conditions)
from storage import (llm_api_key, llm_configured, plan_dating_start, read_athlete_profile,
                     read_plan_weeks, read_plans_index, read_races)
from weather import (DAYS_AHEAD as WEATHER_DAYS_AHEAD, clothing, day_weather,
                     fetch_forecast, parse_run_time)


# ── Старты и сайт старта (#30) ───────────────────────────────────────────────
#
# Сами старты не хранятся — их собирает starts.collect_starts из планов.
# Хранятся только решения пользователя о сайте старта: каждая запись — новая
# неизменяемая версия (create_json), текущий сайт — свёртка версий. Удалять и
# перезаписывать нечего: «сменить сайт» и «отказаться» — тоже версии.

START_KEY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}-[0-9a-z-]{1,40}$")
START_SITE_STATUSES = ("confirmed", "rejected", "cleared")
START_SITE_SOURCES = ("catalog", "search", "manual")
START_URL_MAX = 500


def p_start_site_prefix(sub, key):   return f"{upfx(sub)}starts/{key}/site/"
def p_start_site(sub, key, v):       return f"{p_start_site_prefix(sub, key)}v{v}.json"
def p_start_search_prefix(sub, key): return f"{upfx(sub)}starts/{key}/search/"
def p_catalog_suggestion(ts, sub, rnd): return f"starts/catalog_suggestions/{ts}-{sub}-{rnd}.json"


def start_url_domain(url):
    """Домен адреса без «www.» или None, если адрес не http(s) или длиннее
    START_URL_MAX. Сервер страницу не открывает — только проверяет вид."""
    from urllib.parse import urlsplit
    if not isinstance(url, str) or len(url) > START_URL_MAX:
        return None
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return None
    host = (parts.hostname or "").lower()
    if parts.scheme not in ("http", "https") or "." not in host:
        return None
    return host[4:] if host.startswith("www.") else host


def read_start_site_versions(bucket, sub, key):
    """Все версии решений о сайте старта, по номеру версии."""
    out = []
    for blob in bucket.list_blobs(prefix=p_start_site_prefix(sub, key)):
        if blob.name.endswith(".json"):
            out.append(json.loads(blob.download_as_text()))
    return sorted(out, key=lambda r: r.get("version", 0))


def start_site_state(versions):
    """Свёртка версий: текущий подтверждённый сайт (или None) и домены, от
    которых пользователь отказался."""
    current, rejected = None, set()
    for rec in versions:
        if rec.get("status") == "confirmed":
            current = rec
        elif rec.get("status") == "cleared":
            current = None
        elif rec.get("status") == "rejected" and rec.get("domain"):
            rejected.add(rec["domain"])
    return {"current": current, "rejected": sorted(rejected)}


def write_start_site(bucket, sub, key, status, url, source, start, author, reason=""):
    """Новая версия решения о сайте старта. Номер — следующий за последним;
    два запроса разом: второй получает отказ предусловия и пишет следующую
    версию поверх свежего списка."""
    domain = start_url_domain(url) if url else None
    for _ in range(WRITE_ATTEMPTS):
        last = max((r.get("version", 0) for r in read_start_site_versions(bucket, sub, key)), default=0)
        rec = {
            "version": last + 1,
            "supersedes_version": last or None,
            "status": status,
            "url": (url or "").strip() if status != "cleared" else "",
            "domain": domain if status != "cleared" else None,
            "source": source,
            "start": {"name": start["name"], "date": start["date"]},
            "created_at": datetime.utcnow().isoformat() + "Z",
            "created_by": author,
            "change_reason": reason,
        }
        if create_json(bucket, p_start_site(sub, key, last + 1), rec):
            return rec
    raise StorageBusy()


def write_catalog_suggestion(bucket, sub, start, url, source):
    """Предложение в каталог стартов для администратора (#29) — отдельный
    неизменяемый объект. Каталог оно не меняет."""
    def make():
        ts = datetime.utcnow().strftime("%Y%m%dT%H%M%S%f")
        obj = {"start": start, "url": url, "domain": start_url_domain(url), "source": source,
               "sub": sub, "created_at": datetime.utcnow().isoformat() + "Z"}
        return p_catalog_suggestion(ts, sub, secrets_mod.token_hex(4)), obj
    return create_unique_json(bucket, make)


def read_start_search(bucket, sub, key):
    """Последний сохранённый результат поиска сайта старта или None."""
    found = [b for b in bucket.list_blobs(prefix=p_start_search_prefix(sub, key)) if b.name.endswith(".json")]
    if not found:
        return None
    return json.loads(max(found, key=lambda b: b.name).download_as_text())


def write_start_search(bucket, sub, key, result):
    """Результат поиска — неизменяемый объект: повторное открытие читает его,
    а не тратит новую попытку лимита."""
    def make():
        ts = datetime.utcnow().strftime("%Y%m%dT%H%M%S%f")
        return f"{p_start_search_prefix(sub, key)}{ts}-{secrets_mod.token_hex(3)}.json", result
    return create_unique_json(bucket, make)


# ── Поиск сайта старта через провайдера ИИ (#30) ─────────────────────────────
#
# Только OpenAI: веб-поиск у него есть в Responses API (инструмент
# web_search). У DeepSeek поиска нет, Anthropic в интерфейсе не предлагается
# (#38). Адреса кандидатов берутся только из цитат-ссылок ответа
# (annotations url_citation) — из реальной выдачи, а не из текста модели.

START_SEARCH_PROVIDERS = ("openai",)
START_SEARCH_MAX = 3
# Агрегаторы, перепродажа слотов, справочники, медиа и соцсети — не сайт
# организатора. Платформы регистрации (RussiaRunning и т. п.) не здесь: через
# них старты официально и продаются. Официальные страницы во «ВКонтакте» тоже
# бывают — их пользователь подтверждает сам.
START_SEARCH_BLOCKED = (
    "wikipedia.org", "youtube.com", "facebook.com", "instagram.com", "twitter.com", "x.com",
    "dzen.ru", "pikabu.ru", "sports.ru", "championat.com", "sport-express.ru", "rbc.ru",
    "tripadvisor.com", "ahotu.com", "worldsmarathons.com", "marathonguide.com", "probeg.org",
    "marathonec.ru", "findarace.com", "runningintheusa.com", "racecheck.com", "strava.com",
)


def start_search_available(cfg):
    return llm_configured(cfg) and cfg.get("provider") in START_SEARCH_PROVIDERS


def _start_search_prompt(start, city):
    where = f", город {city}" if city else ""
    return (f"Найди официальный сайт беговых соревнований «{start['name']}», "
            f"дата {start['date']}{where}: сайт организатора или официальную страницу "
            "регистрации на этот старт. Новостные сайты, агрегаторы, перепродажа слотов и "
            "справочники не подходят. Ответь одной-двумя фразами по-русски, каждая "
            "найденная страница — ссылкой.")


def parse_start_search(data, rejected=()):
    """Кандидаты из ответа Responses API: только адреса из url_citation, без
    заблокированных и отклонённых доменов, по одному на домен, не больше
    START_SEARCH_MAX. Пояснение — процитированный фрагмент ответа."""
    out, seen = [], set(rejected)
    for item in (data or {}).get("output") or []:
        if item.get("type") != "message":
            continue
        for part in item.get("content") or []:
            if part.get("type") != "output_text":
                continue
            text = part.get("text") or ""
            for ann in part.get("annotations") or []:
                if ann.get("type") != "url_citation":
                    continue
                url = ann.get("url") or ""
                domain = start_url_domain(url)
                if not domain or domain in seen or any(
                        domain == b or domain.endswith("." + b) for b in START_SEARCH_BLOCKED):
                    continue
                seen.add(domain)
                lo, hi = ann.get("start_index"), ann.get("end_index")
                why = text[lo:hi] if isinstance(lo, int) and isinstance(hi, int) else ""
                out.append({"url": url.strip(), "domain": domain,
                            "title": str(ann.get("title") or "")[:200],
                            "why": " ".join(why.split())[:240]})
                if len(out) >= START_SEARCH_MAX:
                    return out
    return out


def search_start_site(cfg, start, city=None, rejected=()):
    """Один поиск официального сайта старта через веб-поиск OpenAI.
    {"candidates": [...], "model", "searched_at"}. Сбой сети и ответа
    поднимается — вызывающий возвращает попытку лимита. Сбой чтения ключа
    из Secret Manager (#55) — тоже."""
    api_key = llm_api_key(cfg)
    res = httpx.post(
        "https://api.openai.com/v1/responses",
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        json={
            "model": cfg["model"],
            "tools": [{"type": "web_search",
                       "filters": {"blocked_domains": list(START_SEARCH_BLOCKED)}}],
            "tool_choice": "required",
            "input": _start_search_prompt(start, city),
        },
        timeout=90.0,
    )
    res.raise_for_status()
    return {"candidates": parse_start_search(res.json(), rejected),
            "model": cfg["model"], "searched_at": datetime.utcnow().isoformat() + "Z"}


# ── Старты пользователя для API (#30) ────────────────────────────────────────

RACE_CATALOG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "race_catalog.json")
_race_catalog = None


def race_catalog():
    """Каталог стартов из репозитория; файла нет — пустой каталог."""
    global _race_catalog
    if _race_catalog is None:
        try:
            _race_catalog = load_catalog(RACE_CATALOG_PATH)
        except FileNotFoundError:
            _race_catalog = []
    return _race_catalog


def _start_site(start, versions, state):
    """Сайт старта: решения пользователя важнее каталога. Есть хоть одна
    версия — решает свёртка версий («убрать» прячет и каталожный сайт)."""
    if versions:
        cur = state["current"]
        return cur and {"url": cur["url"], "domain": cur["domain"], "source": cur["source"],
                        "version": cur["version"]}
    entry = start.get("catalog")
    if entry:
        return {"url": entry["site"], "domain": start_url_domain(entry["site"]),
                "source": "catalog", "version": None}
    return None


def build_user_starts(bucket, sub, today=None, search_available=False):
    """Старты пользователя с сайтом, состоянием поиска и признаком результата.
    Читающая операция: ничего не пишет."""
    today = today or datetime.utcnow().date()
    index = read_plans_index(bucket, sub)
    plans = [(p, read_plan_weeks(bucket, sub, p["id"]))
             for p in index.get("plans", []) if not p.get("archived")]
    result_days = [to_date(r.get("date")) for r in read_races(bucket, sub) if not r.get("deleted")]
    out = []
    for st in collect_starts(plans, today, race_catalog()):
        versions = read_start_site_versions(bucket, sub, st["key"])
        state = start_site_state(versions)
        site = _start_site(st, versions, state)
        found = None if site else read_start_search(bucket, sub, st["key"])
        entry = st["catalog"]
        out.append({
            "key": st["key"], "kind": st["kind"], "name": st["name"], "date": st["date"].isoformat(),
            "distance_km": st["distance_km"], "days_left": st["days_left"], "plans": st["plans"],
            "city": entry and entry.get("city"), "catalog_id": entry and entry["id"],
            "lat": entry and entry.get("lat"), "lon": entry and entry.get("lon"),
            # Серия из каталога (SuperHalfs): вторая ссылка — новости серии
            "series": (entry or {}).get("series"),
            "site": site, "rejected": state["rejected"],
            "search": {"available": bool(search_available and not site), "done": found is not None,
                       "candidates": [c for c in (found or {}).get("candidates", [])
                                      if c.get("domain") not in state["rejected"]]},
            "has_result": any(d and abs((d - st["date"]).days) <= 1 for d in result_days),
        })
    return out


# ── Лента новостей (#30) ─────────────────────────────────────────────────────

SEASONAL_FACTS_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "seasonal_facts.json")
_seasonal_facts = None


def seasonal_facts():
    """Подборка сезонных фактов и чек-лист недели старта из репозитория."""
    global _seasonal_facts
    if _seasonal_facts is None:
        try:
            with open(SEASONAL_FACTS_PATH, encoding="utf-8") as f:
                data = json.load(f)
        except FileNotFoundError:
            data = {}
        _seasonal_facts = {"facts": data.get("facts", []), "race_week": data.get("race_week", [])}
    return _seasonal_facts


def _day_wx(lat, lon, day, profile):
    """Погода на день и час тренировки из профиля или None (нет прогноза,
    день вне окна)."""
    forecast = fetch_forecast(lat, lon)
    return forecast and day_weather(forecast, day, parse_run_time(profile.get("run_time")))


def _taper_news(bucket, sub, start, card, today):
    """Новость о подводке, если текущая неделя плана главного старта — «Подводка»."""
    weeks = read_plan_weeks(bucket, sub, card["id"])
    begin = plan_dating_start(card, weeks)
    if not weeks or anchor_source(begin, weeks) == UNDATED:
        return None
    full = plan_compliance(weeks, [], begin, card["id"])
    cw = current_week_idx(begin, len(weeks), today=today, weeks=weeks)
    week, row = full["weeks"][cw], weeks[cw] or {}
    if row.get("type") != "taper" or not (to_date(week["start"]) <= today <= to_date(week["end"])):
        return None
    return taper_item(start, today, week["planned_km"], week["complete"])


def build_user_news(bucket, sub, today=None):
    """Лента: новости стартов (отсчёт, результат, чек-лист, прогноз, подводка)
    и сезонные факты. Читающая операция: в бакет ничего не пишется."""
    today = today or datetime.utcnow().date()
    profile = read_athlete_profile(bucket, sub)[0]
    loc = profile.get("location") or {}
    facts = seasonal_facts()
    cards = {p["id"]: p for p in read_plans_index(bucket, sub).get("plans", [])}
    items = []
    for st in build_user_starts(bucket, sub, today):
        items += [countdown_item(st, today), result_item(st, today),
                  checklist_item(st, today, facts["race_week"])]
        if 0 <= st["days_left"] < WEATHER_DAYS_AHEAD:
            lat, lon, city = ((st["lat"], st["lon"], st["city"]) if st["lat"] is not None
                              else (loc.get("lat"), loc.get("lon"), loc.get("name")))
            wx = _day_wx(lat, lon, to_date(st["date"]), profile) if lat is not None else None
            if wx:
                wear = clothing(wx, WORKOUT_RACE, profile.get("cold_sensitivity") or "")
                items.append(forecast_item(st, today, wx["public"], wear, city))
        main = next((p for p in st["plans"] if p["kind"] == "main"), None)
        if main and main["id"] in cards and st["days_left"] >= 0:
            items.append(_taper_news(bucket, sub, st, cards[main["id"]], today))
    wx_today = _day_wx(loc["lat"], loc["lon"], today, profile) if loc.get("lat") is not None else None
    season = [fact_item(f, today) for f in
              pick_facts(facts["facts"], today, weather_conditions(today, wx_today), sub)]
    return assemble_news(items, season, today)
