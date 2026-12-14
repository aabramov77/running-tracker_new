"""Пользовательское соглашение (#111): принятие и закрытый без него API.

Остальные тесты маршрутов считают соглашение принятым (conftest,
_terms_accepted); здесь проверка настоящая — метка real_terms.
"""
import json
import re
from pathlib import Path

import pytest

from conftest import FakeRequest

pytestmark = pytest.mark.real_terms


def _body(response):
    return json.loads(response[0])


def _accept(api, revision, **kw):
    return api(FakeRequest("POST", "/terms/accept", {"revision": revision}), **kw)


@pytest.fixture
def current():
    from config import TERMS_REVISION
    return TERMS_REVISION


@pytest.fixture
def terms(fake_bucket):
    import terms_store
    return terms_store


# ── /me и закрытый API ───────────────────────────────────────────────────────

def test_me_reports_terms_before_acceptance(api, current):
    response = api(FakeRequest("GET", "/me"))
    assert response[1] == 200
    assert _body(response)["terms"] == {"current": current, "accepted": None}


def test_api_is_closed_without_acceptance(api, current):
    response = api(FakeRequest("GET", "/plans"))
    assert response[1] == 403
    assert _body(response) == {"error": "terms_not_accepted", "terms_revision": current}


def test_unknown_path_is_closed_too(api):
    """Проверка идёт до разбора пути: маршруты не перебрать по кодам."""
    response = api(FakeRequest("GET", "/no-such-route"))
    assert response[1] == 403 and _body(response)["error"] == "terms_not_accepted"


def test_pending_user_sees_terms_first(api):
    response = api(FakeRequest("GET", "/no-such-route"), approved=False)
    assert response[1] == 403 and _body(response)["error"] == "terms_not_accepted"


def test_pending_user_can_accept_then_waits_for_approval(api, current):
    assert _accept(api, current, approved=False)[1] == 200
    response = api(FakeRequest("GET", "/plans"), approved=False)
    assert response[1] == 403 and _body(response)["error"] == "pending_approval"


def test_after_acceptance_routes_work(api, current):
    assert _accept(api, current)[1] == 200
    assert api(FakeRequest("GET", "/plans"))[1] == 200
    assert _body(api(FakeRequest("GET", "/me")))["terms"] == {"current": current,
                                                              "accepted": current}


def test_garmin_service_routes_do_not_need_acceptance(api):
    """Уведомления Garmin без токена пользователя: при выключенном Garmin —
    404, как раньше, а не 403 terms_not_accepted."""
    response = api(FakeRequest("POST", "/garmin/push/abcdefghijklmnop0123", {}))
    assert response[1] == 404


# ── Принятие ─────────────────────────────────────────────────────────────────

def test_first_acceptance_writes_version_1(api, fake_bucket, terms, current):
    response = _accept(api, current)
    assert response[1] == 200
    assert _body(response)["terms"] == {"current": current, "accepted": current}
    history = terms.acceptance_history(fake_bucket, "u1")
    assert len(history) == 1
    v1 = history[0]
    assert v1["version"] == 1 and v1["revision"] == current
    assert v1["email"] == "runner@example.com" and v1["created_by"] == "runner@example.com"
    assert v1["change_reason"] == "принятие соглашения"
    assert v1["supersedes_version"] is None and v1["created_at"]


def test_repeated_acceptance_adds_no_version(api, fake_bucket, terms, current):
    _accept(api, current)
    _accept(api, current)
    assert len(terms.acceptance_history(fake_bucket, "u1")) == 1


def test_wrong_revision_is_409_and_writes_nothing(api, fake_bucket, terms, current):
    response = _accept(api, "2000-01-01")
    assert response[1] == 409
    assert _body(response) == {"error": "terms_revision_mismatch", "terms_revision": current}
    assert terms.acceptance_history(fake_bucket, "u1") == []


def test_missing_revision_is_409(api, current):
    response = api(FakeRequest("POST", "/terms/accept", {}))
    assert response[1] == 409


def test_accept_needs_post(api):
    response = api(FakeRequest("GET", "/terms/accept"))
    assert response[1] == 405 and response[2]["Allow"] == "POST"


def test_new_revision_needs_new_acceptance(api, fake_bucket, terms, monkeypatch, current):
    _accept(api, current)
    newer = "2099-01-01"
    monkeypatch.setattr(terms, "TERMS_REVISION", newer)
    monkeypatch.setattr(terms, "_accepted_current", set())   # новая редакция = новый деплой
    import api as api_module
    monkeypatch.setattr(api_module, "TERMS_REVISION", newer)

    response = api(FakeRequest("GET", "/plans"))
    assert response[1] == 403 and _body(response)["terms_revision"] == newer
    assert _accept(api, newer)[1] == 200
    history = terms.acceptance_history(fake_bucket, "u1")
    assert [v["revision"] for v in history] == [current, newer]
    assert history[1]["version"] == 2 and history[1]["supersedes_version"] == 1
    assert api(FakeRequest("GET", "/plans"))[1] == 200


