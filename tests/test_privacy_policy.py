"""Политика конфиденциальности (#108) не расходится с кодом.

Две статичные страницы — privacy.html (RU) и privacy-en.html (EN). Тест
держит их в согласии друг с другом и с кодом: каждый внешний хост, к которому
обращается или на который ведёт фронтенд и бэкенд, должен быть отнесён к
получателю, названному в обеих версиях. Новый хост без строки в HOSTS ниже —
повод дополнить политику и обновить дату редакции.
"""
import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
INDEX = REPO / "index.html"
PAGES = {"ru": REPO / "privacy.html", "en": REPO / "privacy-en.html"}
OTHER = {"ru": "privacy-en.html", "en": "privacy.html"}
CONTACT = "abgussoft@gmail.com"

# суффикс хоста → как получатель назван в русской и английской версиях
HOSTS = {
    "accounts.google.com": ("Google", "Google"),
    "fonts.googleapis.com": ("Google Fonts", "Google Fonts"),
    "googleapis.com": ("Google Cloud", "Google Cloud"),     # KMS, Cloud Tasks (#107)
    "run.app": ("Google Cloud", "Google Cloud"),
    "github.io": ("GitHub Pages", "GitHub Pages"),          # адрес возврата из Garmin
    "garmin.com": ("Garmin", "Garmin"),                     # #107
    "api.telegram.org": ("Telegram", "Telegram"),           # #43
    "t.me": ("Telegram", "Telegram"),                       # ссылка на бота (#43)
    "cdnjs.cloudflare.com": ("Cloudflare", "Cloudflare"),
    "api.anthropic.com": ("Anthropic", "Anthropic"),
    "api.openai.com": ("OpenAI", "OpenAI"),
    "api.deepseek.com": ("DeepSeek", "DeepSeek"),
    "open-meteo.com": ("Open-Meteo", "Open-Meteo"),
    "yandex.ru": ("Яндекс", "Yandex"),
}

URL_HOST = re.compile(r"https?://([a-zA-Z0-9.-]+)")


def _page(lang):
    return PAGES[lang].read_text(encoding="utf-8")


def _code_hosts():
    files = sorted(REPO.glob("*.py")) + [REPO / "app.js", INDEX]
    hosts = set()
    for f in files:
        hosts |= set(URL_HOST.findall(f.read_text(encoding="utf-8")))
    return hosts


def _recipient(host):
    for suffix, names in HOSTS.items():
        if host == suffix or host.endswith("." + suffix):
            return names
    return None


def _revision(html):
    m = re.search(r'<time id="revision" datetime="(\d{4}-\d{2}-\d{2})"', html)
    return m and m.group(1)


def _section_ids(html):
    return re.findall(r'<section id="([a-z0-9-]+)"', html)


@pytest.mark.parametrize("lang", PAGES)
def test_page_exists_and_links_to_the_other_language(lang):
    html = _page(lang)
    assert f'href="{OTHER[lang]}"' in html


def test_versions_share_revision_and_sections():
    ru, en = _page("ru"), _page("en")
    assert _revision(ru), "privacy.html: нет <time id=\"revision\" datetime=…>"
    assert _revision(ru) == _revision(en)
    assert _section_ids(ru) and _section_ids(ru) == _section_ids(en)


@pytest.mark.parametrize("lang", PAGES)
def test_page_loads_no_scripts_or_external_resources(lang):
    html = _page(lang)
    assert "<script" not in html
    assert not re.search(r'\bsrc="https?://', html)
    assert not re.search(r'<link[^>]+href="https?://', html)
    assert "@import" not in html
    assert not re.search(r"url\(\s*['\"]?https?://", html)


def test_every_code_host_is_known():
    unknown = sorted(h for h in _code_hosts() if _recipient(h) is None)
    assert not unknown, f"внешние хосты без получателя в политике: {unknown}"


