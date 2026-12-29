# Деплой

## Как устроено

| Ветка | Функция Cloud Run | Бакет | Фронтенд |
|---|---|---|---|
| `Dev` | `runs-api-dev` | `running-tracker-aabramov77-dev` | Cloudflare Pages |
| `main` | `runs-api` | `running-tracker-aabramov77` | GitHub Pages |

**Бэкенд** деплоит
[.github/workflows/deploy-cloudrun.yml](.github/workflows/deploy-cloudrun.yml)
на push в `Dev` или `main`, если изменились `*.py` (кроме `tests/` и `scripts/`),
`requirements.txt`, `.gcloudignore`, `.gitignore` или сам workflow:

1. job `test` — pytest на Python 3.11; тесты упали — деплоя нет;
2. job `deploy` — вход в GCP через Workload Identity Federation (без JSON-ключей)
   и `gcloud run deploy --source=. --function=runs_api --base-image=python311`
   с `BUCKET_NAME` нужного стенда.

В образ уходят только файлы бэкенда: `*.py` корня, `requirements.txt`,
`race_catalog.json` и `seasonal_facts.json`. Остальное отсекает `.gcloudignore`,
а `tests/test_deploy_files.py` следит, чтобы он не отрезал нужное: без
справочника бэкенд молча работает с пустым списком.

**Фронтенд** собирает [`scripts/build_site.py`](scripts/build_site.py).
Обе площадки публикуют только `_site/`: пять HTML-страниц, `app.js`, `style.css`,
`landing.css` и содержимое `brand/` и `vendor/`. При ошибке сборки остаётся
прежняя версия сайта. Какой API вызывать, `app.js` решает по hostname:
`aabramov77.github.io` — прод, любой другой — dev.
Для локальных скриптов и стилей сборка добавляет к ссылкам в HTML параметр
`?v=` с первыми 10 знаками SHA-256 файла. Ручной параметр в исходнике
останавливает сборку. В справке видны номер из `VERSION` и первые семь знаков
коммита GitHub или Cloudflare. При локальной сборке без переменных CI виден
только номер, на демо-стенде без сборки — «локальная».

## Фронтенд

### Как добавить файл

Добавьте путь от корня репозитория в `FILES` в `scripts/build_site.py`.
Файлы из `brand/` и `vendor/` попадают в сборку автоматически. Разрешены
`.html`, `.css`, `.js` и `.png`. Файл с именем, начинающимся с точки, или
другим расширением в этих каталогах остановит сборку. Обновите `EXPECTED`
в `tests/test_site_build.py`. Сохраните `brand/logo-300.png`: его адрес
используют внешние сервисы.

Запустите из корня `python scripts/build_site.py` (Python 3.9+, без зависимостей)
и `python -m pytest tests/test_site_build.py`. Скрипт заново создаёт `_site/`
и проверяет `src`, `href` и `url(…)` в стилях. Файлы, которые нужны только
из JavaScript или по внешним ссылкам, проверяйте также вручную.

### Переход на публикацию из `_site/`

1. Отправьте изменения в `Dev`. До смены настроек Cloudflare продолжит
   публиковать корень репозитория.
