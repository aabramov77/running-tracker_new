"""Secret Manager по REST (#55): форма запросов, ошибки без тела ответа, кэш."""
import base64

import pytest

import gcp_rest

SECRET = "projects/proj/secrets/llm-api-key-dev"
VERSION = "projects/123/secrets/llm-api-key-dev/versions/3"


class FakeResponse:
    def __init__(self, status_code, body=None, text=""):
        self.status_code = status_code
        self._body = body
        self.text = text

    def json(self):
        return self._body


class FakeHttp:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def _next(self, method, url, **kwargs):
        self.calls.append({"method": method, "url": url, **kwargs})
        return self.responses.pop(0)

    def post(self, url, **kwargs):
        return self._next("POST", url, **kwargs)

    def get(self, url, **kwargs):
        return self._next("GET", url, **kwargs)


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def _payload(value):
    return {"name": VERSION, "payload": {"data": base64.b64encode(value.encode()).decode()}}


def _manager(responses, clock=None):
    http = FakeHttp(responses)
    return gcp_rest.SecretManager(http=http, token=lambda: "tok", clock=clock or Clock()), http


def test_add_version_request_shape():
    sm, http = _manager([FakeResponse(200, {"name": VERSION})])
    assert sm.add_version(SECRET, "sk-secret") == VERSION
    call = http.calls[0]
    assert call["method"] == "POST"
    assert call["url"] == f"https://secretmanager.googleapis.com/v1/{SECRET}:addVersion"
    assert call["headers"] == {"Authorization": "Bearer tok"}
    assert base64.b64decode(call["json"]["payload"]["data"]).decode() == "sk-secret"


def test_access_request_shape():
    sm, http = _manager([FakeResponse(200, _payload("sk-secret"))])
    assert sm.access(VERSION) == "sk-secret"
    call = http.calls[0]
    assert call["method"] == "GET"
    assert call["url"] == f"https://secretmanager.googleapis.com/v1/{VERSION}:access"
    assert call["headers"] == {"Authorization": "Bearer tok"}


@pytest.mark.parametrize("op", ["add", "access"])
def test_http_error_hides_response_body(op):
    body_text = "error mentioning sk-secret-in-body"
    sm, _ = _manager([FakeResponse(403, {"error": body_text}, text=body_text)])
    with pytest.raises(gcp_rest.SecretError) as err:
        if op == "add":
            sm.add_version(SECRET, "sk-secret-in-body")
        else:
            sm.access(VERSION)
    assert err.value.status == 403
    assert "403" in str(err.value)
    assert "sk-secret" not in str(err.value)


def test_bad_names_rejected_without_request():
    sm, http = _manager([])
    with pytest.raises(gcp_rest.SecretError):
        sm.add_version("https://evil.example/x", "k")
    with pytest.raises(gcp_rest.SecretError):
        sm.access(f"{SECRET}/versions/latest")
    assert http.calls == []


def test_access_is_cached_within_ttl_and_refetched_after():
    clock = Clock()
    sm, http = _manager([FakeResponse(200, _payload("sk-1")),
                         FakeResponse(200, _payload("sk-1"))], clock=clock)
    assert sm.access(VERSION) == "sk-1"
    clock.now += gcp_rest.SECRET_CACHE_TTL_SEC - 1
    assert sm.access(VERSION) == "sk-1"
    assert len(http.calls) == 1
    clock.now += 2
    assert sm.access(VERSION) == "sk-1"
    assert len(http.calls) == 2


def test_first_access_after_add_version_reads_the_secret():
    """«Проверить ключ» сразу после сохранения должен проверить чтение: без
    роли secretAccessor запись проходит, а чтение — нет."""
    sm, http = _manager([FakeResponse(200, {"name": VERSION}),
                         FakeResponse(403, {"error": "PERMISSION_DENIED"})])
    sm.add_version(SECRET, "sk-1")
    with pytest.raises(gcp_rest.SecretError) as err:
        sm.access(VERSION)
    assert err.value.status == 403
    assert [c["method"] for c in http.calls] == ["POST", "GET"]


def test_disabled_version_fails_after_cache_expires():
    """Отключённая владельцем версия перестаёт читаться за срок кэша."""
    clock = Clock()
    sm, _ = _manager([FakeResponse(200, _payload("sk-1")),
                      FakeResponse(403, {"error": "disabled"})], clock=clock)
    sm.access(VERSION)
    clock.now += gcp_rest.SECRET_CACHE_TTL_SEC + 1
    with pytest.raises(gcp_rest.SecretError):
        sm.access(VERSION)
