# Tasks

## 1. Инфраструктура GCP

- [ ] 1.1 Включить недостающие API: `cloudscheduler`, `secretmanager`, `billingbudgets` (BigQuery, Dataform, Cloud Run, Cloud Build, Artifact Registry, Logging, Monitoring уже включены); проверка — `gcloud services list --enabled` показывает все
- [ ] 1.2 Создать датасеты `analytics_raw`, `analytics_core`, `analytics_marts` и их `_dev`-пары в регионе `EU` (как бакеты); проверка — `bq ls` показывает шесть датасетов с location `EU`
- [ ] 1.3 Создать учётные записи `analytics-loader`, `analytics-dataform`, `analytics-scheduler`; проверка — `gcloud iam service-accounts list` показывает три
- [ ] 1.4 Выдать `analytics-loader` чтение бакетов с условием на префикс `users/`, `dataEditor` на `analytics_raw*`, `jobUser` на проект (design.md, решение 9); проверка — от её имени (`--impersonate-service-account`) `gcloud storage ls gs://<бакет>/users/` работает, а `gcloud storage cat gs://<бакет>/config/llm/manifest.json` и запись любого объекта получают отказ
- [ ] 1.5 Выдать `analytics-dataform` роли на датасеты и `jobUser`; проверка — `bq show --format=prettyjson` по датасетам показывает роли
- [ ] 1.6 Бюджет проекта с уведомлением на 5 $ и каналом email; проверка — бюджет виден в Billing
- [ ] 1.7 Описать шаги 1.1–1.6 командами в `analytics/README.md`; проверка — команды в файле совпадают с выполненными

## 2. Правила путей

- [ ] 2.1 `analytics/loader/rules.py`: явно запрещённые пути, таблица правил белого списка (домен, `sub`, идентификатор, версия), разбор пути без клиентов Google; проверка — модуль импортируется в корневых тестах без `google-cloud-bigquery`
- [ ] 2.2 `tests/test_analytics_loader.py`: все `p_*` из `gcs_store.py` и `starts_store.py` дают путь, который либо подходит под правило, либо явно запрещён; `config/llm/…`, `activity.fit`, `tmp/…`, `runs.json`, `races.json`, `derived/…` не загружаются; путь под `users/` вне правил — «неизвестный»; проверка — `python -m pytest tests/test_analytics_loader.py -q` зелёный

## 3. Загрузчик сырого слоя

- [ ] 3.1 Схемы таблиц `gcs_objects` (секционирование по дате загрузки, кластеризация `domain`, `sub`) и `load_runs`, создание при первом запуске; проверка — тест на заглушке BigQuery видит ожидаемые поля
- [ ] 3.2 Список объектов, разница с загруженными парами `(object_path, generation)`, скачивание только новых, порции до ~50 МБ, задания загрузки; проверка — тесты на поддельном бакете: повторный запуск не добавляет строк, после сбоя посередине каждый объект загружен ровно один раз, новое поколение реестра даёт новую строку
- [ ] 3.3 Журнал загрузки: время, статус, счётчики, неизвестные пути (до 20 примеров), битый JSON с путём и поколением; проверка — тесты: битый объект не прерывает загрузку и попадает в журнал, сбой записывается статусом «сбой»
- [ ] 3.4 Окружение из переменных задания (бакет, суффикс датасетов, release-конфигурация Dataform); проверка — тест: dev-параметры пишут только в датасеты `_dev`
- [ ] 3.5 Запуск сборки Dataform после успешной загрузки и только после неё; проверка — тест: при сбое загрузки вызова сборки нет
- [ ] 3.6 Раздел «Загрузчик» в `analytics/README.md`: что берёт, что нет, как запустить вручную, как читать журнал; проверка — ручной запуск по README на dev (после группы 5) проходит

## 4. Дни плана

- [ ] 4.1 `analytics/loader/plan_days.py`: для текущей версии каждого плана — даты дней, вид, километры, точность через `compliance.py`; начало плана как в `storage.plan_dating_start`; снимок в `analytics_raw.plan_days` с `load_id`; проверка — тест на фикстурах: запланированные км и тренировки по неделям совпадают с `compliance.plan_compliance`, включая день «ОФП» без километров

## 5. Деплой загрузчика

- [ ] 5.1 `.gcloudignore`: исключить `analytics/`; `tests/test_deploy_files.py` проверяет исключение; `deploy-cloudrun.yml`: `'!analytics/**'` в фильтре путей; проверка — `gcloud meta list-files-for-upload .` без `analytics/`, pytest зелёный
- [ ] 5.2 `.github/workflows/deploy-analytics.yml`: pytest → копирование `compliance.py`/`domain.py` → `gcloud run jobs deploy` (`Dev` → `analytics-loader-dev`, `main` → `analytics-loader`), Python 3.11; проверка — push в `Dev` создаёт задание `analytics-loader-dev`
- [ ] 5.3 Ручной запуск `analytics-loader-dev` дважды; проверка — в `analytics_raw_dev.load_runs` два успешных запуска, второй с нулём загруженных, `config/llm` в `gcs_objects` отсутствует (`SELECT COUNT(*) … WHERE object_path LIKE 'config/%'` = 0)

## 6. Модель core (Dataform)