2. **Владелец:** в настройках сборки проекта Cloudflare Pages выберите
   Production branch `Dev`, Build command `python3 scripts/build_site.py`,
   Build output directory `_site`. Задайте `SKIP_DEPENDENCY_INSTALL=1`
   для сборок production и preview. Запустите новую сборку `Dev`.
   На [dev-стенде](https://running-tracker-new-4ih.pages.dev/) проверьте
   вход, `privacy.html`, `privacy-en.html`, `terms.html`, `terms-en.html`,
   картинку Garmin и QR-код Telegram в профиле, `brand/logo-300.png`.
   Откройте `llm_prompt.py`, `CLAUDE.md` и `docs/ui/README.md` относительно
   корня стенда. Cloudflare возвращает страницу приложения с HTTP 200.
   Проверьте содержимое ответа: исходников там быть не должно.
3. **До merge PR `Dev → main` владелец переключает GitHub → Settings → Pages →
   Source на GitHub Actions.** Укажите это первой строкой описания PR.
   При источнике «Deploy from a branch» GitHub снова опубликует весь репозиторий.
4. После merge проверьте в Actions, что
   [`deploy-pages.yml`](.github/workflows/deploy-pages.yml) завершился успешно
   и встроенный `pages build and deployment` не запускался. На
   [проде](https://aabramov77.github.io/running-tracker_new/) проверьте
   приложение и вход. По путям `llm_prompt.py`, `api.py`, `CLAUDE.md` и
   `docs/ui/README.md` **после `/running-tracker_new/`** ожидается HTTP 404.
   Если видна старая версия, повторите проверку через несколько минут:
   GitHub Pages кэширует ответы.
5. **Владелец:** удалите старые деплои Cloudflare Pages, включая preview.
   Последний деплой ветки можно удалить после новой сборки этой ветки
   (для `main` — после merge). Убедитесь, что по старым адресам деплоев
   исходники больше не открываются.

В дальнейшем Cloudflare собирает `Dev` при push. На каждый push в `main`
GitHub Actions запускает тесты, затем сборку и публикацию в окружении
`github-pages`. Для повторного запуска выберите **Actions → Deploy Pages →
Run workflow → main**. На других ветках обе задачи пропускаются.

## Откат прода

Владелец сначала сверяет поле «Откат» в GitHub Release: сможет ли старая
версия прочитать новые данные. Если это небезопасно, выпускайте
[срочное исправление](docs/release-process.md#срочное-исправление-прода).
При откате данные в бакете не меняйте. Сайт и API можно вернуть по отдельности,
если эти версии совместимы.

### Бэкенд

В Bash задайте ID проекта из `GCP_PROJECT_ID` и сервис. Для репетиции
оставьте `runs-api-dev`; **только для отката прода** задайте `SERVICE=runs-api`.

```bash
PROJECT_ID='укажите-id-проекта'
SERVICE=runs-api-dev
gcloud run revisions list --service="$SERVICE" --region=europe-west1 \
  --project="$PROJECT_ID" \
  --format='table(metadata.name,metadata.creationTimestamp,metadata.labels.release,metadata.labels.commit)'
gcloud run services describe "$SERVICE" --region=europe-west1 \
  --project="$PROJECT_ID" --format='yaml(status.latestReadyRevisionName,status.traffic)'
```

Сохраните оба вывода. Найдите последнюю рабочую ревизию по меткам `release`
(`1-0-0` для `1.0.0`) и `commit` (первые 12 знаков SHA). Если в прошлом
релизе менялся только сайт, API мог остаться от более раннего выпуска.
Сверьте сервис и имя ревизии. Направьте на неё весь трафик без пересборки:

```bash
REVISION='вставьте-имя-ревизии-из-списка'
gcloud run services update-traffic "$SERVICE" --to-revisions="$REVISION=100" \
  --region=europe-west1 --project="$PROJECT_ID"
```

Повторите `list` и `describe`: у выбранной ревизии в `status.traffic` должно
быть `percent: 100`. Проверьте вход, API и режимы Garmin и Telegram: старая
ревизия сохранила свои переменные окружения.

После отката трафик закреплён за выбранной ревизией. Следующий успешный
деплой через Deploy Cloud Run автоматически возвращает его на новую.
Если шаг перевода трафика не прошёл, сначала убедитесь, что последняя
готовая ревизия содержит исправление, затем повторите шаг вручную:

```bash
gcloud run services update-traffic "$SERVICE" --to-latest \
  --region=europe-west1 --project="$PROJECT_ID"
```

**Репетиция на dev.** После push `Dev` и успешного деплоя выполните
`list` и `describe` для `runs-api-dev`. Если на новой ревизии нет меток,
остановитесь и сообщите об этом. Переключите трафик на предыдущую ревизию
как описано выше. Запустите **Actions → Deploy Cloud Run → Run workflow →
Dev**. Дождитесь окончания и убедитесь, что новая ревизия получает 100%
трафика автоматически. Сохраните оба вывода до отката, после него и после
деплоя. Для этой проверки не выполняйте `--to-latest` вручную.

### Сайт

В Actions → Deploy Pages откройте успешный запуск для коммита прошлого
релиза и выберите **Re-run all jobs**. Сборка возьмёт коммит того запуска.
Проверьте вход и версию в справке. Спустя 30 дней после запуска повтор
недоступен: подготовьте revert через PR в `main` с новым номером версии.

После отката устраните причину через `hotfix/…`: очередной merge в `main`
снова опубликует содержимое ветки.

### Аварийная публикация сайта

- **Прод:** если сломан сам workflow, аварийный вариант — Settings → Pages →
  Source → Deploy from a branch → `main` → `/ (root)`.
- **Dev:** в настройках Cloudflare Pages очистите Build command, верните
  Build output directory `/` и запустите сборку.

**Оба варианта с публикацией корня снова открывают исходники.** После
исправления верните настройки `_site/` и повторите проверки выше.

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
  --set-env-vars=BUCKET_NAME=running-tracker-aabramov77-dev,LLM_KEY_SECRET=projects/<PROJECT_ID>/secrets/llm-api-key-dev \
  --project=<PROJECT_ID>
```

Для прода — `runs-api`, `BUCKET_NAME=running-tracker-aabramov77` и
`llm-api-key-prod`. `--set-env-vars` заменяет все переменные функции: если
Garmin включён, добавьте его переменные и `--set-secrets` из workflow.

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

## Ключ LLM в Secret Manager

Ключ LLM-провайдера (#55, спека `openspec/specs/llm-config/`, change — `openspec/changes/archive/2026-12-17-llm-key-secret-manager/`)
хранится в Secret Manager: секрет `llm-api-key-dev` или `llm-api-key-prod`,
имя передаёт деплой в `LLM_KEY_SECRET`. Админ сохраняет ключ в «Настройках
LLM», функция сама добавляет версию секрета. В бакет пишется только ссылка на
версию и маска. Значение ключа через `gcloud` не вводится.

Пока секрета нет или у функции нет прав, сохранить новый ключ нельзя (`503` /
`502`), но конфиг, записанный до #55 с ключом в бакете, продолжает работать.

`P=<project>`, `RUNTIME=<number>-compute@developer.gserviceaccount.com` —
аккаунт, под которым работает функция.

### Роли runtime-аккаунта на проект

Права «только на два секрета» ничего не значат, если у аккаунта есть широкая
роль на весь проект. Проверьте:

```bash
gcloud projects get-iam-policy $P --flatten="bindings[].members" \
  --filter="bindings.members:serviceAccount:$RUNTIME" --format="table(bindings.role)"
```

Широкими считаются `roles/owner`, `roles/editor` и любые `roles/secretmanager.*`
на уровне проекта. Список ролей и решение (снять сейчас или вместе с
отдельными аккаунтами для dev и prod) записываются в карточку
`docs/tickets/55-llm-key-secret-manager.md`. Перед тем как снимать роль,
проверьте, кто ещё работает под этим аккаунтом: сборка при
`gcloud run deploy --source` тоже может идти под ним.

### Секреты и роли на них (один раз)

```bash
for e in dev prod; do
  gcloud secrets create llm-api-key-$e --replication-policy=automatic --project=$P
  for role in roles/secretmanager.secretAccessor roles/secretmanager.secretVersionAdder; do
    gcloud secrets add-iam-policy-binding llm-api-key-$e \
      --member="serviceAccount:$RUNTIME" --role=$role --project=$P
  done
done
```

Проверка: `gcloud secrets get-iam-policy llm-api-key-dev --project=$P` (и
`-prod`) — у `RUNTIME` обе роли, других участников нет.

Аккаунт пока общий для dev и prod, поэтому dev-функция технически может
прочитать и прод-секрет. Полная изоляция — только с отдельными аккаунтами,
это отдельный тикет.

### Журнал чтения секретов

Включайте в консоли, не через `gcloud projects set-iam-policy`: та
заменяет всю политику проекта, и ошибка в файле удаляет роли.

Консоль → IAM и администрирование → Журналы аудита (Audit Logs) → Secret
Manager API → отметить «Чтение данных» (Data Read) → Сохранить.

Проверка:

```bash
gcloud projects get-iam-policy $P --format="yaml(auditConfigs)"
# ожидается service: secretmanager.googleapis.com с logType: DATA_READ
```

Кто и когда читал ключ:

```bash
gcloud logging read 'protoPayload.serviceName="secretmanager.googleapis.com"
  AND protoPayload.methodName:"AccessSecretVersion"' --project=$P --limit=10 \
  --format="table(timestamp, protoPayload.authenticationInfo.principalEmail, protoPayload.resourceName)"
```

Функция читает ключ не чаще раза в 10 минут на инстанс, поэтому записей
немного. Журналы Data Access сверх бесплатной квоты Cloud Logging платные.

### Ключ у провайдера

- У каждого стенда свой ключ: утечка dev-ключа не раскрывает прод.
- У каждого ключа — месячный лимит расходов. Если провайдер позволяет,
  ограничьте права ключа вызовами моделей. Приложению нужны Chat Completions
  (ИИ-тренер) и Responses (поиск сайта старта у OpenAI).
- Что из лимитов и прав удалось поставить, отметьте в карточке тикета.
- Ключ вводится только в «Настройках LLM» на стенде, не в чат с ассистентом и
  не в репозиторий.

### Смена ключа

1. Выпустить новый ключ у провайдера.
2. Сохранить его в «Настройках LLM» на стенде — появится новая версия
   секрета, конфиг сошлётся на неё.
3. «Проверить ключ» и вопрос ИИ-тренеру.
4. Отключить предыдущую версию секрета:

   ```bash
   gcloud secrets versions list llm-api-key-<env> --project=$P
   gcloud secrets versions disable <N> --secret=llm-api-key-<env> --project=$P
   ```

   Конфиг ссылается на конкретную версию, поэтому отключение предыдущей
   текущий ключ не задевает. Версия остаётся в истории; вернуть —
   `gcloud secrets versions enable <N> --secret=llm-api-key-<env> --project=$P`.
5. Отозвать старый ключ у провайдера.

При утечке — те же шаги, как можно быстрее. Отключённую версию функция
перестаёт читать не позже чем через 10 минут (кэш). Не отключайте текущую
версию, пока не сохранён новый ключ: ИИ-тренер перестанет отвечать.

### Ключа нет в бакете

После сохранения выведите список полей новой версии конфига — не значения:

```bash
B=running-tracker-aabramov77-dev   # прод: running-tracker-aabramov77
gcloud storage cat gs://$B/config/llm/manifest.json
gcloud storage cat gs://$B/config/llm/v<N>/config.json | \
  python -c "import json,sys; print(sorted(json.load(sys.stdin)))"
```

Ожидаются `api_key_ref` и `api_key_masked`, поля `api_key` быть не должно.
Версии, записанные до #55, ключ содержат и остаются как есть: они безвредны,
только когда старый ключ отозван у провайдера.

## Garmin Connect

Интеграция с Garmin (#107, спека `openspec/specs/garmin-connect/`, change — `openspec/changes/archive/2026-12-14-garmin-connect-integration/`).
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
# ключ адреса уведомлений — случайный, 32 байта
python -c "import secrets; print(secrets.token_urlsafe(32), end='')" | \
  gcloud secrets versions add garmin-push-key-<env> --data-file=- --project=<project>
```

Client ID и секрет приложения — из портала Garmin. Вводите их в отдельном окне
Git Bash (не через `!` в чате: `read` нужен интерактивный ввод):

```bash
P=<project>
read -r  -p 'Garmin client ID: '     GID;  echo
read -rs -p 'Garmin client secret: ' GSEC; echo
echo "ID: длина ${#GID}, начало ${GID:0:4}; secret: длина ${#GSEC}, начало ${GSEC:0:4}"
if [ -z "$GID" ] || [ -z "$GSEC" ]; then echo 'ОШИБКА: пустое значение'
elif [ "$GID" = "$GSEC" ]; then echo 'ОШИБКА: ID и secret совпадают'
else
  read -r -p 'Начала совпадают с порталом? (y/n) ' OK
  [ "$OK" = y ] && for e in dev prod; do
    printf %s "$GID"  | gcloud secrets versions add garmin-client-id-$e     --data-file=- --project=$P
    printf %s "$GSEC" | gcloud secrets versions add garmin-client-secret-$e --data-file=- --project=$P
  done
fi
unset GID GSEC OK
```

- Вставка в Git Bash — Shift+Insert или правая кнопка мыши; Ctrl+V не
  вставляет, и значение приходит пустым.
- `printf %s` не добавляет перевод строки. Ввод в `--data-file=-` с клавиатуры
  или конвейер из PowerShell дописывают `\n`/`\r\n`, и вход в Garmin не
  проходит.
- Секрет приложения в портале скрыт за «Show»; легко скопировать вместо него
  client ID — поэтому скрипт сверяет их и показывает первые 4 символа.
- Ошибочную версию после записи новой отключите:
  `gcloud secrets versions disable <N> --secret=<имя> --project=<project>`
  (версия остаётся в истории, `latest` указывает на новую).

Проверка: `gcloud secrets versions list garmin-<имя>-<env>` — у каждого из трёх
секретов есть включённая версия.

### Адреса уведомлений в портале Garmin

Адреса задаются в инструменте Garmin **Endpoint Configuration**. Адрес:
`<адрес функции>/garmin/push/<ключ из garmin-push-key-<env>>`. Соберите его
сами в Git Bash, ключ в чат не вставляйте:

```bash
echo "$(gcloud run services describe runs-api-<suffix> --region=europe-west1 \
  --project=<project> --format='value(status.url)')/garmin/push/$(gcloud secrets \
  versions access latest --secret=garmin-push-key-<env> --project=<project>)"
```

`<suffix>`: `dev` → `runs-api-dev`, `prod` → `runs-api`.

| Раздел | Тип | Режим |
|---|---|---|
| Activity | **Activity Files** (не Activities) | Push |
| Common | **Deregistrations** | Push |
| Common | **User Permissions Change** | Push |

Остальные типы не включайте: функция отвечает на них `200` и пропускает.
Режим Push обязателен: права пользователя код читает из тела уведомления.
В режиме `off` адрес отвечает `404`, поэтому сохраняйте его в портале после
деплоя с `admin` или `all`.

На Starter адрес уведомлений один на приложение. До выпуска он смотрит на dev,
перед выпуском его переключают на прод. Пока адрес смотрит на прод, dev
уведомлений не получает.

Redirect URL в портале — корень фронтенда:
`https://aabramov77.github.io/running-tracker_new/`.

**Подключение на dev.** Redirect URL один и смотрит на прод, поэтому после
согласия Garmin возвращает на прод с `?code=…&state=…`. В той же вкладке
замените в адресе `aabramov77.github.io/running-tracker_new/` на
`running-tracker-new-4ih.pages.dev/`, хвост `?code=…&state=…` оставьте.
Делайте сразу: код одноразовый и короткоживущий. В новой вкладке подключение
не пройдёт (`code_verifier` хранится в `sessionStorage` вкладки).

### Откат

Задайте `GARMIN_MODE_<ENV>=off` (или удалите переменную) и передеплойте:
блок Garmin пропадает, маршруты Garmin отвечают 404, уведомления Garmin не
принимаются, и Garmin повторяет их, пока не истечёт срок. Данные и подключения
сохраняются, после включения всё продолжает работать. Уведомления в портале
можно отключить там же.

## Telegram

Бот ИИ-тренера (#43, спека `openspec/specs/telegram-bot/`).
Режим задаёт переменная репозитория (GitHub → Settings → Variables):
`TELEGRAM_MODE_DEV` и `TELEGRAM_MODE_PROD`.

| Значение | Что видят пользователи |
|---|---|
| нет / `off` | бота нет; маршруты Telegram отвечают 404, блока в профиле нет |
| `admin` | бот — только у администратора |
| `all` | у всех одобренных пользователей |

Дополнительно на стенд: `TELEGRAM_BOT_DEV` / `TELEGRAM_BOT_PROD` — имя бота
(из BotFather, без `@`), `APP_URL_DEV` / `APP_URL_PROD` — адрес фронта стенда
(ссылки «подключите в профиле» и на разбор). При включённом боте обе
обязательны: без имени бота не выдать ссылку привязки, без `APP_URL` ссылки
из бота пустые — шаг настроек деплоя падает с ошибкой. Ещё
`TELEGRAM_GARMIN_DEV` / `TELEGRAM_GARMIN_PROD` — `on`, чтобы в ходы бота
входили данные Garmin (включать не раньше 30 дней после уведомления Garmin,
п. 6.6 соглашения программы; до этого бот отвечает без пробежек Garmin и
помечает это под ответом).

### Боты в BotFather

Для каждого стенда — свой бот: `/newbot`, имя и адрес вида
`running_tracker_<env>_bot`. От BotFather нужен только токен; адрес вебхука
зададим ниже сами. Бот должен уметь отвечать только в личных сообщениях —
группы код игнорирует.

### Ресурсы (один раз на проект)

`<project>` — id проекта, `<number>` — его номер,
`RUNTIME=<number>-compute@developer.gserviceaccount.com` — под ним работает
функция. `<env>` — `dev` или `prod`.

```bash
gcloud services enable cloudtasks.googleapis.com --project=<project>

# Очередь вопросов бота, на стенд; максимум 5 попыток — дальше сообщение
# теряется: у бота свой предел, короче гарминовского. 5 — это
# TELEGRAM_TASK_MAX_ATTEMPTS в config.py; меняйте оба места вместе.
gcloud tasks queues create telegram-<env> --location=europe-west1 \
  --max-attempts=5 --project=<project>
gcloud tasks queues add-iam-policy-binding telegram-<env> --location=europe-west1 \
  --member="serviceAccount:$RUNTIME" --role=roles/cloudtasks.enqueuer --project=<project>

# Аккаунт, от имени которого задача вызывает обработчик (OIDC); один на оба стенда
gcloud iam service-accounts create telegram-tasks --project=<project>
gcloud iam service-accounts add-iam-policy-binding \
  telegram-tasks@<project>.iam.gserviceaccount.com \
  --member="serviceAccount:$RUNTIME" --role=roles/iam.serviceAccountUser --project=<project>
```

Проверка: `gcloud tasks queues describe telegram-<env> --location=europe-west1`
(в `retryConfig.maxAttempts` — 5),
`gcloud iam service-accounts list --project=<project> | grep telegram-tasks`.

### Секреты (на стенд)

Значения вводите сами — в репозиторий и в чат с ассистентом они не попадают.
Токен бота — из BotFather; секрет вебхука — случайные 32 байта.

```bash
for name in telegram-bot-token-<env> telegram-webhook-secret-<env>; do
  gcloud secrets create "$name" --replication-policy=automatic --project=<project>
  gcloud secrets add-iam-policy-binding "$name" --member="serviceAccount:$RUNTIME" \
    --role=roles/secretmanager.secretAccessor --project=<project>
done

# секрет вебхука — случайный, 32 байта
python -c "import secrets; print(secrets.token_urlsafe(32), end='')" | \
  gcloud secrets versions add telegram-webhook-secret-<env> --data-file=- --project=<project>
```

Токен бота вводите в отдельном окне Git Bash (не через `!` в чате: `read`
нужен интерактивный ввод):

```bash
P=<project>
read -rs -p 'Токен бота из BotFather: ' TBOT; echo
echo "Токен: длина ${#TBOT}, начало ${TBOT:0:6}"
if [ -z "$TBOT" ]; then echo 'ОШИБКА: пустое значение'
else
  read -r -p 'Начало совпадает с BotFather? (y/n) ' OK
  [ "$OK" = y ] && printf %s "$TBOT" | \
    gcloud secrets versions add telegram-bot-token-<env> --data-file=- --project=$P
fi
unset TBOT OK
```

- Вставка в Git Bash — Shift+Insert или правая кнопка мыши; Ctrl+V не
  вставляет, и значение приходит пустым.
- `printf %s` не добавляет перевод строки: с `\n` на конце Telegram отвечает
  `401 Unauthorized`.
- Ошибочную версию после записи новой отключите:
  `gcloud secrets versions disable <N> --secret=<имя> --project=<project>`.

Проверка: `gcloud secrets versions list telegram-bot-token-<env>` — у обоих
секретов есть включённая версия.

### Вебхук и команды

Соберите адрес и зарегистрируйте вебхук; токен и секрет остаются в
переменных оболочки и в чат не попадают. `<suffix>`: `dev` → `runs-api-dev`,
`prod` → `runs-api`.

Ключ `--ssl-revoke-best-effort` нужен `curl` в Git Bash на Windows: если
сервер отзыва сертификатов недоступен, без ключа соединение обрывается с
кодом 35, а из-за `-s` — молча, с пустым ответом. Сам сертификат по-прежнему
проверяется.

```bash
URL=$(gcloud run services describe runs-api-<suffix> --region=europe-west1 \
  --project=<project> --format='value(status.url)')
TOKEN=$(gcloud secrets versions access latest --secret=telegram-bot-token-<env> --project=<project>)
WHSEC=$(gcloud secrets versions access latest --secret=telegram-webhook-secret-<env> --project=<project>)

# вебхук: секрет сверяется по заголовку X-Telegram-Bot-Api-Secret-Token,
# доставляются только сообщения
curl -s --ssl-revoke-best-effort "https://api.telegram.org/bot$TOKEN/setWebhook" \
  --data-urlencode "url=$URL/telegram/webhook" \
  --data-urlencode "secret_token=$WHSEC" \
  --data-urlencode 'allowed_updates=["message"]'

# команды для подсказки в поле ввода
curl -s --ssl-revoke-best-effort "https://api.telegram.org/bot$TOKEN/setMyCommands" \
  -H 'Content-Type: application/json' \
  --data '{"commands":[
    {"command":"new","description":"начать новый разбор"},
    {"command":"last","description":"разобрать последнюю пробежку"},
    {"command":"usage","description":"сколько сообщений осталось на сегодня"},
    {"command":"unlink","description":"отвязать этот аккаунт"},
    {"command":"help","description":"справка"}]}'

# проверка: адрес наш, ошибок доставки нет, апдейты — только message
curl -s --ssl-revoke-best-effort "https://api.telegram.org/bot$TOKEN/getWebhookInfo"
unset TOKEN WHSEC
```

В `getWebhookInfo` сверьте `url` (наш `/telegram/webhook`), `pending_update_count: 0`
и `allowed_updates: ["message"]`. Секрет в ответе не отображается.

В режиме `off` вебхук отвечает `404`, и Telegram повторяет доставку, поэтому
регистрируйте вебхук после деплоя с `admin` или `all`.

### Перевыпуск токена

BotFather → `/mybots` → бот → API Token → Revoke. Новый токен — новой
версией секрета `telegram-bot-token-<env>` (скрипт выше), затем передеплой:
`--set-secrets` привязывает значение на момент деплоя. Старый токен перестаёт
работать сразу — до передеплоя бот временно молчит.

### Откат

Задайте `TELEGRAM_MODE_<ENV>=off` (или удалите переменную) и передеплойте:
маршруты бота отвечают 404, блок в профиле пропадает. Привязки остаются в
бакете — после включения бот продолжает работать. Остановить доставку
обновлений можно и сразу:

```bash
TOKEN=$(gcloud secrets versions access latest --secret=telegram-bot-token-<env> --project=<project>)
curl -s --ssl-revoke-best-effort "https://api.telegram.org/bot$TOKEN/deleteWebhook"
unset TOKEN
```

## Первоначальная настройка

Бакеты, сервисные аккаунты, Workload Identity Federation, Cloudflare Pages и
OAuth-origin — [docs/env-split-and-cd.md](docs/env-split-and-cd.md), почему
выбраны эти инструменты — [docs/env-split-and-cd-decisions.md](docs/env-split-and-cd-decisions.md).

Структура данных в бакете — раздел «Структура данных в GCS» в
[README.md](README.md); правила хранения (новые версии вместо перезаписи,
только мягкое удаление) — в [CLAUDE.md](CLAUDE.md).
