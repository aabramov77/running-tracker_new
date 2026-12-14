"""Garmin Connect (#107): HTTP к Garmin и к Google Cloud (KMS, Cloud Tasks).

Адреса и параметры Garmin — по документации программы (OAuth2 PKCE и Activity
API); сама документация конфиденциальна и лежит вне репозитория. Хранилище —
garmin_store, сценарии — garmin.

Все внешние вызовы идут через объект http с методами get/post/delete в духе
httpx.Client — тесты подставляют заглушку.
"""
import base64
import json
import threading
import time

import httpx

from config import (GARMIN_CLIENT_ID, GARMIN_CLIENT_SECRET, GARMIN_KMS_KEY,
                    GARMIN_TASKS_QUEUE, GARMIN_TASKS_SA, GARMIN_TASKS_URL,
                    GARMIN_TIMEOUT_SEC)

AUTHORIZE_URL = "https://connect.garmin.com/oauth2Confirm"
TOKEN_URL = "https://diauth.garmin.com/di-oauth2-service/oauth/token"
USER_API = "https://apis.garmin.com/partner-gateway/rest/user"


ERROR_TEXT_MAX = 200


class GarminError(Exception):
    """Garmin ответил ошибкой или не ответил. Для журнала: шаг (token,
    user_id, permissions, …), HTTP-статус и код ошибки из ответа Garmin."""

    def __init__(self, status=None, message="", step=None, error=None, description=None):
        super().__init__(message or f"garmin http {status}")
        self.status = status
        self.step = step
        self.error = error
        self.description = description


class GarminAuthError(GarminError):
    """Доступ отозван или истёк: нужен новый вход в Garmin."""


def _short(value):
    return str(value)[:ERROR_TEXT_MAX] if value not in (None, "") else None


def _error_fields(response):
    """error и error_description из тела ответа — только эти поля и обрезанные:
    тело целиком в журнал не идёт, в нём могут оказаться токены."""
    try:
        body = response.json()
    except Exception:
        return None, None
    if not isinstance(body, dict):
        return None, None
    return _short(body.get("error")), _short(body.get("error_description"))


def _check(response, step=None):
    if response.status_code < 300:
        return response
    error, description = _error_fields(response)
    cls = GarminAuthError if response.status_code in (400, 401, 403) else GarminError
    raise cls(response.status_code, step=step, error=error, description=description)


def _default_http():
    return httpx.Client(timeout=GARMIN_TIMEOUT_SEC)


class GarminClient:
    """OAuth2 PKCE (обмен кода, обновление токена) и служебные вызовы
    пользователя: идентификатор, права, снятие регистрации, загрузка файла."""

    def __init__(self, client_id=None, client_secret=None, http=None, clock=time.time):
        self.client_id = client_id if client_id is not None else GARMIN_CLIENT_ID
        self.client_secret = client_secret if client_secret is not None else GARMIN_CLIENT_SECRET
        self.http = http or _default_http()
        self.clock = clock

    def _token(self, form, step):
        try:
            response = self.http.post(TOKEN_URL, data={
                **form, "client_id": self.client_id, "client_secret": self.client_secret})
        except httpx.HTTPError as exc:
            raise GarminError(None, "garmin unreachable", step=step) from exc
        data = _check(response, step).json()
        now = int(self.clock())
        if not data.get("access_token") or not data.get("refresh_token"):
            raise GarminError(response.status_code, "garmin token response incomplete", step=step)
        # Нет срока refresh-токена — срок неизвестен (None), а не «истёк
        # сейчас»: needs_reconnect тогда только по отказу Garmin (решение 13.11)
        refresh_in = data.get("refresh_token_expires_in")
        return {
            "access_token": data["access_token"],
            "access_expires_at": now + int(data.get("expires_in") or 0),
            "refresh_token": data["refresh_token"],
            "refresh_expires_at": now + int(refresh_in) if refresh_in else None,
            "refresh_issued_at": now,
        }

    def exchange_code(self, code, code_verifier, redirect_uri):
        return self._token({"grant_type": "authorization_code", "code": code,
                            "code_verifier": code_verifier, "redirect_uri": redirect_uri},
                           "token")

    def refresh(self, refresh_token):
        return self._token({"grant_type": "refresh_token", "refresh_token": refresh_token},
                           "refresh")

    def _call(self, method, url, access_token, step):
        try:
            response = getattr(self.http, method)(
                url, headers={"Authorization": f"Bearer {access_token}"})
        except httpx.HTTPError as exc:
            raise GarminError(None, "garmin unreachable", step=step) from exc
        return _check(response, step)

    def user_id(self, access_token):
        user = self._call("get", f"{USER_API}/id", access_token, "user_id").json().get("userId")
        if not user:
            raise GarminError(None, "garmin user id missing", step="user_id")
        return str(user)

    def permissions(self, access_token):
        return list(self._call("get", f"{USER_API}/permissions", access_token, "permissions")
                    .json().get("permissions") or [])

    def delete_registration(self, access_token):
        self._call("delete", f"{USER_API}/registration", access_token, "registration")

    def download(self, url, access_token):
        """Файл активности по ссылке из уведомления. Ссылка одноразовая:
        повтор Garmin отклоняет (GarminError со status 410)."""
        return self._call("get", url, access_token, "download").content


