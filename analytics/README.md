# Аналитика (#105)

Ежедневная копия данных приложения в BigQuery и отчёты Looker Studio для
админа. Что и зачем — в OpenSpec change
[`openspec/changes/analytics-platform/`](../openspec/changes/analytics-platform/):
требования в `specs/`, решения в `design.md`, порядок работ в `tasks.md`.

```
GCS (прод-бакет) ── Cloud Scheduler, 03:00 МСК ──▶ Cloud Run Job analytics-loader
                                                     1. загрузка → analytics_raw
                                                     2. dbt build → analytics_core, analytics_marts
                                                                      │
                                                     Looker Studio ◀──┘
```

## Настройка GCP

Настройка делается один раз. Порядок важен: шаги 1–5 — до первого деплоя
задания, 6–8 — после него. Ни одна команда здесь ничего не удаляет.

Что уже было в проекте на 2026-12-09 и не требует действий: бакеты в
мультирегионе `EU` с uniform bucket-level access; включены API BigQuery,
Cloud Run, Cloud Build, Artifact Registry, Logging, Monitoring; у
CI-учётной записи (`vars.GCP_SA_EMAIL`) есть `run.admin` и
`iam.serviceAccountUser` — этого хватает для деплоя задания.

### 0. Перед началом

Нужны `gcloud` и `bq` (входят в Google Cloud SDK), вход под владельцем
проекта. Команды — для bash (на Windows — Git Bash). Если `gcloud` падает на
системном Python, укажите встроенный:
`export CLOUDSDK_PYTHON="<путь к SDK>/platform/bundledpython/python.exe"`.

```bash
PROJECT=<PROJECT_ID>            # как vars.GCP_PROJECT_ID в GitHub
ADMIN_EMAIL=<почта админа>
REGION=europe-west1
BQ_LOCATION=EU                  # как у бакетов
PROD_BUCKET=running-tracker-aabramov77
DEV_BUCKET=running-tracker-aabramov77-dev
LOADER="analytics-loader@${PROJECT}.iam.gserviceaccount.com"
SCHEDULER="analytics-scheduler@${PROJECT}.iam.gserviceaccount.com"

gcloud config set project "$PROJECT"
```

### 1. API

```bash
gcloud services enable cloudscheduler.googleapis.com billingbudgets.googleapis.com
```

Проверка: `gcloud services list --enabled | grep -E "cloudscheduler|billingbudgets"`
показывает оба.

### 2. Датасеты BigQuery

Шесть датасетов: три слоя для прода и три с суффиксом `_dev`.

```bash
for env in "" _dev; do
  for layer in raw core marts; do
    bq --location="$BQ_LOCATION" mk --dataset \
      --description="Running Tracker analytics, ${layer}${env} (#105)" \
      "${PROJECT}:analytics_${layer}${env}"
  done
done
```

Проверка: `bq ls --project_id="$PROJECT"` показывает шесть `analytics_*`;
`bq show --format=prettyjson "${PROJECT}:analytics_raw" | grep location` —
`"EU"`.

Доступ к датасетам по умолчанию — у ролей проекта (владелец, редакторы,
читатели). Сейчас из людей это только владелец; не выдавайте никому
`roles/viewer` или `roles/editor` на проект — вместе с ними откроются и
данные аналитики.

### 3. Учётные записи

```bash
gcloud iam service-accounts create analytics-loader \
  --display-name="Analytics: загрузка и dbt (#105)"
gcloud iam service-accounts create analytics-scheduler \
  --display-name="Analytics: ночной запуск (#105)"
```

Проверка: `gcloud iam service-accounts list | grep analytics-` — две записи.

### 4. Права `analytics-loader`

**4.1. Чтение бакетов — только `users/`.** Условие IAM закрывает остальное,
в том числе `config/llm/` с ключом API. Первая половина условия — чтение
объектов под `users/`, вторая — их список.

```bash
TMP=$(mktemp -d)
for B in "$PROD_BUCKET" "$DEV_BUCKET"; do
  cat > "$TMP/cond-$B.yaml" <<EOF
title: analytics-users-only
description: analytics-loader reads only users/ (#105)
expression: >-
  resource.name.startsWith("projects/_/buckets/$B/objects/users/") ||
  api.getAttribute("storage.googleapis.com/objectListPrefix", "").startsWith("users/")
EOF
  gcloud storage buckets add-iam-policy-binding "gs://$B" \
    --member="serviceAccount:$LOADER" \
    --role=roles/storage.objectViewer \
    --condition-from-file="$TMP/cond-$B.yaml"
done
```

**4.2. Запись в датасеты.** Загрузка пишет в `analytics_raw*`, dbt — в
`analytics_core*` и `analytics_marts*`; это один процесс, поэтому права на
все шесть.

```bash
for env in "" _dev; do
  for layer in raw core marts; do
    bq query --nouse_legacy_sql --location="$BQ_LOCATION" \
      "GRANT \`roles/bigquery.dataEditor\` ON SCHEMA \`${PROJECT}.analytics_${layer}${env}\` TO \"serviceAccount:${LOADER}\""
  done
done
```

**4.3. Запуск запросов в проекте.**

```bash
gcloud projects add-iam-policy-binding "$PROJECT" \
  --member="serviceAccount:$LOADER" --role=roles/bigquery.jobUser --condition=None
```

**4.4. Проверка.** Чтобы действовать от имени `analytics-loader`, себе нужна
роль `serviceAccountTokenCreator` на эту учётную запись. Права IAM
применяются за минуту-две.

