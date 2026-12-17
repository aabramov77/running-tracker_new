"""Сайт старта (#30): решения пользователя — неизменяемые версии в бакете."""
import json

import pytest

START = {"name": "Московский полумарафон", "date": "2027-04-26"}
KEY = "2027-04-26-moscow-half"


def _paths(fake_bucket, prefix):
    return sorted(n for n in fake_bucket._store if n.startswith(prefix))


def test_confirm_replace_and_clear_are_versions(starts_store_module, fake_bucket):
    st = starts_store_module
    st.write_start_site(fake_bucket, "u1", KEY, "confirmed", "https://www.run.example.org/half", "search",
                        START, "u1")
    st.write_start_site(fake_bucket, "u1", KEY, "confirmed", "https://reg.example.org/event/1", "manual",
                        START, "u1", "сменил сайт")
    versions = st.read_start_site_versions(fake_bucket, "u1", KEY)
    assert [(v["version"], v["supersedes_version"], v["domain"]) for v in versions] == \
        [(1, None, "run.example.org"), (2, 1, "reg.example.org")]
    assert st.start_site_state(versions)["current"]["url"] == "https://reg.example.org/event/1"
    st.write_start_site(fake_bucket, "u1", KEY, "cleared", None, "manual", START, "u1")
    state = st.start_site_state(st.read_start_site_versions(fake_bucket, "u1", KEY))
    assert state["current"] is None
    assert _paths(fake_bucket, "users/u1/starts/") == [
        f"users/u1/starts/{KEY}/site/v1.json", f"users/u1/starts/{KEY}/site/v2.json",
        f"users/u1/starts/{KEY}/site/v3.json"]                 # ничего не удалено и не перезаписано


def test_rejected_domains_are_remembered(starts_store_module, fake_bucket):
    st = starts_store_module
    st.write_start_site(fake_bucket, "u1", KEY, "rejected", "https://example-run.ru/x", "search", START, "u1")
    st.write_start_site(fake_bucket, "u1", KEY, "confirmed", "https://run.example.org", "search", START, "u1")
    state = st.start_site_state(st.read_start_site_versions(fake_bucket, "u1", KEY))
    assert state["rejected"] == ["example-run.ru"] and state["current"]["domain"] == "run.example.org"


def test_two_writers_at_once_get_consecutive_versions(starts_store_module, fake_bucket, monkeypatch):
    """Второй запрос прочитал список до записи первого: его версия занята —
    он перечитывает список и пишет следующую."""
    st = starts_store_module
    real = st.read_start_site_versions
    calls = []

    def stale(bucket, sub, key):
        if not calls:
            calls.append(1)
            seen = real(bucket, sub, key)       # пусто
            st.create_json(bucket, st.p_start_site(sub, key, 1),
                           {"version": 1, "status": "confirmed", "url": "https://a.example.org",
                            "domain": "a.example.org"})
            return seen
        return real(bucket, sub, key)

    monkeypatch.setattr(st, "read_start_site_versions", stale)
    rec = st.write_start_site(fake_bucket, "u1", KEY, "confirmed", "https://b.example.org", "manual", START, "u1")
    assert rec["version"] == 2 and rec["supersedes_version"] == 1
    first = json.loads(fake_bucket._store[f"users/u1/starts/{KEY}/site/v1.json"])
    assert first["url"] == "https://a.example.org"               # чужая версия не затёрта


@pytest.mark.parametrize("url,domain", [
    ("https://www.moscowmarathon.org/ru/", "moscowmarathon.org"),
    ("http://run.example.org", "run.example.org"),
    ("ftp://run.example.org", None),
    ("javascript:alert(1)", None),
    ("https://localhost/x", None),
    ("https://" + "a" * 600 + ".org", None),
    (None, None),
])
def test_url_check(starts_store_module, url, domain):
    assert starts_store_module.start_url_domain(url) == domain


def test_catalog_suggestion_is_a_separate_object(starts_store_module, fake_bucket):
    starts_store_module.write_catalog_suggestion(fake_bucket, "u1", START, "https://run.example.org", "search")
    names = _paths(fake_bucket, "starts/catalog_suggestions/")
    assert len(names) == 1 and names[0].endswith(".json") and "-u1-" in names[0]
    obj = json.loads(fake_bucket._store[names[0]])
    assert obj["start"] == START and obj["domain"] == "run.example.org" and obj["sub"] == "u1"


def test_search_result_is_cached(starts_store_module, fake_bucket):
    st = starts_store_module
    assert st.read_start_search(fake_bucket, "u1", KEY) is None
    st.write_start_search(fake_bucket, "u1", KEY, {"candidates": [{"url": "https://run.example.org"}]})
    assert st.read_start_search(fake_bucket, "u1", KEY)["candidates"][0]["url"] == "https://run.example.org"


# ── Поиск сайта через OpenAI ──────────────────────────────────────────────────