def is_garmin_url(url):
    """Ссылка на файл ведёт к Garmin по https — иначе не скачиваем (подделка
    уведомления не должна заставить функцию ходить по чужим адресам)."""
    return isinstance(url, str) and url.startswith("https://apis.garmin.com/")


# ── Google Cloud: токен сервисного аккаунта, KMS, Cloud Tasks ────────────────

_TOKEN_LOCK = threading.Lock()
_TOKEN = {"value": None, "expires": 0}


def _google_access_token():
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


class KmsCipher:
    """Шифрование токенов Garmin симметричным ключом Cloud KMS (REST)."""

    def __init__(self, key_name=None, http=None, token=_google_access_token):
        self.key_name = key_name or GARMIN_KMS_KEY
        self.http = http or _default_http()
        self.token = token

    def _call(self, op, field, value):
        if not self.key_name:
            raise GarminError(None, "kms key not configured")
        response = self.http.post(
            f"https://cloudkms.googleapis.com/v1/{self.key_name}:{op}",
            headers={"Authorization": f"Bearer {self.token()}"},
            json={field: base64.b64encode(value).decode()})
        if response.status_code >= 300:
            raise GarminError(response.status_code, f"kms {op} failed")
        return base64.b64decode(response.json()["plaintext" if op == "decrypt" else "ciphertext"])

    def encrypt(self, data):
        return self._call("encrypt", "plaintext", data)

    def decrypt(self, data):
        return self._call("decrypt", "ciphertext", data)


class TaskQueue:
    """Постановка задачи «разобрать уведомление» в Cloud Tasks: задача
    вызывает POST /garmin/tasks/process с OIDC-токеном аккаунта очереди."""

    def __init__(self, queue=None, service_account=None, target=None, http=None,
                 token=_google_access_token):
        self.queue = queue or GARMIN_TASKS_QUEUE
        self.service_account = service_account or GARMIN_TASKS_SA
        self.target = target or GARMIN_TASKS_URL
        self.http = http or _default_http()
        self.token = token

    def enqueue(self, inbox_name):
        """Задача с именем по элементу очереди: повторная постановка того же
        элемента не создаёт вторую задачу (Cloud Tasks отвечает 409 — это
        «уже стоит», решение 13.7). → True — поставлена сейчас."""
        if not (self.queue and self.service_account and self.target):
            raise GarminError(None, "task queue not configured")
        body = base64.b64encode(json.dumps({"inbox": inbox_name}).encode()).decode()
        response = self.http.post(
            f"https://cloudtasks.googleapis.com/v2/{self.queue}/tasks",
            headers={"Authorization": f"Bearer {self.token()}"},
            json={"task": {"name": f"{self.queue}/tasks/{inbox_name}", "httpRequest": {
                "url": self.target.rstrip("/") + "/garmin/tasks/process",
                "httpMethod": "POST",
                "headers": {"Content-Type": "application/json"},
                "body": body,
                "oidcToken": {"serviceAccountEmail": self.service_account,
                              "audience": self.target},
            }}})
        if response.status_code == 409:
            return False
        if response.status_code >= 300:
            raise GarminError(response.status_code, "task enqueue failed")
        return True
