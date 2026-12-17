# Tasks

## 1. Клиент Secret Manager

- [x] 1.1 Создать `gcp_rest.py`: перенести туда `_google_access_token` из `garmin_client.py` как `google_access_token`, в `garmin_client.py` оставить импорт под прежним именем; проверка — `python -m pytest tests/test_garmin.py` зелёный.
- [x] 1.2 В `gcp_rest.py` — класс `SecretManager` (`add_version(secret, data)` → полное имя версии, `access(version_name)` → строка) по REST через `httpx`, `SecretError(status)` без тела ответа, кэш `access` по имени версии на 10 минут под замком; тесты в новом `tests/test_gcp_rest.py` с подменённым `http`: форма запросов (URL, base64 payload, заголовок авторизации), ошибка HTTP → `SecretError` без текста ответа, повторный `access` в пределах срока не ходит в сеть, после срока — ходит.
- [x] 1.3 `config.py`: `LLM_KEY_SECRET` из окружения (пусто по умолчанию) с комментарием про формат `projects/<project>/secrets/llm-api-key-<env>`; проверка — импорт модуля в тестах проходит.
- [ ] 1.4 `gcp_rest.py`: `add_version` не кладёт записанное значение в кэш (design, решение 6) — первое `access` после сохранения идёт в Secret Manager; тест в `tests/test_gcp_rest.py`: после `add_version` вызов `access` той же версии делает запрос; проверка — тест зелёный, на dev «Проверить ключ» сразу после сохранения даёт запись `AccessSecretVersion` в журнале.

## 2. Фейковый Secret Manager в тестах

- [x] 2.1 В `tests/conftest.py` — `FakeSecretManager` (версии в словаре, `add_version` выдаёт `…/versions/N` по порядку, `access` неизвестной версии → `SecretError(404)`, флаг «сломан» для сценариев сбоя) и autouse-фикстура, которая подставляет его в слой конфига LLM и задаёт `LLM_KEY_SECRET`; проверка — весь `python -m pytest` без других правок проходит так же, как до изменения (тесты, вызывающие `write_llm_config_version`, идут через фейк).

## 3. Запись и чтение конфига LLM

- [x] 3.1 `storage.py`: `write_llm_config_version` — пустой `LLM_KEY_SECRET` → `LLMSecretNotConfigured`; `add_version` один раз до `commit_version`, сбой → `LLMSecretFailed` без версии конфига; в объект версии — `api_key_ref` и `api_key_masked`, без `api_key`. Обновить `test_llm_config_versioning` в `tests/test_storage.py`: в объекте версии нет поля `api_key` и нет значения ключа ни в одном объекте фейкового бакета; в фейковом Secret Manager — ключ; вторая версия ссылается на вторую версию секрета, первая — на первую.
- [x] 3.2 `storage.py`: переименовать `read_llm_config_full` → `read_llm_config` (все вызовы в `api.py` и тестах), добавить `llm_configured(cfg)`, `llm_key_mask(cfg)`, `llm_api_key(cfg)` (прежний конфиг — `api_key` из него, новый — `access(api_key_ref)`); тесты в `tests/test_storage.py` на конфиг старого формата (записан в фейковый бакет напрямую, с `api_key`) и нового: маска, «настроен», ключ.
- [x] 3.3 `tests/test_write_preconditions.py`: гонка двух сохранений по-прежнему даёт одну текущую версию, и `add_version` вызывается ровно один раз на каждое сохранение (повтор `claim` секрет не пишет); проверка — тест зелёный.

## 4. Маршруты и вызовы модели

- [x] 4.1 `api.py`: `h_llm_config_post` — `LLMSecretNotConfigured` → `503 {"error": "llm_secret_not_configured"}`, `LLMSecretFailed` → `502 {"error": "llm_secret_failed"}`; `h_llm_config_get` — маска через `llm_key_mask`, к секрету не обращается. Тесты в `tests/test_routes.py`/`tests/test_security.py`: оба кода ошибки и отсутствие новой версии конфига; `GET` при «сломанном» фейке отдаёт маску; ключ с пробелами по краям сохраняется в секрет обрезанным (поправить существующий тест, читавший `cfg["api_key"]`).
- [x] 4.2 `api.py`: `_ask_llm` и `h_llm_config_test` берут ключ через `llm_api_key(cfg)` внутри своего `try`, `search_start_site` (`starts_store.py`) — тоже через `llm_api_key(cfg)`; проверки `cfg.get("api_key")` в `h_ai_*` и `start_search_available` (`starts_store.py`) — через `llm_configured`. Тесты: ИИ-тренер вызывает модель с ключом из фейкового секрета; ключ недоступен → ход `502 llm_failed`, «Проверить ключ» → `200 ok: false` без ключа в тексте; конфиг старого формата — ИИ-тренер и проверка работают с его `api_key`; поиск сайта старта доступен при конфиге нового формата и уходит к OpenAI с ключом из фейкового секрета.
- [x] 4.3 Полный прогон `python -m pytest` зелёный (с поправкой на известный флаки `test_ai_dialog_memory.py`); `grep` по коду — нигде не осталось чтения `cfg["api_key"]` мимо `llm_api_key`.