def _search_reply(text, cites):
    """Ответ Responses API: web_search_call и message с цитатами-ссылками."""
    anns = [{"type": "url_citation", "url": u, "title": t,
             "start_index": text.index(frag), "end_index": text.index(frag) + len(frag)}
            for u, t, frag in cites]
    return {"output": [
        {"type": "web_search_call", "status": "completed", "action": {"type": "search", "query": "q"}},
        {"type": "message", "content": [{"type": "output_text", "text": text, "annotations": anns}]}]}


REPLY_TEXT = ("Официальный сайт — run.example.org, регистрация на reg.example.org. "
              "Также пишут на ru.wikipedia.org и на fake-site.example.com.")
REPLY = _search_reply(REPLY_TEXT, [
    ("https://www.run.example.org/half?utm=1", "Полумарафон — официальный сайт", "Официальный сайт — run.example.org"),
    ("https://run.example.org/other", "Тот же домен", "run.example.org"),
    ("https://reg.example.org/event/7", "Регистрация", "регистрация на reg.example.org"),
    ("https://ru.wikipedia.org/wiki/X", "Википедия", "ru.wikipedia.org"),
])


def test_candidates_come_only_from_citations(starts_store_module):
    got = starts_store_module.parse_start_search(REPLY)
    assert [c["domain"] for c in got] == ["run.example.org", "reg.example.org"]   # wiki — в чёрном списке
    assert all("fake-site" not in c["url"] for c in got)                          # адрес из текста не берётся
    assert got[0]["why"] == "Официальный сайт — run.example.org"


def test_rejected_domains_are_not_offered_again(starts_store_module):
    got = starts_store_module.parse_start_search(REPLY, rejected=["run.example.org"])
    assert [c["domain"] for c in got] == ["reg.example.org"]


def test_no_more_than_three_candidates(starts_store_module):
    text = " ".join(f"s{i}.example.org" for i in range(6))
    reply = _search_reply(text, [(f"https://s{i}.example.org", "t", f"s{i}.example.org") for i in range(6)])
    assert len(starts_store_module.parse_start_search(reply)) == 3


# ── Маршруты /starts ──────────────────────────────────────────────────────────

class _Resp:
    def __init__(self, body):
        self._body = body

    def raise_for_status(self):
        pass

    def json(self):
        return self._body


def _half_plan(patched_api, fake_bucket, name="Полумарафон в парке", race_date="2027-04-26"):
    return patched_api.create_plan(fake_bucket, "u1", {"race_name": name, "race_date": race_date})


def _get_starts(api):
    from conftest import FakeRequest
    body, code, _ = api(FakeRequest("GET", "/starts"))
    assert code == 200, body
    return json.loads(body)


def _post(api, path, payload=None):
    from conftest import FakeRequest
    body, code, _ = api(FakeRequest("POST", path, json_body=payload or {}))
    return json.loads(body), code


def test_starts_route_lists_plan_starts(api, patched_api, fake_bucket):
    _half_plan(patched_api, fake_bucket)
    data = _get_starts(api)
    assert data["search_available"] is False                   # провайдер не настроен
    [st] = data["starts"]
    assert st["name"] == "Полумарафон в парке" and st["kind"] == "main" and st["distance_km"] == 21.1
    assert st["site"] is None and st["search"] == {"available": False, "done": False, "candidates": []}


def test_series_start_carries_the_series_news_link(api, patched_api, fake_bucket):
    """Старт из каталога, входящий в серию (SuperHalfs): сайт забега и ссылка на серию."""
    _half_plan(patched_api, fake_bucket, name="Пражский полумарафон", race_date="2027-04-03")
    [st] = _get_starts(api)["starts"]
    assert st["catalog_id"] == "prague-half" and st["site"]["source"] == "catalog"
    assert st["series"] == {"name": "SuperHalfs", "url": "https://www.superhalfs.com/en/articles/news/"}
    _half_plan(patched_api, fake_bucket, name="Полумарафон в парке", race_date="2027-05-02")
    assert [x["series"] for x in _get_starts(api)["starts"]][1] is None


def test_past_start_offers_the_result_until_one_is_saved(api, patched_api, fake_bucket):
    """«Внести результат» — пока среди результатов нет забега в пределах дня
    от даты старта."""
    from conftest import FakeRequest
    from datetime import date, timedelta
    day = date.today() - timedelta(days=3)
    _half_plan(patched_api, fake_bucket, race_date=day.isoformat())
    assert _get_starts(api)["starts"][0]["has_result"] is False
    api(FakeRequest("POST", "/races", {"id": 7, "name": "Полумарафон в парке",
                                       "date": (day + timedelta(days=1)).isoformat(),
                                       "dist_label": "HM", "time": "1:45:00"}))
    assert _get_starts(api)["starts"][0]["has_result"] is True


def test_manual_site_is_saved_and_suggested_for_the_catalog(api, patched_api, fake_bucket):
    _half_plan(patched_api, fake_bucket)
    key = _get_starts(api)["starts"][0]["key"]
    data, code = _post(api, f"/starts/{key}/site", {"action": "manual", "url": "https://run.example.org/half"})
    assert code == 201 and data["start"]["site"]["source"] == "manual"
    assert data["start"]["site"]["domain"] == "run.example.org"
    assert [n for n in fake_bucket._store if n.startswith("starts/catalog_suggestions/")]