- [ ] 6.1 `analytics/dataform/`: `workflow_settings.yaml` (location `EU`), объявления источников; проверка — `dataform compile` локально без ошибок
- [ ] 6.2 Репозиторий Dataform в `europe-west1`, подключённый к GitHub (fine-grained токен только на чтение этого репозитория — в Secret Manager; агенту Dataform `secretAccessor` на секрет и `serviceAccountTokenCreator` на `analytics-dataform`), release-конфигурации `main` и `Dev` (`_dev`) с исполнением от `analytics-dataform`; `analytics-loader` — `dataform.editor` на репозиторий и `serviceAccountUser` на `analytics-dataform`; проверка — release-конфигурация `Dev` компилируется в консоли Dataform
- [ ] 6.3 Зафиксированные версии (цепочка от манифеста по `supersedes_version`) и интервалы действия для пробежек, стартов, недель плана, профиля; представления `*_current`; проверка — на dev: пробежка, поправленная дважды, даёт три строки с непрерывными интервалами; скрытая пробежка есть в версиях со статусом `DELETED` и нет в `run_current`
- [ ] 6.4 `dim_user` (псевдоним `user_key`), `dim_date`, `dim_plan`; проверка — ни в одной таблице, кроме `dim_user`, нет столбцов `sub`, `email`, `name` (запрос к `INFORMATION_SCHEMA.COLUMNS`)
- [ ] 6.5 `fact_run_lap`, `fact_run_sample` (пустые значения — NULL), `fact_user_event`, `fact_ai_message`, `fact_coach_message`, `fact_start_site` — без текстов, только длины и признаки; проверка — `INFORMATION_SCHEMA.COLUMNS` не содержит столбцов с текстом заметок, сообщений, реплик и памяти
- [ ] 6.6 `fact_activity`: автор, владелец, время, тип действия; день по Europe/Moscow; проверка — на dev правка плана тренером даёт строку с автором-тренером и владельцем-спортсменом
- [ ] 6.7 Проверки Dataform: уникальность ключей версий, не больше одной текущей версии, ссылки на `dim_user`; проверка — все проверки проходят на dev
- [ ] 6.8 Раздел «Модель» в `analytics/README.md`: таблицы, ключи, как пересобрать с нуля; проверка — пересборка с нуля на dev даёт те же числа строк

## 7. Витрины

- [ ] 7.1 `mart_user_activity_daily`, `mart_retention_weekly`, `mart_feature_usage`; проверка — на dev числа активных за день совпадают с ручным подсчётом по `fact_activity`
- [ ] 7.2 `mart_training_weekly` с минутами по зонам по версии профиля на дату пробежки; проверка — недельный объём пользователя на dev совпадает с суммой его текущих пробежек
- [ ] 7.3 `mart_plan_compliance`; проверка — на dev недели совпадают со сводкой выполнения плана в приложении (`GET /plans/{id}/compliance`)
- [ ] 7.4 Справочник `llm_prices` и `mart_llm_usage_daily` (неизвестная модель — стоимость NULL); `mart_freshness`; проверка — на dev токены за день совпадают с суммой по `fact_ai_message`, свежесть равна времени последнего успешного запуска

## 8. Уведомления о сбоях

- [ ] 8.1 Политики Cloud Monitoring по логам: сбой выполнения задания загрузчика, неуспешная сборка Dataform; канал email; проверка — запуск `analytics-loader-dev` с заведомо неверным параметром присылает письмо

## 9. Выкатка на прод

- [ ] 9.1 PR `Dev → main` с `Refs #105` (пользователь мержит); проверка — задание `analytics-loader` создано, release-конфигурация `main` компилируется
- [ ] 9.2 Первая полная загрузка прода вручную; проверка — `load_runs` успешный, неизвестных путей нет или они разобраны
- [ ] 9.3 Сверка: число текущих неудалённых пробежек и стартов по пользователям в модели против `runs.json`/`races.json` (чтение через `gcloud storage cat`); при расхождении — `POST /admin/migrate-history` и повторная загрузка; проверка — числа совпадают
- [ ] 9.4 Выдать `analytics-scheduler` роль `run.invoker` на задание `analytics-loader` и создать задание Cloud Scheduler (`europe-west1`, 03:00 Europe/Moscow) от её имени; проверка — `gcloud scheduler jobs run` запускает загрузку вручную, а — следующим утром в `load_runs` ночной успешный запуск и успешная сборка Dataform

## 10. Отчёты Looker Studio

- [ ] 10.1 Отчёт «Активность пользователей» на прод-витринах, с определением активности и временем последней загрузки в шапке; проверка — открывается без ошибок, воронка и когорты заполнены
- [ ] 10.2 Отчёт «Тренировки» с фильтрами по пользователю и периоду; проверка — фильтр по одному пользователю меняет все графики
- [ ] 10.3 Отчёт «ИИ»: ответы, токены, стоимость по дням и моделям, неизвестная стоимость отдельно, доля применённых предложений; проверка — сумма токенов за месяц совпадает с запросом к `fact_ai_message`
- [ ] 10.4 Доступ: отчёты не расшарены, источники с учётными данными владельца; проверка — другой аккаунт Google получает отказ по ссылке
- [ ] 10.5 Ссылки на отчёты и описание показателей — в `analytics/README.md`; проверка — ссылки в файле открываются

## Workflow follow-up

- Обновить карточку `docs/tickets/105-analytics-platform.md`: ссылки на PR, статус.
- `/opsx:archive analytics-platform` после проверки отчётов; требования переедут в `openspec/specs/analytics-*`.
- Финальный PR `Dev → main` с архивом change и `Closes #105`.
