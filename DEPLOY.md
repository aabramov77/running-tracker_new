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

## Garmin Connect

Интеграция с Garmin (#107, `openspec/changes/garmin-connect-integration/`).
Режим задаёт переменная репозитория (GitHub → Settings → Variables):
`GARMIN_MODE_DEV` и `GARMIN_MODE_PROD`.

| Значение | Что видят пользователи |
|---|---|
| нет / `off` | интеграции нет; маршруты Garmin отвечают 404 |
| `admin` | блок Garmin в профиле — только у администратора |
| `all` | у всех одобренных пользователей |

Пока переменной нет, workflow не добавляет флаги Garmin и не ссылается на
секреты. Поэтому сначала создайте ресурсы и секреты, потом задайте переменную
и передеплойте (workflow_dispatch).

### Ресурсы (один раз на проект)

`<project>` — id проекта, `<number>` — его номер,
`RUNTIME=<number>-compute@developer.gserviceaccount.com` — под ним работает
функция. `<env>` — `dev` или `prod`.

```bash
gcloud services enable secretmanager.googleapis.com cloudkms.googleapis.com \
  cloudtasks.googleapis.com --project=<project>

# Ключ для токенов Garmin: кольцо одно, ключ на стенд
gcloud kms keyrings create garmin --location=europe-west1 --project=<project>
gcloud kms keys create tokens-<env> --keyring=garmin --location=europe-west1 \
  --purpose=encryption --project=<project>
gcloud kms keys add-iam-policy-binding tokens-<env> --keyring=garmin \
  --location=europe-west1 --member="serviceAccount:$RUNTIME" \
  --role=roles/cloudkms.cryptoKeyEncrypterDecrypter --project=<project>

# Очередь разбора уведомлений, на стенд
gcloud tasks queues create garmin-<env> --location=europe-west1 --project=<project>
gcloud tasks queues add-iam-policy-binding garmin-<env> --location=europe-west1 \
  --member="serviceAccount:$RUNTIME" --role=roles/cloudtasks.enqueuer --project=<project>

# Аккаунт, от имени которого задача вызывает функцию (OIDC); один на оба стенда
gcloud iam service-accounts create garmin-tasks --project=<project>
gcloud iam service-accounts add-iam-policy-binding \
  garmin-tasks@<project>.iam.gserviceaccount.com \
  --member="serviceAccount:$RUNTIME" --role=roles/iam.serviceAccountUser --project=<project>
```

Проверка: `gcloud kms keys list --keyring=garmin --location=europe-west1`,
`gcloud tasks queues describe garmin-<env> --location=europe-west1`.

### Секреты (на стенд)

Значения вводите сами — в репозиторий и в чат с ассистентом они не попадают.
На уровне Starter client ID один, поэтому у `dev` и `prod` пока одинаковые
client ID и секрет приложения; ключ адреса уведомлений у каждого стенда свой.

```bash
for name in garmin-client-id-<env> garmin-client-secret-<env> garmin-push-key-<env>; do
  gcloud secrets create "$name" --replication-policy=automatic --project=<project>
  gcloud secrets add-iam-policy-binding "$name" --member="serviceAccount:$RUNTIME" \
    --role=roles/secretmanager.secretAccessor --project=<project>
done
# client ID и секрет — из портала Garmin; вводятся с клавиатуры, без истории shell
gcloud secrets versions add garmin-client-id-<env> --data-file=- --project=<project>
gcloud secrets versions add garmin-client-secret-<env> --data-file=- --project=<project>
# ключ адреса уведомлений — случайный, 32 байта
python -c "import secrets; print(secrets.token_urlsafe(32), end='')" | \
  gcloud secrets versions add garmin-push-key-<env> --data-file=- --project=<project>
```

После ввода значения нажмите Ctrl+D (в Windows — Ctrl+Z, Enter). Проверка:
`gcloud secrets versions list garmin-push-key-<env>`.

### Адреса уведомлений в портале Garmin

В портале указываются адрес уведомлений о файлах активностей, об отключении
пользователя и об изменении прав:
`<адрес функции>/garmin/push/<ключ из garmin-push-key-<env>>`.
Адрес функции — `gcloud run services describe runs-api-dev --region=europe-west1
--format='value(status.url)'`. Ключ:
`gcloud secrets versions access latest --secret=garmin-push-key-<env>`.

На Starter адрес уведомлений один на приложение. До выпуска он смотрит на dev,
перед выпуском его переключают на прод. Пока адрес смотрит на прод, dev
уведомлений не получает.

Redirect URL в портале — корень фронтенда:
`https://aabramov77.github.io/running-tracker_new/`.

### Откат

Задайте `GARMIN_MODE_<ENV>=off` (или удалите переменную) и передеплойте:
блок Garmin пропадает, маршруты Garmin отвечают 404, уведомления Garmin не
принимаются, и Garmin повторяет их, пока не истечёт срок. Данные и подключения
сохраняются, после включения всё продолжает работать. Уведомления в портале
можно отключить там же.

## Первоначальная настройка

Бакеты, сервисные аккаунты, Workload Identity Federation, Cloudflare Pages и
OAuth-origin — [docs/env-split-and-cd.md](docs/env-split-and-cd.md), почему
выбраны эти инструменты — [docs/env-split-and-cd-decisions.md](docs/env-split-and-cd-decisions.md).

Структура данных в бакете — раздел «Структура данных в GCS» в
[README.md](README.md); правила хранения (новые версии вместо перезаписи,
только мягкое удаление) — в [CLAUDE.md](CLAUDE.md).
