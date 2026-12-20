"""Google Cloud по REST: токен сервисного аккаунта и Secret Manager (#55).

Клиентские библиотеки Google тянут gRPC ради пары вызовов, поэтому, как и KMS
у Garmin (#107), обращаемся к API напрямую через httpx с access-токеном
аккаунта, под которым работает функция.

Все внешние вызовы идут через объект http в духе httpx.Client — тесты
подставляют заглушку.
"""
import base64
import json
import re
import threading
import time

import httpx
from google.oauth2 import id_token

GCP_TIMEOUT_SEC = 10
SECRET_MANAGER_API = "https://secretmanager.googleapis.com/v1"
CLOUD_TASKS_API = "https://cloudtasks.googleapis.com/v2"
# Ключ версии неизменяем, но владелец может отключить версию (утечка, смена
# ключа) — поэтому кэш живёт минуты, а не до перезапуска инстанса.
SECRET_CACHE_TTL_SEC = 10 * 60

_SECRET_RE = re.compile(r"^projects/[^/]+/secrets/[^/]+$")
_VERSION_RE = re.compile(r"^projects/[^/]+/secrets/[^/]+/versions/\d+$")

_TOKEN_LOCK = threading.Lock()
_TOKEN = {"value": None, "expires": 0}


def google_access_token():
    """Access-токен сервисного аккаунта функции (метаданные Cloud Run)."""
    with _TOKEN_LOCK:
        if _TOKEN["value"] and _TOKEN["expires"] > time.time() + 60:
            return _TOKEN["value"]
        import google.auth
        from google.auth.transport import requests as google_requests
        credentials, _ = google.auth.default(
            scopes=["https://www.googleapis.com/auth/cloud-platform"])
        credentials.refresh(google_requests.Request())
        expiry = getattr(credentials, "expiry", None)
        _TOKEN["value"] = credentials.token
        _TOKEN["expires"] = expiry.timestamp() if expiry else time.time() + 300
        return _TOKEN["value"]


class SecretError(Exception):
    """Secret Manager ответил ошибкой или не ответил. В сообщении — только
    операция и HTTP-статус: тело ответа не выводим, рядом с ним секрет."""

    def __init__(self, status=None, op=""):
        super().__init__(f"secret manager {op} failed" + (f": HTTP {status}" if status else ""))
        self.status = status


class SecretManager:
    """Добавление версии секрета и чтение версии по полному имени.

    Прочитанное значение кэшируется по имени версии на SECRET_CACHE_TTL_SEC:
    новый план с ИИ делает несколько вызовов модели параллельно, и каждый
    иначе ходил бы в Secret Manager.
    """

    def __init__(self, http=None, token=google_access_token, clock=time.time,
                 ttl=SECRET_CACHE_TTL_SEC):
        self.http = http or httpx.Client(timeout=GCP_TIMEOUT_SEC)
        self.token = token
        self.clock = clock
        self.ttl = ttl
        self._cache = {}
        self._lock = threading.Lock()

    def _headers(self):
        return {"Authorization": f"Bearer {self.token()}"}

    def add_version(self, secret, data):
        """Новая версия секрета secret (projects/…/secrets/…). Возвращает
        полное имя версии (projects/<номер>/secrets/…/versions/N)."""
        if not isinstance(secret, str) or not _SECRET_RE.match(secret):
            raise SecretError(None, "addVersion (bad secret name)")
        try:
            response = self.http.post(
                f"{SECRET_MANAGER_API}/{secret}:addVersion",
                headers=self._headers(),
                json={"payload": {"data": base64.b64encode(data.encode()).decode()}})
        except httpx.HTTPError:
            raise SecretError(None, "addVersion") from None
        if response.status_code >= 300:
            raise SecretError(response.status_code, "addVersion")
        name = (response.json() or {}).get("name")
        if not isinstance(name, str) or not _VERSION_RE.match(name):
            raise SecretError(response.status_code, "addVersion (no version name)")
        # Записанное в кэш не кладём: «Проверить ключ» сразу после сохранения
        # должен прочитать секрет по-настоящему, иначе нехватку прав на чтение
        # видно только через SECRET_CACHE_TTL_SEC.
        return name

    def access(self, version_name):
        """Значение версии секрета по её полному имени."""
        if not isinstance(version_name, str) or not _VERSION_RE.match(version_name):
            raise SecretError(None, "access (bad version name)")
        now = self.clock()
        with self._lock:
            cached = self._cache.get(version_name)
            if cached and cached[1] > now:
                return cached[0]
        try:
            response = self.http.get(f"{SECRET_MANAGER_API}/{version_name}:access",
                                     headers=self._headers())
        except httpx.HTTPError:
            raise SecretError(None, "access") from None
        if response.status_code >= 300:
            raise SecretError(response.status_code, "access")
        try:
            value = base64.b64decode(response.json()["payload"]["data"]).decode()
        except Exception:
            raise SecretError(response.status_code, "access (bad payload)") from None
        with self._lock:
            self._cache[version_name] = (value, now + self.ttl)
        return value


