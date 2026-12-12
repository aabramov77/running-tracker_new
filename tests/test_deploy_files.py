"""Что уходит в образ Cloud Run: .gcloudignore не отрезает файлы бэкенда.

Каталог стартов и сезонные факты читаются с диска, и без файла storage
молча берёт пустой список — пропажу не заметили бы ни тесты, ни логи.
Шаблоны разбираются как в gitignore для файлов корня: решает последний
совпавший, «!» возвращает файл, шаблон каталога («docs/») файл не задевает.
"""
from fnmatch import fnmatch
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
INCLUDE = "#!include:"


def _patterns(name):
    out = []
    for line in (REPO / name).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line.startswith(INCLUDE):
            out += _patterns(line[len(INCLUDE):])
        elif line and not line.startswith("#"):
            out.append(line)
    return out


def _excluded(name):
    excluded = False
    for pat in _patterns(".gcloudignore"):
        negate = pat.startswith("!")
        pat = pat[1:] if negate else pat
        if pat.endswith("/"):
            continue
        if fnmatch(name, pat.lstrip("/")):
            excluded = not negate
    return excluded


def _backend_files(starts_store):
    data = [Path(starts_store.RACE_CATALOG_PATH), Path(starts_store.SEASONAL_FACTS_PATH)]
    assert all(p.parent == REPO and p.is_file() for p in data)
    return sorted(p.name for p in REPO.glob("*.py")) + ["requirements.txt"] + [p.name for p in data]


def test_backend_files_reach_the_image(starts_store_module):
    assert [f for f in _backend_files(starts_store_module) if _excluded(f)] == []


@pytest.mark.parametrize("name", ["gha-creds-1a2b.json", "client_secret_123.apps.googleusercontent.com.json"])
def test_secrets_stay_out_of_the_image(name):
    assert _excluded(name)


@pytest.mark.parametrize("name", ["index.html", "app.js", "style.css", "README.md", "pytest.ini"])
def test_frontend_and_docs_stay_out_of_the_image(name):
    assert _excluded(name)


def test_brand_assets_stay_out_of_the_image():
    # _excluded разбирает только файлы корня, поэтому каталог — по шаблону
    assert "brand/" in _patterns(".gcloudignore")
