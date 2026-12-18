"""Конфигурация приложения.

Отдельный модуль, чтобы и хранилище, и HTTP-слой брали константы из одного
места и не тянули друг друга ради них (#36, фаза 3).
"""
import os

CLIENT_ID = "463368957110-f1649h2mjd1hbkj5307jllcv3e0hslbc.apps.googleusercontent.com"

# Кто получает role=admin при первом логине. Остальные — pending до одобрения.
ADMIN_EMAILS = {"aabramov77@gmail.com"}

BUCKET_NAME = os.environ.get("BUCKET_NAME", "running-tracker-aabramov77")

# Глобальные (не per-user) объекты
USERS_REGISTRY = "users/registry.json"
LLM_CONFIG_MANIFEST = "config/llm/manifest.json"   # общий конфиг LLM (управляет админ)
# Секрет с ключом LLM-провайдера (#55): projects/<project>/secrets/llm-api-key-<env>,
# свой у каждого стенда, задаётся деплоем. Пусто — новый ключ не сохранить
# (503), прежний конфиг с ключом в бакете работает.
LLM_KEY_SECRET = os.environ.get("LLM_KEY_SECRET", "")

# Лимиты
REGISTRY_TTL_SEC = 30       # кэш реестра в памяти тёплого инстанса
MAX_PENDING = 50            # защита от наполнения реестра неодобренными
# Диалог с ИИ-тренером (#46): сообщений на пользователя в сутки. Ключ у
# провайдера общий на всех, поэтому лимит — на каждого.
DAILY_AI_COACH_LIMIT = 30
ADMIN_DAILY_AI_COACH_LIMIT = 300

# Новый план с ИИ (#69). План к старту — не длиннее AI_PLAN_WEEKS_MAX недель:
# генерация кусками по AI_PLAN_CHUNK_WEEKS даёт столько параллельных вызовов
# модели, а каркас всех недель должен помещаться в ответ хода. Общий план без
# старта — короткий, до AI_PLAN_GENERAL_WEEKS_MAX недель.
AI_PLAN_WEEKS_MAX = 30
AI_PLAN_GENERAL_WEEKS_MAX = 16
AI_PLAN_CHUNK_WEEKS = 4
AI_PLAN_PARALLEL = 8

# Пределы размера тела запроса (#53). JSON здесь — пробежка, план, сообщение:
# мегабайта хватает с большим запасом. FIT долгой тренировки — единицы мегабайт.
MAX_JSON_BODY_BYTES = 1024 * 1024
MAX_FIT_BODY_BYTES = 10 * 1024 * 1024

# Общий бюджет вывода LLM: у моделей с рассуждением он покрывает и рассуждение,
# и видимый ответ, поэтому прежних 1500 не хватало — ответ обрывался. #38
LLM_MAX_TOKENS = 8000

# Глубина рассуждения. У OpenAI набор шире (none…max), но какие уровни
# принимает DeepSeek — по документации не подтвердилось, поэтому предлагаем
# пересечение, которое заведомо есть у обоих. Дефолт совпадает с дефолтом
# OpenAI. #38
LLM_EFFORT_LEVELS = ("low", "medium", "high")
LLM_DEFAULT_EFFORT = "medium"

# Прогноз погоды (#72): Open-Meteo, без ключа. Бесплатный тариф — только для
# некоммерческого использования и с подписью источника; платный отличается
# адресом (customer-api.open-meteo.com) и параметром apikey.
WEATHER_FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
WEATHER_GEOCODE_URL = "https://geocoding-api.open-meteo.com/v1/search"
WEATHER_TTL_SEC = 30 * 60          # прогноз в памяти инстанса
WEATHER_FAIL_TTL_SEC = 2 * 60      # провайдер не ответил — столько не переспрашиваем
GEOCODE_TTL_SEC = 24 * 3600
WEATHER_TIMEOUT_SEC = 5
WEATHER_DEFAULT_RUN_TIME = "08:00"