```bash
gcloud iam service-accounts add-iam-policy-binding "$LOADER" \
  --member="user:$ADMIN_EMAIL" --role=roles/iam.serviceAccountTokenCreator

AS="--impersonate-service-account=$LOADER"

# 1) список users/ — работает
gcloud storage ls "gs://$PROD_BUCKET/users/" $AS | head -3

# 2) конфиг LLM — отказ 403
gcloud storage cat "gs://$PROD_BUCKET/config/llm/manifest.json" $AS

# 3) корень бакета — отказ 403
gcloud storage ls "gs://$PROD_BUCKET/" $AS

# 4) запись — отказ 403 (пробуем в tmp/ dev-бакета: если вдруг пройдёт,
#    это временный объект, а не бизнес-данные)
echo probe | gcloud storage cp - "gs://$DEV_BUCKET/tmp/analytics-probe.txt" $AS

# 5) права на датасеты
bq show --format=prettyjson "${PROJECT}:analytics_raw" | grep -B2 -A2 analytics-loader
```

Если 2, 3 или 4 прошли — остановитесь и проверьте шаг 4.1: задание с такими
правами разворачивать нельзя.

### 5. Бюджет

Уведомления о бюджете приходят администраторам платёжного аккаунта. Сумма —
в валюте платёжного аккаунта: если он не в долларах, замените `5USD`.

```bash
BILLING=$(gcloud billing projects describe "$PROJECT" \
  --format='value(billingAccountName)' | sed 's#billingAccounts/##')

gcloud billing budgets create --billing-account="$BILLING" \
  --display-name="running-tracker: 5 USD" --budget-amount=5USD \
  --filter-projects="projects/$PROJECT" \
  --threshold-rule=percent=0.5 --threshold-rule=percent=0.9 \
  --threshold-rule=percent=1.0
```

Проверка: `gcloud billing budgets list --billing-account="$BILLING"`.

### 6. После первого деплоя: ручной запуск на dev

Задания `analytics-loader-dev` (из ветки `Dev`) и `analytics-loader` (из
`main`) создаёт CI — workflow `deploy-analytics.yml`. Вручную их не
создавайте.

```bash
gcloud run jobs describe analytics-loader-dev --region="$REGION" \
  --format="value(spec.template.spec.template.spec.serviceAccountName)"   # → analytics-loader@…
gcloud run jobs execute analytics-loader-dev --region="$REGION" --wait
bq query --nouse_legacy_sql --location="$BQ_LOCATION" \
  "SELECT * FROM \`${PROJECT}.analytics_raw_dev.load_runs\` ORDER BY started_at DESC LIMIT 3"
```

### 7. Уведомления о сбоях

Письмо, если выполнение `analytics-loader` или `analytics-loader-dev`
упало — на загрузке или на сборке dbt.

```bash
CHANNEL=$(gcloud beta monitoring channels create \
  --display-name="Admin email (analytics)" --type=email \
  --channel-labels=email_address="$ADMIN_EMAIL" --format='value(name)')

cat > "$TMP/alert.json" <<EOF
{
  "displayName": "analytics-loader: выполнение упало",
  "combiner": "OR",
  "conditions": [{
    "displayName": "ошибка в логах задания",
    "conditionMatchedLog": {
      "filter": "resource.type=\"cloud_run_job\" AND resource.labels.job_name=~\"^analytics-loader\" AND severity>=ERROR"
    }
  }],
  "alertStrategy": {"notificationRateLimit": {"period": "3600s"}, "autoClose": "86400s"},
  "notificationChannels": ["$CHANNEL"]
}
EOF
gcloud alpha monitoring policies create --policy-from-file="$TMP/alert.json"
```

Загрузчик пишет в лог с уровнем `ERROR` только сбой запуска; пропущенные и
битые объекты — `WARNING`, чтобы не будить письмом.

Проверка: запустить `analytics-loader-dev` с заведомо неверным параметром
(`gcloud run jobs execute analytics-loader-dev --region="$REGION"
--update-env-vars=ANALYTICS_ENV=broken`) — письмо приходит в течение
нескольких минут.

### 8. Ночной запуск (только прод, после проверки на проде)

```bash
gcloud run jobs add-iam-policy-binding analytics-loader --region="$REGION" \
  --member="serviceAccount:$SCHEDULER" --role=roles/run.invoker

gcloud scheduler jobs create http analytics-loader-nightly \
  --location="$REGION" --schedule="0 3 * * *" --time-zone="Europe/Moscow" \
  --http-method=POST \
  --uri="https://run.googleapis.com/v2/projects/${PROJECT}/locations/${REGION}/jobs/analytics-loader:run" \
  --oauth-service-account-email="$SCHEDULER"
```

Проверка: `gcloud scheduler jobs run analytics-loader-nightly --location="$REGION"`
запускает выполнение (`gcloud run jobs executions list --job=analytics-loader
--region="$REGION"`). Остановить ночной запуск —
`gcloud scheduler jobs pause analytics-loader-nightly --location="$REGION"`.

### 9. Looker Studio

Делается в интерфейсе, после того как витрины на проде собраны:

1. [lookerstudio.google.com](https://lookerstudio.google.com) → «Создать» →
   «Источник данных» → BigQuery → проект → `analytics_marts` → витрина.
   Учётные данные — владельца (по умолчанию).
2. По источнику на каждую витрину, которую использует отчёт.
3. Отчёты «Активность пользователей», «Тренировки», «ИИ» — состав в
   `specs/analytics-dashboards/spec.md` change.
4. Кнопку «Поделиться» не использовать. Проверка — ссылка на отчёт из
   другого аккаунта Google открывается с отказом в доступе.