@pytest.mark.parametrize("payload,field", [
    ({"action": "manual", "url": "javascript:alert(1)"}, "url"),
    ({"action": "delete", "url": "https://run.example.org"}, "action"),
])
def test_bad_site_requests_are_rejected(api, patched_api, fake_bucket, payload, field):
    _half_plan(patched_api, fake_bucket)
    key = _get_starts(api)["starts"][0]["key"]
    data, code = _post(api, f"/starts/{key}/site", payload)
    assert code == 400 and data["error"] == "validation_failed" and field in data["fields"]


def test_unknown_start_key_is_404(api, patched_api, fake_bucket):
    _half_plan(patched_api, fake_bucket)
    data, code = _post(api, "/starts/2027-04-26-0123456789ab/site", {"action": "clear"})
    assert code == 404


def test_search_is_not_called_without_a_searching_provider(api, patched_api, fake_bucket, starts_store_module, monkeypatch):
    patched_api.write_llm_config_version(fake_bucket, "deepseek", "deepseek-chat", "sk-test")
    calls = []
    monkeypatch.setattr(starts_store_module.httpx, "post", lambda *a, **k: calls.append(1))
    _half_plan(patched_api, fake_bucket)
    key = _get_starts(api)["starts"][0]["key"]
    data, code = _post(api, f"/starts/{key}/site/search")
    assert code == 400 and data["error"] == "search_unavailable" and calls == []


def test_search_uses_one_attempt_and_is_cached(api, patched_api, fake_bucket, starts_store_module, monkeypatch):
    patched_api.write_llm_config_version(fake_bucket, "openai", "gpt-test", "sk-test")
    calls = []

    def fake_post(url, headers=None, json=None, timeout=None):
        calls.append({"url": url, "body": json, "headers": headers})
        return _Resp(REPLY)

    monkeypatch.setattr(starts_store_module.httpx, "post", fake_post)
    _half_plan(patched_api, fake_bucket)
    key = _get_starts(api)["starts"][0]["key"]
    data, code = _post(api, f"/starts/{key}/site/search")
    assert code == 200 and data["usage"]["count"] == 1
    # ключ — из Secret Manager (#55): в конфиге его нет
    assert "api_key" not in patched_api.read_llm_config(fake_bucket)
    assert calls[0]["headers"]["Authorization"] == "Bearer sk-test"
    assert [c["domain"] for c in data["start"]["search"]["candidates"]] == ["run.example.org", "reg.example.org"]
    assert calls[0]["url"] == "https://api.openai.com/v1/responses"
    assert calls[0]["body"]["tools"][0]["type"] == "web_search"
    again, code = _post(api, f"/starts/{key}/site/search")
    assert code == 200 and len(calls) == 1 and "usage" not in again     # из кэша, попытка не тратится
    # отказ от кандидата убирает его из списка
    data, _ = _post(api, f"/starts/{key}/site",
                    {"action": "reject", "url": "https://www.run.example.org/half?utm=1", "source": "search"})
    assert [c["domain"] for c in data["start"]["search"]["candidates"]] == ["reg.example.org"]


def test_search_failure_returns_the_attempt(api, patched_api, fake_bucket, starts_store_module,
                                            storage_module, monkeypatch):
    patched_api.write_llm_config_version(fake_bucket, "openai", "gpt-test", "sk-test")

    def boom(*a, **k):
        raise starts_store_module.httpx.ConnectError("down")

    monkeypatch.setattr(starts_store_module.httpx, "post", boom)
    _half_plan(patched_api, fake_bucket)
    key = _get_starts(api)["starts"][0]["key"]
    data, code = _post(api, f"/starts/{key}/site/search")
    assert code == 502 and data["error"] == "search_failed"
    assert storage_module.read_advice_usage(fake_bucket, "u1").get("count", 0) == 0


def test_search_without_readable_key_returns_the_attempt(api, patched_api, fake_bucket,
                                                         starts_store_module, storage_module,
                                                         fake_secrets, monkeypatch):
    """#55: ключ не прочитался из Secret Manager — как сбой сети: к OpenAI не
    ходим, попытку возвращаем."""
    patched_api.write_llm_config_version(fake_bucket, "openai", "gpt-test", "sk-test")
    calls = []
    monkeypatch.setattr(starts_store_module.httpx, "post", lambda *a, **k: calls.append(1))
    _half_plan(patched_api, fake_bucket)
    key = _get_starts(api)["starts"][0]["key"]
    fake_secrets.broken = True
    data, code = _post(api, f"/starts/{key}/site/search")
    assert code == 502 and data["error"] == "search_failed" and calls == []
    assert storage_module.read_advice_usage(fake_bucket, "u1").get("count", 0) == 0
