# Деплой

## Как устроено

| Ветка | Функция Cloud Run | Бакет | Фронтенд |
|---|---|---|---|
| `Dev` | `runs-api-dev` | `running-tracker-aabramov77-dev` | Cloudflare Pages |
| `main` | `runs-api` | `running-tracker-aabramov77` | GitHub Pages |

**Бэкенд** деплоит
[.github/workflows/deploy-cloudrun.yml](.github/workflows/deploy-cloudrun.yml)
на push в `Dev` или `main`, если изменились `*.py` (кроме `tests/`),
`requirements.txt`, `.gcloudignore`, `.gitignore` или сам workflow:

1. job `test` — pytest на Python 3.11; тесты упали — деплоя нет;
2. job `deploy` — вход в GCP через Workload Identity Federation (без JSON-ключей)
   и `gcloud run deploy --source=. --function=runs_api --base-image=python311`
   с `BUCKET_NAME` нужного стенда.

В образ уходят только файлы бэкенда: `*.py` корня, `requirements.txt`,
`race_catalog.json` и `seasonal_facts.json`. Остальное отсекает `.gcloudignore`,
а `tests/test_deploy_files.py` следит, чтобы он не отрезал нужное: без
справочника бэкенд молча работает с пустым списком.

**Фронтенд** (`index.html`, `app.js`, `style.css`, `landing.css`) раздаётся
из корня ветки как есть, без сборки. Какой API вызывать, `app.js` решает по
hostname в первых строках: `aabramov77.github.io` — прод, любой другой — dev.
Изменили `app.js` или стили — поднимите `?v=N` в `index.html`, иначе браузер
возьмёт старую версию из кэша.

## Передеплоить без изменений в коде

GitHub → **Actions** → **Deploy Cloud Run** → **Run workflow** → ветка.
Путь тот же, что при push: сначала тесты, потом деплой.

## Ручной деплой из командной строки

Только если CI недоступен. Деплойте из чистой копии нужной ветки:
`--source=.` заберёт всё, что не исключено в `.gcloudignore`, в том числе
незакоммиченные правки.

```bash
python -m pytest -q
gcloud meta list-files-for-upload .   # что уйдёт в образ
gcloud run deploy runs-api-dev \
  --source=. --function=runs_api --base-image=python311 \
  --region=europe-west1 --allow-unauthenticated \
  --set-env-vars=BUCKET_NAME=running-tracker-aabramov77-dev \
  --project=<PROJECT_ID>
```

Для прода — `runs-api` и `BUCKET_NAME=running-tracker-aabramov77`.

## Проверка после деплоя

Новая ревизия появляется через несколько минут после push:

```bash
gcloud run revisions list --service=runs-api-dev --region=europe-west1 --limit=2
```

На каком образе собрана функция (ожидается `…/runtimes/python311`):

```bash
gcloud run services describe runs-api-dev --region=europe-west1 \
  --format="value(metadata.annotations.'run.googleapis.com/build-base-image')"
```

Без токена API отвечает 401 на любой маршрут — это норма. Работу проверяют
через приложение на стенде.

## Первоначальная настройка

Бакеты, сервисные аккаунты, Workload Identity Federation, Cloudflare Pages и
OAuth-origin — [docs/env-split-and-cd.md](docs/env-split-and-cd.md), почему
выбраны эти инструменты — [docs/env-split-and-cd-decisions.md](docs/env-split-and-cd-decisions.md).

Структура данных в бакете — раздел «Структура данных в GCS» в
[README.md](README.md); правила хранения (новые версии вместо перезаписи,
только мягкое удаление) — в [CLAUDE.md](CLAUDE.md).