# Garmin Connect (#107). Режим выпуска: off — интеграции нет; admin — только
# администратор; all — все одобренные. Секреты (client ID, секрет приложения,
# ключ адреса уведомлений) — из Secret Manager через переменные окружения
# (deploy-cloudrun.yml), в репозитории их нет.
GARMIN_MODES = ("off", "admin", "all")
GARMIN_MODE = os.environ.get("GARMIN_MODE", "off")
GARMIN_CLIENT_ID = os.environ.get("GARMIN_CLIENT_ID", "")
GARMIN_CLIENT_SECRET = os.environ.get("GARMIN_CLIENT_SECRET", "")
GARMIN_PUSH_KEY = os.environ.get("GARMIN_PUSH_KEY", "")
# Ключ KMS для токенов: projects/…/locations/…/keyRings/…/cryptoKeys/…
GARMIN_KMS_KEY = os.environ.get("GARMIN_KMS_KEY", "")
# Очередь Cloud Tasks (projects/…/locations/…/queues/…), сервисный аккаунт,
# от имени которого задача вызывает функцию, и адрес функции (он же audience).
GARMIN_TASKS_QUEUE = os.environ.get("GARMIN_TASKS_QUEUE", "")
GARMIN_TASKS_SA = os.environ.get("GARMIN_TASKS_SA", "")
GARMIN_TASKS_URL = os.environ.get("GARMIN_TASKS_URL", "")
# Redirect URL, зарегистрированный в портале Garmin, — корень фронтенда.
GARMIN_REDIRECT_URI = os.environ.get("GARMIN_REDIRECT_URI",
                                     "https://aabramov77.github.io/running-tracker_new/")
GARMIN_TIMEOUT_SEC = 15
GARMIN_INBOX_RETRY_SEC = 300       # уведомление без задачи дольше — ставим задачу заново
GARMIN_TASK_MAX_RETRIES = 20       # столько повторов задачи — элемент отбрасывается (13.7)
GARMIN_REFRESH_RENEW_DAYS = 30     # refresh-токен старше — продлеваем при приёме файла
GARMIN_DUPLICATE_START_SEC = 120   # дубль FIT: разница времени старта
GARMIN_DUPLICATE_DIST_SHARE = 0.03 # подсказка «возможно, дубль»: разница дистанции
GARMIN_PUSH_MAX_BYTES = 1024 * 1024

# ИИ-тренер в Telegram (#43). Режим выпуска как у Garmin: off — бота нет,
# admin — только администратору, all — всем одобренным пользователям.
# Токен бота и секрет вебхука — из Secret Manager через переменные
# окружения (deploy-cloudrun.yml), в репозитории их нет. Очередь задач,
# аккаунт очереди и адрес функции вычисляются в деплое; APP_URL — корень
# фронтенда стенда для ссылок из бота («подключите в профиле», разбор).
TELEGRAM_MODES = ("off", "admin", "all")
TELEGRAM_MODE = os.environ.get("TELEGRAM_MODE", "off")
TELEGRAM_GARMIN = os.environ.get("TELEGRAM_GARMIN", "")   # "on" — данные Garmin в ходах бота
TELEGRAM_BOT_USERNAME = os.environ.get("TELEGRAM_BOT_USERNAME", "")
TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_WEBHOOK_SECRET = os.environ.get("TELEGRAM_WEBHOOK_SECRET", "")
TELEGRAM_TASKS_QUEUE = os.environ.get("TELEGRAM_TASKS_QUEUE", "")
TELEGRAM_TASKS_SA = os.environ.get("TELEGRAM_TASKS_SA", "")
TELEGRAM_TASKS_URL = os.environ.get("TELEGRAM_TASKS_URL", "")
APP_URL = os.environ.get("APP_URL", "")
# Предел попыток очереди telegram-<env>: должен совпадать с --max-attempts
# при её создании (DEPLOY.md). На последней попытке обработчик отвечает
# пользователю фразой и 200 — иначе после всех повторов не пришло бы ничего.
TELEGRAM_TASK_MAX_ATTEMPTS = 5

# Редакция политики конфиденциальности — та, что в <time id="revision">
# privacy.html (сверяет tests/test_privacy_policy.py). Пишется в запись
# согласия на обработку данных Garmin ИИ.
PRIVACY_REVISION = "2026-12-18"
# Пользовательское соглашение (#111): текущая редакция = дата на terms.html
# и terms-en.html (проверяет tests/test_terms_of_use.py). Новая редакция —
# каждый пользователь принимает её заново при следующем запросе.
TERMS_REVISION = "2026-12-15"