@pytest.mark.parametrize("lang", PAGES)
def test_every_code_host_recipient_is_named(lang):
    html = _page(lang)
    idx = 0 if lang == "ru" else 1
    missing = sorted({_recipient(h)[idx] for h in _code_hosts()
                      if _recipient(h) and _recipient(h)[idx] not in html})
    assert not missing, f"{PAGES[lang].name}: не названы {missing}"


@pytest.mark.parametrize("lang", PAGES)
def test_operator_and_contact(lang):
    html = _page(lang)
    assert f'href="mailto:{CONTACT}"' in html
    assert "Abgus Software" in html
    assert ("планируется" if lang == "ru" else "planned") in html.lower()


def test_consent_revision_matches_policy():
    """Согласие на ИИ для данных Garmin (#107) записывается с редакцией политики
    из config — она должна совпадать с датой на странице."""
    import config
    assert config.PRIVACY_REVISION == _revision(_page("ru"))


@pytest.mark.parametrize("lang", PAGES)
def test_garmin_section_and_ai_statement(lang):
    """Раздел о Garmin, заметное заявление об ИИ и физическое удаление (#107);
    блок Garmin в профиле ссылается на privacy.html#garmin."""
    html = _page(lang)
    assert '<section id="garmin">' in html
    notice = re.search(r'<p class="notice" id="garmin-ai">(.*?)</p>', html, re.S)
    assert notice, "нет заявления об обработке ИИ данных Garmin"
    text = notice.group(1)
    assert "Anthropic" in text and "OpenAI" in text and "DeepSeek" not in text
    retention = re.search(r'<section id="retention">(.*?)</section>', html, re.S).group(1)
    assert "Garmin" in retention
    assert ("физически" if lang == "ru" else "physically deleted") in retention


def test_landing_footer_links_policy_and_names_planned_company():
    html = INDEX.read_text(encoding="utf-8")
    foot = re.search(r'<footer class="l-foot">(.*?)</footer>', html, re.S).group(1)
    assert 'href="privacy.html"' in foot
    assert "Разработано компанией" not in foot
    assert "регистрация компании планируется" in foot


def test_help_faq_links_policy_in_new_tab():
    html = INDEX.read_text(encoding="utf-8")
    faq = re.search(r'<section class="card help-section" id="help-faq">(.*?)</section>',
                    html, re.S).group(1)
    assert re.search(r'<a href="privacy\.html" target="_blank" rel="noopener">', faq)


TERMS = {"ru": "terms.html", "en": "terms-en.html"}


def test_telegram_section_names_the_bot_and_its_traces():
    """#43: раздел о боте в обеих версиях, Telegram назван среди получателей,
    копии сообщений в чате переживают отвязку и удаление данных Garmin."""
    for lang in PAGES:
        html = _page(lang)
        assert '<section id="telegram">' in html
        recipients = re.search(r'<section id="recipients">(.*?)</section>', html, re.S).group(1)
        assert "Telegram" in recipients
        section = re.search(r'<section id="telegram">(.*?)</section>', html, re.S).group(1)
        assert ("только по вашему действию" if lang == "ru"
                else "only by your own action") in section
        assert ("остаются" in section) if lang == "ru" else ("remain" in section)
        # удаление данных из Garmin: копии в Telegram приложению не подвластны
        garmin_erase = re.search(r'<li><b>(Данные из Garmin|Garmin data)</b>(.*?)</li>',
                                  html, re.S)
        assert "Telegram" in garmin_erase.group(0)


@pytest.mark.parametrize("lang", PAGES)
def test_policy_links_terms_and_lists_acceptance(lang):
    """#111: политика ссылается на соглашение на своём языке и называет запись
    о его принятии среди хранимых данных."""
    html = _page(lang)
    assert f'href="{TERMS[lang]}"' in html
    data = re.search(r'<section id="data">(.*?)</section>', html, re.S).group(1)
    assert f'href="{TERMS[lang]}"' in data
    assert ("какую редакцию вы приняли" if lang == "ru" else "which revision you accepted") in data