# ── Cloud Tasks: постановка задачи и проверка её токена (#43, решение 3) ─────
# Общее для очередей Garmin и Telegram: очередь, аккаунт, адрес функции и
# путь обработчика задаются параметрами; раньше оба были жёстко привязаны к
# GARMIN_TASKS_* и /garmin/tasks/process.

class TaskQueueError(Exception):
    """Cloud Tasks ответил ошибкой или не ответил. В сообщении — только
    операция и HTTP-статус: тело ответа не выводим."""

    def __init__(self, status=None, op=""):
        super().__init__("cloud tasks " + op + " failed"
                         + (f": HTTP {status}" if status else ""))
        self.status = status


class TaskQueue:
    """Задача вызывает POST <target><handler_path> с OIDC-токеном сервисного
    аккаунта очереди.

    Имя задачи — по её содержимому (элемент очереди, идентификатор
    обновления), поэтому повторная постановка того же не создаёт вторую:
    Cloud Tasks отвечает 409 — «уже стоит» (как у Garmin, решение 13.7).
    """

    def __init__(self, queue=None, service_account=None, target=None, handler_path=None,
                 http=None, token=google_access_token):
        self.queue = queue
        self.service_account = service_account
        self.target = target
        self.handler_path = handler_path
        self.http = http or httpx.Client(timeout=GCP_TIMEOUT_SEC)
        self.token = token

    def enqueue(self, task_name, body):
        """→ True — поставлена сейчас, False — такая уже стоит (409)."""
        if not (self.queue and self.service_account and self.target and self.handler_path):
            raise TaskQueueError(None, "enqueue (queue not configured)")
        encoded = base64.b64encode(json.dumps(body).encode()).decode()
        response = self.http.post(
            f"{CLOUD_TASKS_API}/{self.queue}/tasks",
            headers={"Authorization": f"Bearer {self.token()}"},
            json={"task": {"name": f"{self.queue}/tasks/{task_name}", "httpRequest": {
                "url": self.target.rstrip("/") + self.handler_path,
                "httpMethod": "POST",
                "headers": {"Content-Type": "application/json"},
                "body": encoded,
                "oidcToken": {"serviceAccountEmail": self.service_account,
                               "audience": self.target},
            }}})
        if response.status_code == 409:
            return False
        if response.status_code >= 300:
            raise TaskQueueError(response.status_code, "enqueue")
        return True


def verify_task_token(request, service_account, audience, transport):
    """OIDC-токен задачи Cloud Tasks: подпись Google, аудитория — адрес
    функции, почта — сервисный аккаунт очереди. False — токена нет, он
    чужой или недействительный."""
    auth = request.headers.get("Authorization", "")
    if not auth.startswith("Bearer ") or not (service_account and audience):
        return False
    try:
        info = id_token.verify_oauth2_token(auth[7:], transport, audience)
    except Exception:
        return False
    return info.get("email") == service_account and bool(info.get("email_verified"))