def test_acceptance_is_cached_per_instance(api, terms, monkeypatch, current):
    _accept(api, current)

    def boom(*a, **k):
        raise AssertionError("запись принятия перечитана")

    monkeypatch.setattr(terms, "read_state_record", boom)
    assert api(FakeRequest("GET", "/plans"))[1] == 200


def test_acceptance_from_another_instance_is_picked_up(api, fake_bucket, terms, current):
    """Непринявшие не кэшируются: принятие через другой экземпляр видно сразу."""
    assert api(FakeRequest("GET", "/plans"))[1] == 403
    api(FakeRequest("GET", "/me"))     # пользователь зарегистрирован
    terms.write_state_record(fake_bucket, terms.p_terms_manifest("u1"),
                             lambda v: terms.p_terms_ver("u1", v),
                             {"revision": current, "email": "runner@example.com"},
                             author="runner@example.com", reason="принятие соглашения")
    assert api(FakeRequest("GET", "/plans"))[1] == 200


# ── Страницы соглашения ──────────────────────────────────────────────────────

REPO = Path(__file__).resolve().parent.parent
PAGES = {"ru": REPO / "terms.html", "en": REPO / "terms-en.html"}
OTHER = {"ru": "terms-en.html", "en": "terms.html"}
POLICY = {"ru": "privacy.html", "en": "privacy-en.html"}
SECTIONS = ["parties", "eligibility", "service", "not-medical", "ai", "coach", "conduct",
            "abuse", "data", "third-party", "garmin", "liability", "changes", "termination",
            "law", "contact"]
CONTACT = "abgussoft@gmail.com"


def _page(lang):
    return PAGES[lang].read_text(encoding="utf-8")


def _section(html, sid):
    return re.search(rf'<section id="{sid}">(.*?)</section>', html, re.S).group(1)


def _revision(html):
    m = re.search(r'<time id="revision" datetime="(\d{4}-\d{2}-\d{2})"', html)
    return m and m.group(1)


@pytest.mark.parametrize("lang", PAGES)
def test_page_links_other_language_and_policy(lang):
    html = _page(lang)
    assert f'href="{OTHER[lang]}"' in html
    assert f'href="{POLICY[lang]}"' in html


def test_versions_share_sections_and_revision_with_server(current):
    ru, en = _page("ru"), _page("en")
    assert re.findall(r'<section id="([a-z0-9-]+)"', ru) == SECTIONS
    assert re.findall(r'<section id="([a-z0-9-]+)"', en) == SECTIONS
    assert _revision(ru) == _revision(en) == current


@pytest.mark.parametrize("lang", PAGES)
def test_page_loads_no_scripts_or_external_resources(lang):
    html = _page(lang)
    assert "<script" not in html
    assert not re.search(r'\bsrc="https?://', html)
    assert not re.search(r'<link[^>]+href="https?://', html)
    assert "@import" not in html
    assert not re.search(r"url\(\s*['\"]?https?://", html)


@pytest.mark.parametrize("lang", PAGES)
def test_contact_and_abuse_reporting(lang):
    html = _page(lang)
    assert f'href="mailto:{CONTACT}"' in _section(html, "abuse")
    assert f'href="mailto:{CONTACT}"' in _section(html, "contact")
    assert "Abgus Software" in _section(html, "parties")


KEY = {
    "ru": {"eligibility": "18 лет", "not-medical": "не являются медицинской консультацией",
           "law": "Российской Федерации", "service": "как есть"},
    "en": {"eligibility": "18 years", "not-medical": "not medical advice",
           "law": "Russian Federation", "service": "as is"},
}


@pytest.mark.parametrize("lang", PAGES)
def test_key_provisions(lang):
    html = _page(lang)
    for sid, phrase in KEY[lang].items():
        assert phrase in _section(html, sid), (sid, phrase)
    assert "30" in _section(html, "law")


GARMIN = {
    "ru": ["не являются стороной", "не даёт вам никаких гарантий", "не несёт перед вами ответственности",
           "отказываетесь от любых претензий", "статья 430", "в пользу Garmin"],
    "en": ["not a party", "no warranties", "not liable to you", "waive any claims",
           "Article 430", "benefit of Garmin"],
}


@pytest.mark.parametrize("lang", PAGES)
def test_garmin_protections(lang):
    """Положения в пользу Garmin (#111, требование программы Garmin)."""
    section = _section(_page(lang), "garmin")
    for phrase in GARMIN[lang]:
        assert phrase in section, phrase