## 5. Деплой и документация

- [x] 5.1 `.github/workflows/deploy-cloudrun.yml`: добавить `LLM_KEY_SECRET=projects/${{ vars.GCP_PROJECT_ID }}/secrets/llm-api-key-<env>` в `--set-env-vars` для обоих стендов; проверка — YAML читается (`python -c "import yaml…"` или просмотр диффа), строка `--set-env-vars` собирается и с выключенным, и с включённым Garmin.
- [x] 5.2 `DEPLOY.md`: раздел «Ключ LLM в Secret Manager» — создание `llm-api-key-<env>`, роли `secretAccessor` и `secretVersionAdder` на секрет для `RUNTIME`, проверка (`gcloud secrets get-iam-policy`), как убедиться, что в новой версии конфига нет поля `api_key` (вывести список полей, не значения), оговорка про общий runtime-аккаунт; проверка — команды сверены с разделом Garmin и документацией `gcloud secrets`.
- [x] 5.3 `DEPLOY.md`, тот же раздел — меры владельца (design, решения 7–8): (а) отдельный ключ у провайдера на стенд, с месячным лимитом расходов и минимальными правами, где провайдер это позволяет; (б) проверка ролей `RUNTIME` на уровне проекта (`gcloud projects get-iam-policy … --flatten=bindings[].members --filter=…`) и какие роли считаются широкими; (в) включение аудита `DATA_READ` для Secret Manager через консоль, проверка `gcloud projects get-iam-policy --format="yaml(auditConfigs)"` и фильтр Cloud Logging для чтений секрета; (г) порядок смены ключа: новый ключ → сохранить → «Проверить ключ» → `gcloud secrets versions disable <N>` для предыдущей версии → отозвать старый у провайдера, и как включить версию обратно; проверка — команды сверены с документацией `gcloud`, в разделе нет `set-iam-policy`.
- [x] 5.4 `README.md`: строка `config/llm/…` — «конфиг LLM без ключа; ключ — в Secret Manager»; проверка — просмотр диффа.
- [x] 5.5 Карточка `docs/tickets/55-llm-key-secret-manager.md` со ссылками на issue и change, статус, место под результаты задач 6.1 и 6.5; ссылку на карточку пользователь вставляет в issue сам.

## 6. Проверка на стендах (вместе с владельцем)

- [x] 6.1 Владелец проверил роли runtime-аккаунта на уровне проекта (`DEPLOY.md`); проверка — список ролей записан в карточку; если там `roles/editor`, `roles/owner` или `roles/secretmanager.*`, в карточке записано решение владельца: снять сейчас или в тикете отдельных аккаунтов.
- [x] 6.2 Владелец создал секреты и выдал роли (`DEPLOY.md`); проверка — `gcloud secrets get-iam-policy llm-api-key-dev` (и `-prod`) показывает обе роли у runtime-аккаунта и больше никого.
- [x] 6.3 Владелец включил аудит `DATA_READ` для Secret Manager через консоль; проверка — `gcloud projects get-iam-policy <project> --format="yaml(auditConfigs)"` показывает `secretmanager.googleapis.com` с `DATA_READ`.
- [x] 6.4 Push в `Dev`, деплой dev; до пересохранения ИИ-тренер и «Проверить ключ» работают на прежнем конфиге; проверка — время ревизии `runs-api-dev` и ответ «Проверить ключ».
- [x] 6.5 Владелец выпустил у провайдера отдельный dev-ключ с лимитом расходов (и минимальными правами, если провайдер позволяет) и сохранил его на dev; «Проверить ключ» и вопрос ИИ-тренеру работают; проверка — в новом `config/llm/v{N}/config.json` dev-бакета нет поля `api_key` (список полей через `gcloud storage cat … | python -c "…keys()"`), в Cloud Logging есть запись `AccessSecretVersion` от runtime-аккаунта по `llm-api-key-dev`; что из лимитов и прав удалось поставить — в карточке.
- [x] 6.6 Проверка порядка смены ключа на dev: владелец сохраняет тот же dev-ключ ещё раз (секрет получает следующую версию, конфиг ссылается на неё), отключает предыдущую версию `gcloud secrets versions disable <N> --secret=llm-api-key-dev`; проверка — «Проверить ключ» и ИИ-тренер работают, `gcloud secrets versions list llm-api-key-dev` показывает предыдущую версию `DISABLED`.

## Workflow follow-up

- Archive change (`/opsx:archive`) после проверки на dev, затем PR `Dev → main` с `Closes #55`.
- После деплоя прода владелец выпускает отдельный прод-ключ с лимитом и сохраняет его на проде; повтор проверки 6.5 для прод-бакета и `llm-api-key-prod`.
- Владелец отзывает прежний общий ключ у провайдера, когда оба стенда работают на новых; отметка в карточке. Отключать в Secret Manager нечего: прежний ключ туда не попадал.
