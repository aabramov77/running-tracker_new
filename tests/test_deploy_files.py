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


@pytest.mark.parametrize("name", ["index.html", "app.js", "style.css", "README.md", "pytest.ini", "VERSION"])
def test_frontend_and_docs_stay_out_of_the_image(name):
    assert _excluded(name)


@pytest.mark.parametrize("directory", ["brand/", "scripts/"])
def test_site_directories_stay_out_of_the_image(directory):
    # _excluded разбирает только файлы корня, поэтому каталог — по шаблону
    assert directory in _patterns(".gcloudignore")


def test_demo_stand_stays_out_of_the_image():
    """Демо-стенд UX (change ux-expert-agent): обход входа через Google не
    должен уехать в образ Cloud Run. tests/ исключает и tests/demo/, поэтому
    каталог проверяется шаблоном, как brand/ выше."""
    assert "tests/" in _patterns(".gcloudignore")
    assert fnmatch("tests/demo/ux_demo_server.py", "tests/*")


# ── Деплой: настройки Garmin и Telegram в одной команде (#43, задача 9.1) ─────

WORKFLOW = REPO / ".github" / "workflows" / "deploy-cloudrun.yml"


def _workflow_text():
    return WORKFLOW.read_text(encoding="utf-8")


def _merge_block(text):
    """case-блок склейки секретов из шага деплоя — исполняется как есть."""
    start = text.index('case "$SECRETS" in')
    end = text.index("esac", start) + len("esac")
    return text[start:end]


@pytest.mark.parametrize("garmin, telegram, expected", [
    ("", "", ""),
    ("--set-secrets=GARMIN_CLIENT_ID=g:latest", "", "--set-secrets=GARMIN_CLIENT_ID=g:latest"),
    ("", ",TELEGRAM_BOT_TOKEN=t:latest,TELEGRAM_WEBHOOK_SECRET=w:latest",
     "--set-secrets=TELEGRAM_BOT_TOKEN=t:latest,TELEGRAM_WEBHOOK_SECRET=w:latest"),
    ("--set-secrets=GARMIN_CLIENT_ID=g:latest", ",TELEGRAM_BOT_TOKEN=t:latest",
     "--set-secrets=GARMIN_CLIENT_ID=g:latest,TELEGRAM_BOT_TOKEN=t:latest"),
], ids=["оба выключены", "только garmin", "только telegram", "оба включены"])
def test_deploy_secrets_flag_combines_garmin_and_telegram(garmin, telegram, expected):
    """Строка деплоя собирается с выключенным и включённым ботом, вместе с
    Garmin и без: у gcloud один --set-secrets, списки склеиваются."""
    import subprocess
    script = f'SECRETS="{garmin}{telegram}"\n{_merge_block(_workflow_text())}\necho "$SECRETS"'
    done = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == expected


def test_telegram_settings_step_follows_the_garmin_pattern():
    """Шаг настроек Telegram (#43): без TELEGRAM_MODE_<env> ничего не добавляет;
    включённый — режим, имя бота, флаг Garmin, очередь, адрес функции, APP_URL
    и два секрета стенда."""
    text = _workflow_text()
    step = text[text.index("- id: telegram"):text.index("- name: Deploy to Cloud Run")]
    # выключен — выход без переменных, как у Garmin
    assert 'if [ -z "$MODE" ] || [ "$MODE" = "off" ]; then' in step
    assert 'echo "Telegram: off"' in step
    # включён — полный набор переменных из design (решение 4)
    for piece in ("TELEGRAM_MODE=$MODE", "TELEGRAM_GARMIN=$GARMIN",
                  "TELEGRAM_BOT_USERNAME=$BOT", "TELEGRAM_TASKS_QUEUE=$LOC/queues/telegram-$ENV_NAME",
                  "TELEGRAM_TASKS_SA=telegram-tasks@$PROJECT.iam.gserviceaccount.com",
                  "TELEGRAM_TASKS_URL=$URL", "APP_URL=$APP",
                  "TELEGRAM_BOT_TOKEN=telegram-bot-token-$ENV_NAME:latest",
                  "TELEGRAM_WEBHOOK_SECRET=telegram-webhook-secret-$ENV_NAME:latest"):
        assert piece in step, piece
    deploy = text[text.index("- name: Deploy to Cloud Run"):]
    assert "${{ steps.garmin.outputs.env }}${{ steps.telegram.outputs.env }}" in deploy


def test_telegram_settings_require_bot_name_and_app_url():
    """#43 (ревью): при включённом боте деплой падает без имени бота или
    APP_URL — без них ссылка привязки и ссылки из бота пусты; DEPLOY.md
    называет обе переменные обязательными."""
    step = _workflow_text()[_workflow_text().index("- id: telegram"):]
    step = step[:step.index("- name: Deploy to Cloud Run")]
    assert "TELEGRAM_BOT_$ENV_NAME (имя бота) не задано" in step
    assert "APP_URL_$ENV_NAME (адрес фронта) не задано" in step
    deploy_md = (REPO / "DEPLOY.md").read_text(encoding="utf-8")
    assert "обе" in deploy_md and "обязательны" in deploy_md
