"""Интеграция с Garmin Connect (#107, OpenSpec change garmin-connect-integration).

Адреса API Garmin и форматы — из документации программы вне репозитория,
поэтому тесты подменяют HTTP-клиент и KMS заглушками и проверяют поведение
по сценариям спек garmin-connect, run-log, llm-config, ai-coach-*.
"""
import json

from conftest import SYNTHETIC_FIT, FakeRequest, fit_generator

SUB = "u1"
RUN = {"id": 1, "date": "2026-11-01", "dist": 10.0, "type": "easy", "time": "55:00",
       "pace": "5:30", "hr": 140, "feel": "good", "notes": "", "plan_id": None}
GARMIN_ORIGIN = {"source": "garmin", "garmin_activity_id": "5001968355"}


def _post(api, path, body, **who):
    return api(FakeRequest("POST", path, json_body=body), **who)


def _body(response):
    return json.loads(response[0])


# ── Поля источника пробежки (run-log) ─────────────────────────────────────────

def test_client_cannot_mark_a_manual_run_as_garmin(api, storage_module, fake_bucket):
    response = _post(api, "/", {**RUN, "source": "garmin", "garmin_activity_id": "1",
                                "possible_duplicate_of": 7})
    assert response[1] == 201
    saved = storage_module.read_runs(fake_bucket, SUB)[0]
    assert "source" not in saved
    assert "garmin_activity_id" not in saved
    assert "possible_duplicate_of" not in saved


def test_garmin_origin_is_set_on_create_and_survives_athlete_edit(api, storage_module,
                                                                  fake_bucket):
    storage_module.save_run(fake_bucket, SUB, dict(RUN), created_by="garmin",
                            author="garmin", origin=GARMIN_ORIGIN)
    edited = _post(api, "/", {**RUN, "notes": "легко", "base_version": 1})
    assert edited[1] == 201
    entry = _body(edited)
    assert entry["source"] == "garmin"
    assert entry["garmin_activity_id"] == "5001968355"
    assert entry["notes"] == "легко" and entry["version"] == 2


def test_origin_is_ignored_when_editing_an_existing_run(storage_module, fake_bucket):
    storage_module.save_run(fake_bucket, SUB, dict(RUN))
    storage_module.save_run(fake_bucket, SUB, {**RUN, "notes": "x"}, origin=GARMIN_ORIGIN)
    assert "source" not in storage_module.read_runs(fake_bucket, SUB)[0]


def test_fit_summary_carries_session_start_time(fit_module):
    """Время старта — ключ поиска дубля ручной загрузки (решение 6 design.md)."""
    parsed = fit_module.parse_fit_file(SYNTHETIC_FIT.read_bytes())
    assert parsed["summary"]["start_time"] == "2026-05-01T06:00:00Z"
    assert parsed["date"] == "2026-05-01"


# ── Записи подключения и согласия, токены, карта (2.4, 2.5) ──────────────────

class FakeCipher:
    """Заглушка KMS: «шифрует» обратимо и считает вызовы."""

    def __init__(self):
        self.calls = 0

    def encrypt(self, data):
        self.calls += 1
        return b"enc:" + data[::-1]

    def decrypt(self, data):
        assert data.startswith(b"enc:")
        return data[4:][::-1]


def test_connection_transitions_are_versions(garmin_store_module, fake_bucket):
    gs = garmin_store_module
    assert gs.read_connection(fake_bucket, SUB) is None
    first = gs.write_connection(fake_bucket, SUB, gs.CONNECTED, "g-1", ["ACTIVITY_EXPORT"],
                                author="athlete", reason="подключение",
                                connected_at="2026-12-12T10:00:00Z")
    paused = gs.write_connection(fake_bucket, SUB, gs.PAUSED, "g-1", [],
                                 author="garmin", reason="смена прав")
    assert (first["version"], paused["version"]) == (1, 2)
    assert paused["supersedes_version"] == 1
    assert paused["connected_at"] == "2026-12-12T10:00:00Z"   # дата не меняется
    history = gs.connection_history(fake_bucket, SUB)
    assert [h["status"] for h in history] == ["connected", "paused"]
    assert history[0]["permissions"] == ["ACTIVITY_EXPORT"]


def test_repeated_transition_writes_no_new_version(garmin_store_module, fake_bucket):
    gs = garmin_store_module
    gs.write_connection(fake_bucket, SUB, gs.PAUSED, "g-1", [], author="garmin", reason="x")
    again = gs.write_connection(fake_bucket, SUB, gs.PAUSED, "g-1", [], author="garmin",
                                reason="x")
    assert again["version"] == 1
    assert len(gs.connection_history(fake_bucket, SUB)) == 1


def test_consent_defaults_to_no_and_keeps_history(garmin_store_module, fake_bucket):
    gs = garmin_store_module
    assert gs.consent_granted(fake_bucket, SUB) is False
    gs.write_consent(fake_bucket, SUB, True, "2026-12-12", author="athlete")
    assert gs.consent_granted(fake_bucket, SUB) is True
    gs.write_consent(fake_bucket, SUB, False, "2026-12-12", author="athlete")
    assert gs.consent_granted(fake_bucket, SUB) is False
    assert [c["granted"] for c in gs.consent_history(fake_bucket, SUB)] == [True, False]


def test_credentials_are_stored_encrypted_and_dropped(garmin_store_module, fake_bucket):
    gs = garmin_store_module
    cipher = FakeCipher()
    tokens = {"access_token": "AT-secret", "refresh_token": "RT-secret"}
    gs.save_credentials(fake_bucket, SUB, tokens, cipher)
    raw = fake_bucket._store[gs.p_garmin_credentials(SUB)]
    assert b"AT-secret" not in raw and b"RT-secret" not in raw
    assert gs.read_credentials(fake_bucket, SUB, cipher) == tokens
    gs.save_credentials(fake_bucket, SUB, {**tokens, "access_token": "AT-2"}, cipher)
    assert gs.read_credentials(fake_bucket, SUB, cipher)["access_token"] == "AT-2"
    assert gs.drop_credentials(fake_bucket, SUB) is True
    assert gs.read_credentials(fake_bucket, SUB, cipher) is None
    assert gs.drop_credentials(fake_bucket, SUB) is False      # повтор безопасен


def test_one_garmin_account_one_user(garmin_store_module, fake_bucket):
    gs = garmin_store_module
    gs.claim_garmin_user(fake_bucket, "g-1", "u1")
    gs.claim_garmin_user(fake_bucket, "g-1", "u1")             # переподключение
    try:
        gs.claim_garmin_user(fake_bucket, "g-1", "u2")
    except gs.GarminAccountInUse:
        pass
    else:
        raise AssertionError("второй пользователь занял чужой аккаунт")
    assert gs.garmin_user_sub(fake_bucket, "g-1") == "u1"
    assert gs.release_garmin_user(fake_bucket, "g-1", "u2") is False
    assert gs.release_garmin_user(fake_bucket, "g-1", "u1") is True
    gs.claim_garmin_user(fake_bucket, "g-1", "u2")


def test_concurrent_claims_of_one_account(garmin_store_module, fake_bucket, monkeypatch):
    """Гонка двух подключений: второй видит объект, созданный первым."""
    gs = garmin_store_module
    real_create = gs.create_json

    def racing(bucket, path, obj):
        if path == gs.p_garmin_user("g-9") and path not in bucket._store:
            real_create(bucket, path, {"sub": "u-other"})
        return real_create(bucket, path, obj)

    monkeypatch.setattr(gs, "create_json", racing)
    try:
        gs.claim_garmin_user(fake_bucket, "g-9", "u1")
    except gs.GarminAccountInUse:
        pass
    else:
        raise AssertionError("гонка не замечена")
    assert gs.garmin_user_sub(fake_bucket, "g-9") == "u-other"


def test_inbox_and_staged_fit_are_temporary(garmin_store_module, fake_bucket):
    from datetime import datetime, timedelta
    gs = garmin_store_module
    name = gs.put_inbox(fake_bucket, {"kind": "activityFiles", "userId": "g-1"})
    assert gs.read_inbox(fake_bucket, name)["userId"] == "g-1"
    assert gs.stale_inbox(fake_bucket, 300) == []
    later = datetime.utcnow() + timedelta(minutes=10)
    assert gs.stale_inbox(fake_bucket, 300, now=later) == [name]
    assert gs.inbox_items_for(fake_bucket, "g-1") == [name]
    assert gs.drop_inbox(fake_bucket, name) is True
    gs.stage_fit(fake_bucket, SUB, "a-1", b"FIT1")
    gs.stage_fit(fake_bucket, SUB, "a-1", b"FIT2")             # повтор не затирает
    assert gs.read_staged_fit(fake_bucket, SUB, "a-1") == b"FIT1"
    assert gs.drop_staged_fit(fake_bucket, SUB, "a-1") == 1
    assert gs.read_staged_fit(fake_bucket, SUB, "a-1") is None


# ── HTTP-клиент Garmin, KMS, Cloud Tasks (3.1) ────────────────────────────────

class FakeResponse:
    def __init__(self, status=200, body=None, content=b""):
        self.status_code = status
        self._body = body if body is not None else {}
        self.content = content

    def json(self):
        return self._body


class FakeHttp:
    """Заглушка httpx.Client: ответы по (метод, начало адреса), журнал вызовов."""

    def __init__(self, routes=None):
        self.routes = routes or {}
        self.calls = []

    def _answer(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        for (m, prefix), answer in self.routes.items():
            if m == method and url.startswith(prefix):
                if isinstance(answer, Exception):
                    raise answer
                return answer(url, kwargs) if callable(answer) else answer
        return FakeResponse(404)

    def get(self, url, **kwargs):
        return self._answer("GET", url, **kwargs)

    def post(self, url, **kwargs):
        return self._answer("POST", url, **kwargs)

    def delete(self, url, **kwargs):
        return self._answer("DELETE", url, **kwargs)


TOKEN_BODY = {"access_token": "AT", "expires_in": 86400, "refresh_token": "RT",
              "refresh_token_expires_in": 7775998, "token_type": "bearer"}


def _client(routes):
    import garmin_client
    http = FakeHttp(routes)
    return garmin_client.GarminClient("cid", "csecret", http=http, clock=lambda: 1000), http


def test_code_exchange_sends_verifier_and_secret():
    import garmin_client
    client, http = _client({("POST", garmin_client.TOKEN_URL): FakeResponse(200, TOKEN_BODY)})
    tokens = client.exchange_code("CODE", "VERIFIER", "https://app/")
    form = http.calls[0][2]["data"]
    assert form["grant_type"] == "authorization_code"
    assert (form["code"], form["code_verifier"], form["client_secret"]) == \
        ("CODE", "VERIFIER", "csecret")
    assert tokens["access_expires_at"] == 1000 + 86400
    assert tokens["refresh_expires_at"] == 1000 + 7775998
    assert tokens["refresh_issued_at"] == 1000


def test_rejected_code_and_expired_refresh_are_auth_errors():
    import garmin_client
    client, _ = _client({("POST", garmin_client.TOKEN_URL): FakeResponse(400)})
    for call in (lambda: client.exchange_code("C", "V", "u"), lambda: client.refresh("RT")):
        try:
            call()
        except garmin_client.GarminAuthError:
            pass
        else:
            raise AssertionError("ошибка обмена не замечена")


def test_unreachable_garmin_is_a_garmin_error():
    import httpx
    import garmin_client
    client, _ = _client({("GET", garmin_client.USER_API): httpx.ConnectError("down")})
    try:
        client.user_id("AT")
    except garmin_client.GarminError as exc:
        assert not isinstance(exc, garmin_client.GarminAuthError)
    else:
        raise AssertionError


def test_user_calls_use_bearer_token():
    import garmin_client
    client, http = _client({
        ("GET", garmin_client.USER_API + "/id"): FakeResponse(200, {"userId": "g-1"}),
        ("GET", garmin_client.USER_API + "/permissions"):
            FakeResponse(200, {"permissions": ["ACTIVITY_EXPORT"]}),
        ("DELETE", garmin_client.USER_API + "/registration"): FakeResponse(204),
    })
    assert client.user_id("AT") == "g-1"
    assert client.permissions("AT") == ["ACTIVITY_EXPORT"]
    client.delete_registration("AT")
    assert all(c[2]["headers"]["Authorization"] == "Bearer AT" for c in http.calls)
    assert [c[0] for c in http.calls] == ["GET", "GET", "DELETE"]


def test_only_garmin_https_links_are_downloaded():
    import garmin_client
    assert garmin_client.is_garmin_url("https://apis.garmin.com/wellness-api/rest/x?id=1")
    assert not garmin_client.is_garmin_url("http://apis.garmin.com/x")
    assert not garmin_client.is_garmin_url("https://evil.example/apis.garmin.com/")
    assert not garmin_client.is_garmin_url(None)


def test_kms_cipher_round_trip():
    import base64
    import garmin_client

    def kms(url, kwargs):
        if url.endswith(":encrypt"):
            plain = base64.b64decode(kwargs["json"]["plaintext"])
            return FakeResponse(200, {"ciphertext": base64.b64encode(b"K" + plain).decode()})
        sealed = base64.b64decode(kwargs["json"]["ciphertext"])
        return FakeResponse(200, {"plaintext": base64.b64encode(sealed[1:]).decode()})

    http = FakeHttp({("POST", "https://cloudkms.googleapis.com/v1/projects/p/k"): kms})
    cipher = garmin_client.KmsCipher("projects/p/k", http=http, token=lambda: "GT")
    assert cipher.decrypt(cipher.encrypt(b"secret")) == b"secret"
    assert http.calls[0][2]["headers"]["Authorization"] == "Bearer GT"


def test_task_queue_targets_the_process_route_with_oidc():
    import base64
    import garmin_client
    http = FakeHttp({("POST", "https://cloudtasks.googleapis.com/v2/q"): FakeResponse(200)})
    garmin_client.TaskQueue("q", "tasks@sa", "https://fn.run.app", http=http,
                            token=lambda: "GT").enqueue("20261212-ab")
    request = http.calls[0][2]["json"]["task"]["httpRequest"]
    assert request["url"] == "https://fn.run.app/garmin/tasks/process"
    assert request["oidcToken"] == {"serviceAccountEmail": "tasks@sa",
                                    "audience": "https://fn.run.app"}
    assert json.loads(base64.b64decode(request["body"])) == {"inbox": "20261212-ab"}


# ── Сценарии: режим, подключение, уведомления, удаление, ИИ (3–6) ─────────────

import pytest  # noqa: E402

ADMIN = {"sub": "admin-sub", "email": "aabramov77@gmail.com"}
FIT_BYTES = SYNTHETIC_FIT.read_bytes()          # 3 км, старт 2026-05-01T06:00:00Z
NOW = 1_800_000_000


class FakeGarmin:
    """Заглушка GarminClient: аккаунт g-1, право экспорта, один FIT."""

    def __init__(self):
        self.user = "g-1"
        self.perms = ["ACTIVITY_EXPORT"]
        self.fail_exchange = False
        self.perms_forbidden = False     # 403 на права сразу после токена (13.14)
        self.refresh_rejected = False
        self.unreachable = False
        self.downloads = 0
        self.deleted = 0
        self.refreshed = 0
        self.file = FIT_BYTES

    def _tokens(self, now=NOW):
        return {"access_token": "AT", "access_expires_at": now + 86400,
                "refresh_token": "RT", "refresh_expires_at": now + 90 * 86400,
                "refresh_issued_at": now}

    def exchange_code(self, code, verifier, redirect):
        import garmin_client
        if self.fail_exchange:
            raise garmin_client.GarminAuthError(400)
        return self._tokens()

    def refresh(self, refresh_token):
        import garmin_client
        if self.refresh_rejected:
            raise garmin_client.GarminAuthError(401)
        self.refreshed += 1
        return {**self._tokens(), "refresh_token": f"RT{self.refreshed}"}

    def user_id(self, access):
        return self.user

    def permissions(self, access):
        import garmin_client
        if self.perms_forbidden:
            raise garmin_client.GarminAuthError(403, step="permissions")
        return list(self.perms)

    def delete_registration(self, access):
        import garmin_client
        if self.unreachable:
            raise garmin_client.GarminError(None)
        self.deleted += 1

    def download(self, url, access):
        import garmin_client
        if self.unreachable:
            raise garmin_client.GarminError(None)
        self.downloads += 1
        return self.file


class FakeQueue:
    def __init__(self):
        self.names = []
        self.broken = False

    def enqueue(self, name):
        if self.broken:
            raise RuntimeError("tasks down")
        self.names.append(name)


@pytest.fixture
def gm(patched_api, monkeypatch):
    """Garmin в режиме all с заглушками Garmin, KMS и очереди."""
    import garmin
    svc = garmin.Services(client=FakeGarmin(), cipher=FakeCipher(), queue=FakeQueue(),
                          clock=lambda: NOW)
    monkeypatch.setattr(garmin, "_SERVICES", svc)
    monkeypatch.setattr(garmin, "GARMIN_MODE", "all")
    monkeypatch.setattr(patched_api, "GARMIN_PUSH_KEY", "k" * 40)
    monkeypatch.setattr(patched_api, "GARMIN_CLIENT_ID", "cid")
    return svc


VERIFIER = "v" * 43


def _connect(api, **who):
    return api(FakeRequest("POST", "/garmin/connect",
                           {"code": "CODE", "code_verifier": VERIFIER}), **who)


def _push(api, body, key="k" * 40, client_id="cid"):
    return api(FakeRequest("POST", f"/garmin/push/{key}", json_body=body,
                           headers={"garmin-client-id": client_id}))


def _file_notice(activity_id=7001, kind="RUNNING", user="g-1", file_type="FIT"):
    return {"activityFiles": [{
        "userId": user, "summaryId": f"{activity_id}-file", "fileType": file_type,
        "callbackURL": f"https://apis.garmin.com/wellness-api/rest/activityFile?id={activity_id}",
        "activityType": kind, "startTimeInSeconds": 1777615200, "activityId": activity_id}]}


def _process_all(fake_bucket):
    import garmin
    import garmin_store
    names = [b.name[len(garmin_store.GARMIN_INBOX):-5]
             for b in fake_bucket.list_blobs(prefix=garmin_store.GARMIN_INBOX)]
    return [garmin.process(fake_bucket, n) for n in names]


def _runs(storage_module, fake_bucket, sub=SUB):
    return storage_module.read_runs(fake_bucket, sub)


# 3.2 Режим выпуска

def test_off_mode_hides_everything(api, patched_api, monkeypatch, gm):
    import garmin
    monkeypatch.setattr(garmin, "GARMIN_MODE", "off")
    assert api(FakeRequest("GET", "/garmin"))[1] == 404
    assert _connect(api)[1] == 404
    assert _body(api(FakeRequest("GET", "/me")))["garmin"] is False
    assert _push(api, _file_notice())[1] == 404


def test_admin_mode_is_for_the_admin_only(api, monkeypatch, gm):
    import garmin
    monkeypatch.setattr(garmin, "GARMIN_MODE", "admin")
    assert _body(api(FakeRequest("GET", "/me")))["garmin"] is False
    assert _connect(api)[1] == 404
    assert _body(api(FakeRequest("GET", "/me"), **ADMIN))["garmin"] is True
    assert _connect(api, **ADMIN)[1] == 200


def test_connected_user_keeps_control_after_rollback_to_admin(api, monkeypatch, gm):
    import garmin
    assert _connect(api)[1] == 200
    monkeypatch.setattr(garmin, "GARMIN_MODE", "admin")
    assert _body(api(FakeRequest("GET", "/me")))["garmin"] is True
    assert api(FakeRequest("POST", "/garmin/disconnect"))[1] == 200


# 3.3 Подключение, статус, отключение, согласие

def test_connect_status_has_no_tokens(api, fake_bucket, gm):
    status = _body(_connect(api))
    assert status["status"] == "connected" and status["activity_export"] is True
    assert status["connected_at"] and status["ai_consent"] is False
    raw = api(FakeRequest("GET", "/garmin"))[0]
    assert "AT" not in json.loads(raw).values() and "RT" not in raw and "csecret" not in raw


def test_connect_without_activity_export_is_paused(api, gm):
    gm.client.perms = []
    assert _body(_connect(api))["status"] == "paused"


@pytest.mark.parametrize("body", [{}, {"code": "C"}, {"code": "C", "code_verifier": "short"},
                                  {"code": 5, "code_verifier": VERIFIER}])
def test_connect_validates_input(api, gm, body):
    assert api(FakeRequest("POST", "/garmin/connect", body))[1] == 400


def test_failed_exchange_leaves_it_disconnected(api, gm):
    gm.client.fail_exchange = True
    assert _connect(api)[1] == 502
    assert _body(api(FakeRequest("GET", "/garmin")))["status"] == "not_connected"


# ── Диагностика сбоя подключения (3.5) ───────────────────────────────────────

SECRET_CODE = "CODE-secret-auth-code"
SECRET_VERIFIER = "verifier-secret-" + "x" * 30
SECRET_TOKENS = {**TOKEN_BODY, "access_token": "AT-secret-access", "refresh_token": "RT-secret-refresh"}


def _connect_via_http(api, monkeypatch, gm, routes):
    """Подключение через настоящий GarminClient поверх заглушки HTTP."""
    import garmin_client
    client = garmin_client.GarminClient("cid", "csecret", http=FakeHttp(routes),
                                        clock=lambda: NOW)
    monkeypatch.setattr(gm, "_client", client)
    return api(FakeRequest("POST", "/garmin/connect",
                           {"code": SECRET_CODE, "code_verifier": SECRET_VERIFIER}))


def _assert_no_secrets(text):
    for secret in (SECRET_CODE, SECRET_VERIFIER, "AT-secret-access", "RT-secret-refresh",
                   "csecret"):
        assert secret not in text


def test_rejected_exchange_is_logged_with_step_status_and_error(api, monkeypatch, gm, caplog):
    import garmin_client
    body = {"error": "invalid_grant", "error_description": "code expired"}
    with caplog.at_level("WARNING"):
        response = _connect_via_http(api, monkeypatch, gm, {
            ("POST", garmin_client.TOKEN_URL): FakeResponse(400, body)})
    assert response[1] == 502 and _body(response)["error"] == "garmin_exchange_failed"
    assert _body(api(FakeRequest("GET", "/garmin")))["status"] == "not_connected"
    log = caplog.text
    assert "шаг=token" in log and "статус=400" in log
    assert "error=invalid_grant" in log and "описание=code expired" in log
    _assert_no_secrets(log)
    _assert_no_secrets(json.dumps(_body(response)))


def test_failed_user_id_is_logged_with_its_step(api, monkeypatch, gm, caplog):
    import garmin_client
    with caplog.at_level("WARNING"):
        response = _connect_via_http(api, monkeypatch, gm, {
            ("POST", garmin_client.TOKEN_URL): FakeResponse(200, SECRET_TOKENS),
            ("GET", f"{garmin_client.USER_API}/id"): FakeResponse(503, {"error": "unavailable"})})
    assert response[1] == 502
    log = caplog.text
    assert "шаг=user_id" in log and "статус=503" in log and "error=unavailable" in log
    _assert_no_secrets(log)


def test_garmin_error_text_is_cut_and_body_is_not_kept():
    import garmin_client
    client, _ = _client({("POST", garmin_client.TOKEN_URL): FakeResponse(
        400, {"error": "e" * 500, "error_description": "d" * 500, "access_token": "AT-x"})})
    with pytest.raises(garmin_client.GarminAuthError) as caught:
        client.exchange_code("C", "V", "u")
    exc = caught.value
    assert (exc.step, exc.status) == ("token", 400)
    assert len(exc.error) == len(exc.description) == garmin_client.ERROR_TEXT_MAX
    assert "AT-x" not in repr(vars(exc))


def test_garmin_error_without_json_body_still_has_step():
    import garmin_client

    class NotJson(FakeResponse):
        def json(self):
            raise ValueError("not json")

    client, _ = _client({("GET", f"{garmin_client.USER_API}/permissions"): NotJson(502)})
    with pytest.raises(garmin_client.GarminError) as caught:
        client.permissions("AT")
    assert (caught.value.step, caught.value.status, caught.value.error) == \
        ("permissions", 502, None)


def test_same_garmin_account_for_second_user_is_409(api, gm):
    assert _connect(api)[1] == 200
    other = {"sub": "u2", "email": "two@example.com"}
    response = _connect(api, **other)
    assert response[1] == 409 and _body(response)["error"] == "garmin_account_in_use"
    assert _body(api(FakeRequest("GET", "/garmin")))["status"] == "connected"
    assert _body(api(FakeRequest("GET", "/garmin"), **other))["status"] == "not_connected"


def test_disconnect_keeps_runs_and_deregisters(api, storage_module, fake_bucket, gm):
    _connect(api)
    _push(api, _file_notice())
    _process_all(fake_bucket)
    result = _body(api(FakeRequest("POST", "/garmin/disconnect")))
    assert result["status"] == "disconnected" and result["garmin_unreachable"] is False
    assert gm.client.deleted == 1
    assert len(_runs(storage_module, fake_bucket)) == 1
    import garmin_store
    assert garmin_store.read_credentials(fake_bucket, SUB, gm.cipher) is None
    assert garmin_store.garmin_user_sub(fake_bucket, "g-1") is None


def test_disconnect_when_garmin_is_unreachable(api, gm):
    _connect(api)
    gm.client.unreachable = True
    result = _body(api(FakeRequest("POST", "/garmin/disconnect")))
    assert result["status"] == "disconnected" and result["garmin_unreachable"] is True


def test_ai_consent_toggle(api, fake_bucket, gm):
    import garmin_store
    for granted in (True, False):
        status = _body(api(FakeRequest("POST", "/garmin/ai-consent", {"granted": granted})))
        assert status["ai_consent"] is granted
    history = garmin_store.consent_history(fake_bucket, SUB)
    assert [h["granted"] for h in history] == [True, False]
    assert history[0]["policy_revision"]
    assert api(FakeRequest("POST", "/garmin/ai-consent", {"granted": "yes"}))[1] == 400


# 3.4 Продление refresh-токена

def test_old_refresh_token_is_renewed(fake_bucket, gm):
    import garmin
    import garmin_store
    garmin.connect(fake_bucket, SUB, "C", VERIFIER, gm)
    assert garmin.renew_refresh_if_old(fake_bucket, SUB, gm) is False
    gm.clock = lambda: NOW + 31 * 86400
    assert garmin.renew_refresh_if_old(fake_bucket, SUB, gm) is True
    assert garmin_store.read_credentials(fake_bucket, SUB, gm.cipher)["refresh_token"] == "RT1"


def test_rejected_refresh_means_needs_reconnect(fake_bucket, gm):
    import garmin
    garmin.connect(fake_bucket, SUB, "C", VERIFIER, gm)
    gm.clock = lambda: NOW + 2 * 86400              # access истёк
    gm.client.refresh_rejected = True
    with pytest.raises(garmin.GarminAuthError):
        garmin._access_token(fake_bucket, SUB, gm)
    assert garmin.status(fake_bucket, SUB)["status"] == "needs_reconnect"


def test_expired_refresh_shows_needs_reconnect(fake_bucket, gm):
    import garmin
    garmin.connect(fake_bucket, SUB, "C", VERIFIER, gm)
    assert garmin.status(fake_bucket, SUB, now=NOW + 91 * 86400)["status"] == "needs_reconnect"


# 4.1 Приём уведомлений

def test_push_without_key_or_client_id_is_404(api, fake_bucket, gm):
    import garmin_store
    assert _push(api, _file_notice(), key="x" * 40)[1] == 404
    assert _push(api, _file_notice(), client_id="other")[1] == 404
    assert api(FakeRequest("GET", "/garmin/push/" + "k" * 40))[1] == 404
    assert not fake_bucket.list_blobs(prefix=garmin_store.GARMIN_INBOX)
    assert gm.queue.names == []


def test_push_is_saved_and_queued(api, fake_bucket, gm):
    response = _push(api, {**_file_notice(), "deregistrations": [{"userId": "g-9"}],
                           "dailies": [{"userId": "g-1"}]})
    assert response[1] == 200 and _body(response)["accepted"] == 2
    assert len(gm.queue.names) == 2


def test_failed_enqueue_keeps_the_item_for_the_next_push(api, fake_bucket, gm, monkeypatch):
    import garmin
    import garmin_store
    gm.queue.broken = True
    assert _push(api, _file_notice())[1] == 200
    assert len(fake_bucket.list_blobs(prefix=garmin_store.GARMIN_INBOX)) == 1
    gm.queue.broken = False
    monkeypatch.setattr(garmin, "GARMIN_INBOX_RETRY_SEC", -1)   # всё уже «старое»
    _push(api, {"deregistrations": [{"userId": "g-9"}]})
    assert len(gm.queue.names) == 2


# 4.2 Разбор задачей

def test_task_route_requires_the_queue_token(api, patched_api, fake_bucket, gm, monkeypatch):
    _push(api, {"deregistrations": [{"userId": "g-9"}]})
    name = gm.queue.names[0]
    request = FakeRequest("POST", "/garmin/tasks/process", {"inbox": name})
    assert api(request)[1] == 404
    monkeypatch.setattr(patched_api, "verify_task_token", lambda r: True)
    response = api(request)
    assert response[1] == 200 and _body(response)["outcome"] == "unknown_user"


def test_deregistration_and_permission_changes(api, fake_bucket, gm):
    import garmin_store
    _connect(api)
    _push(api, {"userPermissionsChange": [{"userId": "g-1", "permissions": []}]})
    _process_all(fake_bucket)
    assert garmin_store.read_connection(fake_bucket, SUB)["status"] == "paused"
    _push(api, {"userPermissionsChange": [{"userId": "g-1",
                                           "permissions": ["ACTIVITY_EXPORT"]}]})
    _process_all(fake_bucket)
    assert garmin_store.read_connection(fake_bucket, SUB)["status"] == "connected"
    _push(api, {"deregistrations": [{"userId": "g-1"}]})
    _process_all(fake_bucket)
    assert garmin_store.read_connection(fake_bucket, SUB)["status"] == "disconnected"
    assert garmin_store.read_credentials(fake_bucket, SUB, gm.cipher) is None
    assert [h["status"] for h in garmin_store.connection_history(fake_bucket, SUB)] == \
        ["connected", "paused", "connected", "disconnected"]


# 4.3 Файл активности → пробежка

def test_running_activity_becomes_a_run(api, storage_module, fake_bucket, gm, monkeypatch):
    import garmin
    import garmin_store
    asked = []
    # Привязка к плану — та же, что у ручной пробежки: plan_for_date по дате.
    monkeypatch.setattr(garmin, "plan_for_date",
                        lambda bucket, sub, index, day: asked.append(day) or "plan-1")
    _connect(api)
    _push(api, _file_notice())
    assert _process_all(fake_bucket) == ["created"]
    run = _runs(storage_module, fake_bucket)[0]
    assert (run["source"], run["garmin_activity_id"]) == ("garmin", "7001")
    assert (run["date"], run["dist"], run["type"], run["feel"]) == ("2026-05-01", 3.0,
                                                                   "easy", None)
    assert run["details_available"] is True and run["start_time"] == "2026-05-01T06:00:00Z"
    assert run["plan_id"] == "plan-1" and asked == ["2026-05-01"]
    assert storage_module.read_run_details(fake_bucket, SUB, run["id"])["laps"]
    assert not fake_bucket.list_blobs(prefix=garmin_store.GARMIN_INBOX)
    assert not fake_bucket.list_blobs(prefix=f"tmp/garmin/{SUB}/")


@pytest.mark.parametrize("recent,expected", [(10.1, "long"), (15.3, "easy")])
def test_garmin_long_day(api, storage_module, fake_bucket, gm, recent, expected):
    storage_module.write_athlete_version(fake_bucket, SUB, {"long_run_day": "sun"})
    storage_module.save_run(fake_bucket, SUB, dict(id=11, date="2026-12-17", dist=recent))
    gm.client.file = fit_generator().build_sunday_run()
    _connect(api)
    _push(api, _file_notice())
    assert _process_all(fake_bucket) == ["created"]
    run = next(r for r in _runs(storage_module, fake_bucket) if r.get("source") == "garmin")
    assert (run["date"], run["dist"], run["type"]) == ("2026-12-20", 15.2, expected)


@pytest.mark.parametrize("fail", [False, True])
def test_garmin_intervals(api, storage_module, fake_bucket, gm, monkeypatch, caplog, fail):
    import garmin
    gm.client.file = fit_generator().build_workout("treadmill")
    if fail:
        monkeypatch.setattr(garmin, "guess_type", lambda *args: 1 / 0)
    _connect(api)
    _push(api, _file_notice())
    assert _process_all(fake_bucket) == ["created"]
    run = _runs(storage_module, fake_bucket)[0]
    assert run["type"] == ("easy" if fail else "interval")
    assert run["feel"] is None and run["indoor"] == "treadmill"
    if fail:
        assert "определить тип" in caplog.text


def _with_device(name):
    notice = _file_notice()
    notice["activityFiles"][0]["deviceName"] = name
    return notice


@pytest.mark.parametrize("name, expected", [
    ("Forerunner 965", "Forerunner 965"),
    ("  Garmin   fenix 8 ", "Garmin fenix 8"),
    ("X" * 120, "X" * 80),
    ("   ", None),
    (None, None),
    (42, None),
])
def test_run_keeps_the_device_model(api, storage_module, fake_bucket, gm, name, expected):
    """garmin-brand-attribution, решение 1: модель для «Garmin [модель]»."""
    _connect(api)
    _push(api, _with_device(name) if name is not None else _file_notice())
    assert _process_all(fake_bucket) == ["created"]
    run = _runs(storage_module, fake_bucket)[0]
    assert run.get("device") == expected


def test_device_model_survives_an_edit(api, storage_module, fake_bucket, gm):
    _connect(api)
    _push(api, _with_device("Forerunner 965"))
    _process_all(fake_bucket)
    run = _runs(storage_module, fake_bucket)[0]
    storage_module.save_run(fake_bucket, SUB, {**run, "notes": "правка"},
                            base_version=run["version"], change_reason="правка")
    assert _runs(storage_module, fake_bucket)[0]["device"] == "Forerunner 965"


@pytest.mark.parametrize("run, expected", [
    ({"source": "garmin", "device": "Forerunner 965"}, "Garmin Forerunner 965"),
    ({"source": "garmin", "device": "Garmin Fenix 8"}, "Garmin Fenix 8"),
    ({"source": "garmin", "device": "garmin edge 540"}, "garmin edge 540"),
    ({"source": "garmin", "device": "  "}, "Garmin"),
    ({"source": "garmin", "device": None}, "Garmin"),
    ({"source": "garmin"}, "Garmin"),
    ({"source": "manual", "device": "Forerunner 965"}, None),
    ({}, None),
    (None, None),
])
def test_source_label_follows_the_brand_rule(run, expected):
    """garmin-attribution-coach-runs, решение 1: подпись «Garmin [модель]»
    на сервере; те же примеры проверяет app.js в test_frontend_sanity."""
    import garmin
    assert garmin.source_label(run) == expected


@pytest.mark.parametrize("notice", [_file_notice(kind="CYCLING"),
                                    _file_notice(file_type="GPX"),
                                    _file_notice(user="g-unknown")])
def test_other_activities_make_no_run(api, storage_module, fake_bucket, gm, notice):
    _connect(api)
    _push(api, notice)
    _process_all(fake_bucket)
    assert _runs(storage_module, fake_bucket) == []
    assert gm.client.downloads == 0


def test_paused_user_gets_no_run(api, storage_module, fake_bucket, gm):
    gm.client.perms = []
    _connect(api)
    _push(api, _file_notice())
    assert _process_all(fake_bucket) == ["skipped_status"]
    assert _runs(storage_module, fake_bucket) == []


def test_repeated_notice_makes_one_run(api, storage_module, fake_bucket, gm):
    _connect(api)
    _push(api, _file_notice())
    _process_all(fake_bucket)
    _push(api, _file_notice())
    assert _process_all(fake_bucket) == ["already"]
    assert len(_runs(storage_module, fake_bucket)) == 1
    assert gm.client.downloads == 1


def test_retry_after_failure_uses_the_staged_file(api, storage_module, fake_bucket, gm,
                                                  monkeypatch):
    import garmin
    _connect(api)
    _push(api, _file_notice())
    real_save = garmin.save_run
    monkeypatch.setattr(garmin, "save_run", lambda *a, **k: (_ for _ in ()).throw(
        RuntimeError("сбой записи")))
    with pytest.raises(RuntimeError):
        _process_all(fake_bucket)
    monkeypatch.setattr(garmin, "save_run", real_save)
    assert _process_all(fake_bucket) == ["created"]
    assert gm.client.downloads == 1
    assert len(_runs(storage_module, fake_bucket)) == 1


def test_unreachable_garmin_is_retried(api, fake_bucket, gm):
    """Временный сбой — задача повторится, элемент очереди на месте. Битый
    FIT, наоборот, отбрасывается (13.7, test_unparseable_fit_is_dropped…)."""
    import garmin_store
    _connect(api)
    gm.client.unreachable = True
    _push(api, _file_notice())
    with pytest.raises(Exception):
        _process_all(fake_bucket)
    assert len(fake_bucket.list_blobs(prefix=garmin_store.GARMIN_INBOX)) == 1


def _manual(api, **fields):
    run = {"id": fields.pop("id", 1), "date": "2026-05-01", "dist": 3.0, "type": "easy",
           "time": "15:00", "pace": "5:00", "hr": 150, "feel": "good", "notes": "", **fields}
    assert api(FakeRequest("POST", "/", run))[1] == 201


def test_manual_fit_within_two_minutes_is_a_duplicate(api, storage_module, fake_bucket, gm):
    _connect(api)
    storage_module.save_run(fake_bucket, SUB, {"id": 1, "date": "2026-05-01", "dist": 3.0})
    # Время старта ручного FIT с другого устройства — на 28 с раньше.
    import storage
    storage.update_json(fake_bucket, storage.p_runs(SUB), lambda e: e[0].update(
        start_time="2026-05-01T05:59:32Z") or True, list)
    _push(api, _file_notice())
    assert _process_all(fake_bucket) == ["matched"]
    assert len(_runs(storage_module, fake_bucket)) == 1


def test_manual_entry_same_day_is_a_possible_duplicate(api, storage_module, fake_bucket, gm):
    _connect(api)
    _manual(api, dist=2.95)
    _push(api, _file_notice())
    _process_all(fake_bucket)
    garmin_run = next(r for r in _runs(storage_module, fake_bucket) if r.get("source"))
    assert garmin_run["possible_duplicate_of"] == 1


def test_two_runs_a_day_are_not_flagged(api, storage_module, fake_bucket, gm):
    _connect(api)
    _manual(api, dist=8.0)
    _push(api, _file_notice())
    _process_all(fake_bucket)
    garmin_run = next(r for r in _runs(storage_module, fake_bucket) if r.get("source"))
    assert "possible_duplicate_of" not in garmin_run


# 5 Удаление данных из Garmin

def test_erase_removes_garmin_runs_and_keeps_manual(api, storage_module, fake_bucket, gm):
    _connect(api)
    _manual(api, id=1, date="2026-04-20", dist=5.0)
    _push(api, _file_notice())
    _process_all(fake_bucket)
    garmin_run = next(r for r in _runs(storage_module, fake_bucket) if r.get("source"))
    # Правка спортсмена и скрытие — ещё две версии пробежки из Garmin.
    assert api(FakeRequest("POST", "/", {**garmin_run, "notes": "легко",
                                         "base_version": 1}))[1] == 201
    api(FakeRequest("DELETE", "/", args={"id": str(garmin_run["id"])}))
    assert api(FakeRequest("POST", "/garmin/erase", {}))[1] == 400
    result = _body(api(FakeRequest("POST", "/garmin/erase", {"confirm": "erase"})))
    assert result["erased"]["runs"] == 1
    assert [r["id"] for r in _runs(storage_module, fake_bucket)] == [1]
    assert not [k for k in fake_bucket._store if f"/runs/{garmin_run['id']}/" in k]
    assert not [k for k in fake_bucket._store if k.startswith(f"users/{SUB}/garmin/")]
    assert storage_module.read_run_history(fake_bucket, SUB, 1)
    audit = [json.loads(v) for k, v in fake_bucket._store.items()
             if k.startswith(f"users/{SUB}/audit/garmin-erase-")]
    assert len(audit) == 1 and audit[0]["counts"]["runs"] == 1
    assert "g-1" not in json.dumps(audit) and "7001" not in json.dumps(audit)
    again = _body(api(FakeRequest("POST", "/garmin/erase", {"confirm": "erase"})))
    assert again["erased"]["runs"] == 0                    # повтор безопасен
    assert _body(api(FakeRequest("GET", "/garmin")))["status"] == "not_connected"


def test_admin_erase_route(api, fake_bucket, gm):
    _connect(api)
    body = {"sub": SUB, "confirm": "erase"}
    assert api(FakeRequest("POST", "/admin/users/garmin-erase", body))[1] == 403
    assert api(FakeRequest("POST", "/admin/users/garmin-erase", {"sub": SUB}), **ADMIN)[1] == 400
    response = api(FakeRequest("POST", "/admin/users/garmin-erase", body), **ADMIN)
    assert response[1] == 200
    import garmin_store
    assert garmin_store.read_connection(fake_bucket, SUB) is None


def test_erase_cleans_ai_replies_and_tagged_memory(ai_coach_store_module, fake_bucket, gm):
    import garmin
    acs = ai_coach_store_module
    thread = acs.create_ai_thread(fake_bucket, SUB, "Разбор")
    plain = acs.append_ai_message(fake_bucket, SUB, thread["id"], "ai", "без Garmin",
                                  {"garmin_data": False})
    tainted = acs.append_ai_message(fake_bucket, SUB, thread["id"], "ai", "с Garmin",
                                    {"garmin_data": True})
    acs.write_ai_memory(fake_bucket, SUB, [{"op": "add", "kind": "health",
                                            "text": "колено в порядке"}], "athlete")
    acs.write_ai_memory(fake_bucket, SUB, [{"op": "add", "kind": "health",
                                            "text": "болит ахилл справа"}], "ai",
                        garmin=True)
    garmin.erase(fake_bucket, SUB, author="runner@example.com", svc=gm)
    ids = [m["id"] for m in acs.read_ai_messages(fake_bucket, SUB, thread["id"])]
    assert plain["id"] in ids and tainted["id"] not in ids
    doc, version = acs.read_ai_memory(fake_bucket, SUB)
    assert [f["text"] for f in acs.memory_facts(doc)] == ["колено в порядке"]
    history = acs.read_ai_memory_history(fake_bucket, SUB)
    assert [h["version"] for h in history] == [version, 1]
    assert not any("ахилл" in v.decode() for k, v in fake_bucket._store.items()
                   if "/ai_coach/" in k)


# 6 ИИ-тренер

def _seed_garmin_run(storage_module, fake_bucket, run_id=7, date="2026-05-01"):
    storage_module.save_run(fake_bucket, SUB, {"id": run_id, "date": date, "dist": 12.0,
                                               "type": "easy"},
                            origin={"source": "garmin", "garmin_activity_id": "1"})


def test_context_without_permission_has_no_garmin_runs(storage_module, ai_coach_store_module,
                                                       fake_bucket):
    _seed_garmin_run(storage_module, fake_bucket)
    storage_module.save_run(fake_bucket, SUB, {"id": 3, "date": "2026-05-02", "dist": 5.0})
    turn = ai_coach_store_module.build_ai_turn(fake_bucket, SUB, {"run_id": None}, [],
                                               garmin_ok=False)
    assert [r["id"] for r in turn["ctx"]["last_runs"]] == [3]
    assert turn["garmin_data"] is False and turn["garmin_excluded"] is True
    assert ai_coach_store_module.GARMIN_MEMORY_NOTE not in turn["instructions"]
    allowed = ai_coach_store_module.build_ai_turn(fake_bucket, SUB, {"run_id": None}, [],
                                                  garmin_ok=True)
    assert sorted(r["id"] for r in allowed["ctx"]["last_runs"]) == [3, 7]
    assert allowed["garmin_data"] is True and allowed["garmin_excluded"] is False
    assert ai_coach_store_module.GARMIN_MEMORY_NOTE in allowed["instructions"]


@pytest.mark.parametrize("provider,consent,ok,reason", [
    ("deepseek", True, False, "provider"), ("openai", False, False, "consent"),
    ("anthropic", True, True, None), ("openai", True, True, None)])
def test_ai_permission(fake_bucket, garmin_store_module, provider, consent, ok, reason):
    import garmin
    if consent:
        garmin_store_module.write_consent(fake_bucket, SUB, True, "2026-12-12", "athlete")
    assert garmin.ai_permission(fake_bucket, SUB, provider) == (ok, reason)


@pytest.fixture
def llm(patched_api, fake_bucket, monkeypatch):
    calls = []

    def fake(provider, model, api_key, system_prompt, user_prompt, effort=None, history=None):
        calls.append(system_prompt)
        return {"text": json.dumps({"reply": "Ок.", "memory": {"add": [
            {"kind": "health", "text": "болит ахилл справа"}]}}, ensure_ascii=False),
            "input_tokens": 1, "output_tokens": 1}

    monkeypatch.setattr(patched_api, "call_llm", fake)
    return calls


def _thread(api):
    return _body(api(FakeRequest("POST", "/ai-coach/threads", {"title": "Разбор"})))["thread"]


def test_garmin_intervals_in_coach_prompt(api, patched_api, storage_module, garmin_store_module,
                                         fake_bucket, gm, llm):
    cell = "13 км: 3 км разм., 4×2 км по 4:38–4:42 (пульс 162–168), пауза 2:00, заминка"
    plan = patched_api.create_plan(fake_bucket, SUB, {"race_name": "HM", "plan_start": "2026-11-30"})
    patched_api.save_plan_weeks(fake_bucket, SUB, plan["id"], [
        {"w": 1, "start": "30.11", "type": "dev", "tue": cell}], "seed")
    gm.client.file = fit_generator().build_workout()
    _connect(api)
    _push(api, _file_notice())
    assert _process_all(fake_bucket) == ["created"]
    run = _runs(storage_module, fake_bucket)[0]
    assert run["plan_id"] == plan["id"]
    patched_api.write_llm_config_version(fake_bucket, "anthropic", "claude-test", "sk-test")
    garmin_store_module.write_consent(fake_bucket, SUB, True, "2026-12-12", "athlete")
    thread = _thread(api)
    response = api(FakeRequest("POST", f"/ai-coach/threads/{thread['id']}/messages",
                               {"text": "Как пробежка?", "run_id": run["id"]}))
    assert response[1] in (200, 201)
    prompt, = llm
    assert "Тренировка 2026-12-01, интервалы" in prompt and "не указал" in prompt
    assert cell in prompt and "повторов 4 из 4" in prompt
    assert prompt.count("быстрее цели на 3 с/км") == prompt.count("пульс 167/175 (в цели)") == 4
    assert all(term not in prompt for term in ("HR-drift:", "Темп по половинам", "ощ:хорошо"))


def test_attaching_garmin_run_without_consent_is_409(api, patched_api, storage_module,
                                                     fake_bucket, llm):
    patched_api.write_llm_config_version(fake_bucket, "openai", "gpt-test", "sk-test")
    _seed_garmin_run(storage_module, fake_bucket)
    thread = _thread(api)
    response = api(FakeRequest("POST", f"/ai-coach/threads/{thread['id']}/messages",
                               {"text": "Как пробежка?", "run_id": 7}))
    assert response[1] == 409 and _body(response)["error"] == "garmin_ai_not_allowed"
    assert patched_api.read_advice_usage(fake_bucket, SUB).get("count", 0) == 0
    assert llm == []


def test_turn_without_consent_is_marked_and_memory_untagged(api, patched_api, storage_module,
                                                            ai_coach_store_module,
                                                            fake_bucket, llm):
    patched_api.write_llm_config_version(fake_bucket, "openai", "gpt-test", "sk-test")
    _seed_garmin_run(storage_module, fake_bucket)
    thread = _thread(api)
    body = _body(api(FakeRequest("POST", f"/ai-coach/threads/{thread['id']}/messages",
                                 {"text": "Как неделя?"})))
    assert body["garmin_excluded"] == {"reason": "consent"}
    assert body["messages"][1]["garmin_data"] is False
    assert body["messages"][1]["garmin_excluded"] == "consent"
    doc, _ = ai_coach_store_module.read_ai_memory(fake_bucket, SUB)
    assert not any(f.get("garmin") for f in doc["facts"])


def test_turn_with_garmin_data_tags_reply_and_memory(api, patched_api, storage_module,
                                                     ai_coach_store_module, garmin_store_module,
                                                     fake_bucket, llm):
    patched_api.write_llm_config_version(fake_bucket, "anthropic", "claude-test", "sk-test")
    garmin_store_module.write_consent(fake_bucket, SUB, True, "2026-12-12", "athlete")
    _seed_garmin_run(storage_module, fake_bucket)
    thread = _thread(api)
    body = _body(api(FakeRequest("POST", f"/ai-coach/threads/{thread['id']}/messages",
                                 {"text": "Как пробежка?", "run_id": 7})))
    assert "garmin_excluded" not in body
    assert body["messages"][1]["garmin_data"] is True
    doc, _ = ai_coach_store_module.read_ai_memory(fake_bucket, SUB)
    assert [f.get("garmin") for f in doc["facts"]] == [True]
    assert ai_coach_store_module.GARMIN_MEMORY_NOTE.strip()[:30] in llm[0]



# ── 10.1 Права приходят позже токена (решение 13.14) ─────────────────────────

def _perm_notice(perms, user="g-1"):
    return {"userPermissionsChange": [{"userId": user, "permissions": perms}]}


def test_forbidden_permissions_after_token_mean_pending(api, fake_bucket, gm):
    import garmin_store
    gm.client.perms_forbidden = True
    response = _connect(api)
    assert response[1] == 200 and _body(response)["status"] == "pending"
    assert garmin_store.garmin_user_sub(fake_bucket, "g-1") == SUB
    assert garmin_store.read_credentials(fake_bucket, SUB, gm.cipher)
    # Garmin всё ещё не отдаёт права — статус ждёт
    assert _body(api(FakeRequest("GET", "/garmin")))["status"] == "pending"
    # уведомление о смене прав переводит в connected
    assert _push(api, _perm_notice(["ACTIVITY_EXPORT"]))[1] == 200
    _process_all(fake_bucket)
    gm.client.perms_forbidden = False
    assert _body(api(FakeRequest("GET", "/garmin")))["status"] == "connected"


def test_status_request_resolves_pending(api, fake_bucket, gm):
    import garmin_store
    gm.client.perms_forbidden = True
    _connect(api)
    gm.client.perms_forbidden = False
    body = _body(api(FakeRequest("GET", "/garmin")))
    assert body["status"] == "connected" and body["activity_export"] is True
    conn = garmin_store.read_connection(fake_bucket, SUB)
    assert (conn["version"], conn["created_by"]) == (2, "garmin")


def test_pending_skips_activity_files(api, storage_module, fake_bucket, gm):
    gm.client.perms_forbidden = True
    _connect(api)
    _push(api, _file_notice())
    assert _process_all(fake_bucket) == ["skipped_status"]
    assert _runs(storage_module, fake_bucket) == []


def test_other_permission_errors_still_fail_connect(api, gm):
    import garmin_client

    def broken(access):
        raise garmin_client.GarminError(500, step="permissions")

    gm.client.permissions = broken
    assert _connect(api)[1] == 502
    assert _body(api(FakeRequest("GET", "/garmin")))["status"] == "not_connected"


# ── 10.2 Смена аккаунта Garmin (решение 13.9) ────────────────────────────────

def test_switch_to_another_account_ignores_the_old_one(api, storage_module, fake_bucket, gm):
    import garmin_store
    assert _connect(api)[1] == 200                     # аккаунт g-1
    gm.client.user = "g-2"
    assert _connect(api)[1] == 200                     # аккаунт g-2
    assert garmin_store.garmin_user_sub(fake_bucket, "g-1") is None
    assert garmin_store.garmin_user_sub(fake_bucket, "g-2") == SUB
    _push(api, _file_notice(user="g-1"))
    _push(api, _perm_notice([], user="g-1"))
    _push(api, {"deregistrations": [{"userId": "g-1"}]})
    assert sorted(_process_all(fake_bucket)) == ["unknown_user"] * 3
    assert _runs(storage_module, fake_bucket) == []
    assert _body(api(FakeRequest("GET", "/garmin")))["status"] == "connected"


def test_old_account_map_pointing_to_us_is_ignored(api, fake_bucket, gm):
    """Сбой после записи нового подключения, но до освобождения старого
    аккаунта: карта g-1 ещё ведёт к нам, уведомления о g-1 не трогают g-2."""
    import garmin_store
    _connect(api)
    gm.client.user = "g-2"
    _connect(api)
    garmin_store.claim_garmin_user(fake_bucket, "g-1", SUB)   # «не успели освободить»
    _push(api, {"deregistrations": [{"userId": "g-1"}]})
    assert _process_all(fake_bucket) == ["unknown_user"]
    assert _body(api(FakeRequest("GET", "/garmin")))["status"] == "connected"


def test_failed_save_keeps_the_previous_account(api, fake_bucket, gm, monkeypatch):
    import garmin_store
    _connect(api)
    gm.client.user = "g-2"

    def broken(data):
        raise RuntimeError("kms down")

    monkeypatch.setattr(gm.cipher, "encrypt", broken)
    assert _connect(api)[1] == 500
    assert garmin_store.garmin_user_sub(fake_bucket, "g-1") == SUB
    assert garmin_store.read_connection(fake_bucket, SUB)["garmin_user_id"] == "g-1"



# ── 10.3 Токены: параллельный refresh и неизвестный срок (13.8, 13.11) ───────

def test_refresh_rejected_after_parallel_rotation_uses_new_tokens(api, fake_bucket, gm):
    import garmin
    import garmin_client
    import garmin_store
    _connect(api)
    stale = garmin_store.read_credentials(fake_bucket, SUB, gm.cipher)

    def rotated_by_other_task(refresh_token):
        # параллельная задача успела обновить токены, Garmin отверг старый refresh
        garmin_store.save_credentials(fake_bucket, SUB,
                                      {**stale, "access_token": "AT2", "refresh_token": "RT2"},
                                      gm.cipher)
        raise garmin_client.GarminAuthError(400, step="refresh")

    gm.client.refresh = rotated_by_other_task
    fresh = garmin._refresh(fake_bucket, SUB, stale, gm)
    assert fresh["access_token"] == "AT2"
    assert garmin_store.read_connection(fake_bucket, SUB)["status"] == "connected"


def test_refresh_rejected_for_current_token_needs_reconnect(api, fake_bucket, gm):
    import garmin
    import garmin_client
    import garmin_store
    _connect(api)
    current = garmin_store.read_credentials(fake_bucket, SUB, gm.cipher)
    gm.client.refresh_rejected = True
    with pytest.raises(garmin_client.GarminAuthError):
        garmin._refresh(fake_bucket, SUB, current, gm)
    assert garmin_store.read_connection(fake_bucket, SUB)["status"] == "needs_reconnect"


def test_token_response_without_refresh_lifetime_is_not_expired():
    import garmin_client
    body = {k: v for k, v in TOKEN_BODY.items() if k != "refresh_token_expires_in"}
    client, _ = _client({("POST", garmin_client.TOKEN_URL): FakeResponse(200, body)})
    tokens = client.exchange_code("C", "V", "u")
    assert tokens["refresh_expires_at"] is None


def test_unknown_refresh_lifetime_keeps_connected(api, fake_bucket, gm, monkeypatch):
    tokens = gm.client._tokens()
    monkeypatch.setattr(gm.client, "_tokens", lambda now=NOW: {**tokens, "refresh_expires_at": None})
    _connect(api)
    assert _body(api(FakeRequest("GET", "/garmin")))["status"] == "connected"



# ── 10.4 Отключение и удаление при сбое KMS или Garmin (13.4) ────────────────

def _kms_failures():
    import httpx
    import garmin_client
    return [httpx.ReadTimeout("kms timeout"),
            garmin_client.GarminError(400, "kms decrypt failed"),
            ValueError("corrupted ciphertext")]


@pytest.mark.parametrize("failure", range(3))
def test_disconnect_survives_kms_failure(api, fake_bucket, gm, monkeypatch, failure):
    import garmin_store
    _connect(api)
    error = _kms_failures()[failure]

    def broken(data):
        raise error

    monkeypatch.setattr(gm.cipher, "decrypt", broken)
    result = _body(api(FakeRequest("POST", "/garmin/disconnect")))
    assert result["status"] == "disconnected" and result["garmin_unreachable"] is True
    assert garmin_store.garmin_user_sub(fake_bucket, "g-1") is None
    assert not fake_bucket.blob(f"users/{SUB}/garmin/credentials.json").exists()


@pytest.mark.parametrize("failure", range(3))
def test_erase_survives_kms_failure(api, storage_module, fake_bucket, gm, monkeypatch, failure):
    _connect(api)
    _push(api, _file_notice())
    _process_all(fake_bucket)
    assert len(_runs(storage_module, fake_bucket)) == 1
    error = _kms_failures()[failure]

    def broken(data):
        raise error

    monkeypatch.setattr(gm.cipher, "decrypt", broken)
    response = api(FakeRequest("POST", "/garmin/erase", {"confirm": "erase"}))
    assert response[1] == 200 and _body(response)["garmin_unreachable"] is True
    assert _runs(storage_module, fake_bucket) == []
    assert not list(fake_bucket.list_blobs(prefix=f"users/{SUB}/garmin/"))



# ── 10.5 Неисправимое уведомление (13.7) ─────────────────────────────────────

def test_task_has_a_name_and_duplicate_enqueue_is_not_an_error():
    import garmin_client
    http = FakeHttp({("POST", "https://cloudtasks.googleapis.com/v2/q"): FakeResponse(200)})
    queue = garmin_client.TaskQueue("q", "tasks@sa", "https://fn.run.app", http=http,
                                    token=lambda: "GT")
    assert queue.enqueue("20261212-ab") is True
    assert http.calls[0][2]["json"]["task"]["name"] == "q/tasks/20261212-ab"
    http.routes = {("POST", "https://cloudtasks.googleapis.com/v2/q"): FakeResponse(409)}
    assert queue.enqueue("20261212-ab") is False


def _inbox(fake_bucket):
    import garmin_store
    return list(fake_bucket.list_blobs(prefix=garmin_store.GARMIN_INBOX))


def test_unparseable_fit_is_dropped_not_retried(api, storage_module, fake_bucket, gm, caplog):
    _connect(api)
    gm.client.file = b"not a fit file"
    _push(api, _file_notice())
    with caplog.at_level("WARNING"):
        assert _process_all(fake_bucket) == ["skipped_broken"]
    assert "не разбирается" in caplog.text
    assert _inbox(fake_bucket) == []
    assert not list(fake_bucket.list_blobs(prefix="tmp/garmin/"))
    assert _runs(storage_module, fake_bucket) == []


@pytest.mark.parametrize("status", [403, 404])
def test_refused_file_is_dropped(api, fake_bucket, gm, status):
    import garmin_client
    _connect(api)
    error_class = garmin_client.GarminAuthError if status == 403 else garmin_client.GarminError

    def refused(url, access):
        raise error_class(status, step="download")

    gm.client.download = refused
    _push(api, _file_notice())
    assert _process_all(fake_bucket) == ["file_unavailable"]
    assert _inbox(fake_bucket) == []


def test_transient_failure_is_retried_until_the_limit(api, patched_api, fake_bucket, gm,
                                                      monkeypatch):
    _connect(api)
    gm.client.unreachable = True                     # Garmin не отвечает на загрузку
    _push(api, _file_notice())
    name = gm.queue.names[-1]
    monkeypatch.setattr(patched_api, "verify_task_token", lambda r: True)

    def task(retries):
        return api(FakeRequest("POST", "/garmin/tasks/process", {"inbox": name},
                               headers={"X-CloudTasks-TaskRetryCount": str(retries)}))

    with pytest.raises(Exception):                   # 500 в Cloud Run: повтор
        task(3)
    assert len(_inbox(fake_bucket)) == 1
    response = task(20)
    assert response[1] == 200 and _body(response)["outcome"] == "gave_up"
    assert _inbox(fake_bucket) == []



# ── 10.6 Временные копии FIT (13.5) ──────────────────────────────────────────

def _garmin_tmp(fake_bucket):
    return [b.name for b in fake_bucket.list_blobs(prefix=f"tmp/{SUB}/garmin-")]


def test_failed_save_drops_the_temporary_copy(api, fake_bucket, gm, monkeypatch):
    import garmin
    _connect(api)
    _push(api, _file_notice())

    def broken(*args, **kwargs):
        raise RuntimeError("gcs down")

    monkeypatch.setattr(garmin, "save_run", broken)
    with pytest.raises(RuntimeError):
        _process_all(fake_bucket)
    assert _garmin_tmp(fake_bucket) == []
    assert len(_inbox(fake_bucket)) == 1          # задача повторится


def test_saved_run_leaves_no_temporary_copy(api, storage_module, fake_bucket, gm):
    _connect(api)
    _push(api, _file_notice())
    assert _process_all(fake_bucket) == ["created"]
    assert _garmin_tmp(fake_bucket) == []
    assert len(_runs(storage_module, fake_bucket)) == 1


def test_erase_drops_leftover_temporary_copies(api, fake_bucket, gm):
    _connect(api)
    fake_bucket.blob(f"tmp/{SUB}/garmin-1800000000-abcd1234/activity.fit").upload_from_string(b"x")
    fake_bucket.blob(f"tmp/{SUB}/1800000000-abcd1234/activity.fit").upload_from_string(b"y")
    assert api(FakeRequest("POST", "/garmin/erase", {"confirm": "erase"}))[1] == 200
    assert _garmin_tmp(fake_bucket) == []
    # ручная загрузка в процессе не тронута
    assert fake_bucket.blob(f"tmp/{SUB}/1800000000-abcd1234/activity.fit").exists()


def test_cleanup_old_tmp_understands_garmin_tokens(storage_module, fake_bucket):
    fake_bucket.blob(f"tmp/{SUB}/garmin-1000-abcd1234/activity.fit").upload_from_string(b"x")
    assert storage_module.cleanup_old_tmp(fake_bucket, SUB) == 1
    assert _garmin_tmp(fake_bucket) == []



# ── 10.7 Гонки с удалением (13.6) ────────────────────────────────────────────

def test_run_saved_during_erase_does_not_survive(api, storage_module, fake_bucket, gm,
                                                 monkeypatch):
    """Задача сохраняет пробежку, а удаление проходит между save_run и концом
    задачи: пробежка из Garmin не остаётся."""
    import garmin
    _connect(api)
    _push(api, _file_notice())
    real_save = garmin.save_run

    def save_then_erase(*args, **kwargs):
        result = real_save(*args, **kwargs)
        monkeypatch.setattr(garmin, "save_run", real_save)
        assert api(FakeRequest("POST", "/garmin/erase", {"confirm": "erase"}))[1] == 200
        return result

    monkeypatch.setattr(garmin, "save_run", save_then_erase)
    assert _process_all(fake_bucket) == ["erased_meanwhile"]
    assert _runs(storage_module, fake_bucket) == []
    assert not list(fake_bucket.list_blobs(prefix=f"users/{SUB}/runs/"))
    assert not list(fake_bucket.list_blobs(prefix=f"users/{SUB}/garmin/"))


def _memory_version(ai, sub, facts, version, base):
    """Версия памяти, записанная «параллельным ходом» поверх base."""
    import json
    path = ai.p_ai_memory_ver(sub, version)
    payload = {"version": version, "is_current": True, "created_at": "2026-12-14T00:00:00Z",
               "created_by": "api", "author": "athlete", "change_reason": "ход",
               "supersedes_version": base, "source_thread_id": None, "changes": [],
               "next_id": len(facts) + 1, "facts": facts}
    return path, json.dumps(payload)


KIND = "health"


def test_memory_written_during_erase_is_not_lost(ai_coach_store_module, fake_bucket,
                                                 monkeypatch):
    import json
    ai = ai_coach_store_module
    fact_g = {"id": "m1", "kind": KIND, "text": "болит ахилл", "status": "active",
              "garmin": True}
    fact_new = {"id": "m2", "kind": KIND, "text": "любит утро", "status": "active"}
    # v1 — с фактом Garmin, текущая
    path, body = _memory_version(ai, SUB, [fact_g], 1, None)
    fake_bucket.blob(path).upload_from_string(body)
    fake_bucket.blob(ai.p_ai_memory_manifest(SUB)).upload_from_string(
        json.dumps({"current_version": 1, "gcs_object_path": path}))
    real_commit = ai.commit_version
    state = {"raced": False}

    def racing_commit(bucket, manifest_path, claim, **kw):
        written = real_commit(bucket, manifest_path, claim, **kw)
        if not state["raced"]:
            # параллельный ход выпустил v3 на базе старой v1 (с фактом Garmin)
            state["raced"] = True
            p3, b3 = _memory_version(ai, SUB, [fact_g, fact_new], 3, 2)
            fake_bucket.blob(p3).upload_from_string(b3)
            fake_bucket.blob(manifest_path).upload_from_string(
                json.dumps({"current_version": 3, "gcs_object_path": p3}))
        return written

    monkeypatch.setattr(ai, "commit_version", racing_commit)
    deleted = []

    def delete(bucket, p):
        deleted.append(p)
        bucket.blob(p).delete()
        return True

    ai.erase_garmin_ai(fake_bucket, SUB, delete)
    doc, _ = ai.read_ai_memory(fake_bucket, SUB)
    assert [f["text"] for f in doc["facts"]] == ["любит утро"]
    manifest = json.loads(fake_bucket.blob(ai.p_ai_memory_manifest(SUB)).download_as_text())
    assert fake_bucket.blob(manifest["gcs_object_path"]).exists()
    assert manifest["gcs_object_path"] not in deleted


def test_memory_busy_after_three_races_is_409(api, fake_bucket, gm, monkeypatch):
    import ai_coach_store
    import garmin

    def busy(bucket, sub, delete, run_ids=()):
        raise ai_coach_store.AICoachError("memory_busy")

    monkeypatch.setattr(garmin, "erase_garmin_ai", busy)
    _connect(api)
    response = api(FakeRequest("POST", "/garmin/erase", {"confirm": "erase"}))
    assert response[1] == 409 and _body(response)["error"] == "memory_busy"



# ── 10.8 ИИ без разрешения: производные данных Garmin (13.1) ─────────────────

def _msg(mid, role, text, **extra):
    return {"id": mid, "role": role, "text": text, **extra}


def test_revoked_consent_drops_garmin_replies_and_their_summary(ai_coach_store_module,
                                                                fake_bucket):
    ai = ai_coach_store_module
    messages = [
        _msg("1", "athlete", "Как неделя?"),
        _msg("2", "ai", "Неделя ровная.", thread_summary="Обсудили неделю"),
        _msg("3", "athlete", "Как вчерашняя пробежка?"),
        _msg("4", "ai", "Пульс 150 на 12 км.", garmin_data=True,
             thread_summary="Пульс 150 на пробежке из Garmin"),
        _msg("5", "athlete", "А что на завтра?"),
    ]
    allowed = ai.build_ai_turn(fake_bucket, SUB, {"run_id": None}, messages, garmin_ok=True)
    assert "Пульс 150" in json.dumps(allowed["history"], ensure_ascii=False)
    assert allowed["thread_summary"] == "Пульс 150 на пробежке из Garmin"

    turn = ai.build_ai_turn(fake_bucket, SUB, {"run_id": None}, messages, garmin_ok=False)
    sent = json.dumps(turn["history"], ensure_ascii=False) + turn["system"]
    assert "Пульс 150" not in sent and "вчерашняя пробежка" not in sent
    assert "Неделя ровная" in sent
    assert turn["thread_summary"] == "Обсудили неделю"
    roles = [h["role"] for h in turn["history"]]
    assert all(a != b for a, b in zip(roles, roles[1:]))      # реплики чередуются


def _seed_past_thread(ai, bucket, title, summary, garmin):
    thread = ai.create_ai_thread(bucket, SUB, title)
    ai.append_ai_message(bucket, SUB, thread["id"], "athlete", "Вопрос")
    ai.append_ai_message(bucket, SUB, thread["id"], "ai", "Ответ",
                         {"thread_summary": summary, "garmin_data": garmin})
    return thread


def test_past_thread_summaries_from_garmin_replies_are_hidden(ai_coach_store_module,
                                                              fake_bucket):
    ai = ai_coach_store_module
    _seed_past_thread(ai, fake_bucket, "Пульс", "Пульс 150 из Garmin", True)
    _seed_past_thread(ai, fake_bucket, "Отпуск", "Отпуск в ноябре", False)
    turn = ai.build_ai_turn(fake_bucket, SUB, {"run_id": None}, [], garmin_ok=False)
    assert "Пульс 150 из Garmin" not in turn["data"]
    assert "Отпуск в ноябре" in turn["data"]
    allowed = ai.build_ai_turn(fake_bucket, SUB, {"run_id": None}, [], garmin_ok=True)
    assert "Пульс 150 из Garmin" in allowed["data"]


def test_garmin_memory_facts_hidden_without_consent_but_kept(api, patched_api,
                                                             ai_coach_store_module,
                                                             fake_bucket, llm):
    """Сценарий «Согласие снято» (память): факт с пометкой Garmin модели не
    уходит — ни в ход, ни в предпросмотр, — но в карточке памяти остаётся."""
    ai = ai_coach_store_module
    facts = [{"id": "m1", "kind": "health", "text": "пульс покоя 48 по Garmin",
              "status": "active", "garmin": True},
             {"id": "m2", "kind": "life", "text": "работает посменно", "status": "active"}]
    path, body = _memory_version(ai, SUB, facts, 1, None)
    fake_bucket.blob(path).upload_from_string(body)
    fake_bucket.blob(ai.p_ai_memory_manifest(SUB)).upload_from_string(
        json.dumps({"current_version": 1, "gcs_object_path": path}))
    patched_api.write_llm_config_version(fake_bucket, "openai", "gpt-test", "sk-test")

    preview = _body(api(FakeRequest("GET", "/advise/preview")))
    assert "пульс покоя 48" not in preview["prompt"]
    assert "работает посменно" in preview["prompt"]
    thread = _thread(api)
    api(FakeRequest("POST", f"/ai-coach/threads/{thread['id']}/messages", {"text": "Привет"}))
    assert "пульс покоя 48" not in llm[0] and "работает посменно" in llm[0]
    doc, _ = ai.read_ai_memory(fake_bucket, SUB)
    assert "пульс покоя 48 по Garmin" in [f["text"] for f in doc["facts"]]



# ── 10.9 Разбор пробежки из Garmin без разрешения (13.3) ─────────────────────

def test_thread_on_garmin_run_cannot_be_created_without_consent(api, patched_api,
                                                                storage_module, fake_bucket):
    patched_api.write_llm_config_version(fake_bucket, "openai", "gpt-test", "sk-test")
    _seed_garmin_run(storage_module, fake_bucket)
    response = api(FakeRequest("POST", "/ai-coach/threads", {"run_id": 7}))
    assert response[1] == 409 and _body(response)["error"] == "garmin_ai_not_allowed"
    assert _body(response)["reason"] == "consent"


def test_question_in_garmin_run_thread_is_409_after_consent_revoked(
        api, patched_api, storage_module, garmin_store_module, fake_bucket, llm):
    patched_api.write_llm_config_version(fake_bucket, "anthropic", "claude-test", "sk-test")
    garmin_store_module.write_consent(fake_bucket, SUB, True, "2026-12-12", "athlete")
    _seed_garmin_run(storage_module, fake_bucket)
    response = api(FakeRequest("POST", "/ai-coach/threads", {"run_id": 7}))
    assert response[1] == 201
    thread = _body(response)["thread"]
    url = f"/ai-coach/threads/{thread['id']}/messages"
    assert api(FakeRequest("POST", url, {"text": "Как пробежка?"}))[1] == 201
    garmin_store_module.write_consent(fake_bucket, SUB, False, "2026-12-13", "athlete")
    used = patched_api.read_advice_usage(fake_bucket, SUB).get("count", 0)
    response = api(FakeRequest("POST", url, {"text": "А пульс?"}))
    assert response[1] == 409 and _body(response)["error"] == "garmin_ai_not_allowed"
    assert patched_api.read_advice_usage(fake_bucket, SUB).get("count", 0) == used
    assert len(llm) == 1


def test_ordinary_thread_still_works_without_consent(api, patched_api, storage_module,
                                                     fake_bucket, llm):
    patched_api.write_llm_config_version(fake_bucket, "openai", "gpt-test", "sk-test")
    _seed_garmin_run(storage_module, fake_bucket)
    storage_module.save_run(fake_bucket, SUB, {"id": 3, "date": "2026-05-02", "dist": 5.0})
    response = api(FakeRequest("POST", "/ai-coach/threads", {"run_id": 3}))
    assert response[1] == 201
    thread = _body(response)["thread"]
    response = api(FakeRequest("POST", f"/ai-coach/threads/{thread['id']}/messages",
                               {"text": "Как пробежка?"}))
    assert response[1] == 201



# ── 10.10 Следы Garmin (13.2) ────────────────────────────────────────────────

def test_carried_summary_carries_the_garmin_flag(api, patched_api, ai_coach_store_module,
                                                 garmin_store_module, fake_bucket, llm):
    """Сценарий «Краткое содержание перенесено»: модель не дала нового
    содержания, прежнее — из реплики с данными Garmin."""
    ai = ai_coach_store_module
    patched_api.write_llm_config_version(fake_bucket, "anthropic", "claude-test", "sk-test")
    garmin_store_module.write_consent(fake_bucket, SUB, True, "2026-12-12", "athlete")
    thread = _thread(api)
    ai.append_ai_message(fake_bucket, SUB, thread["id"], "athlete", "Как пробежка?")
    ai.append_ai_message(fake_bucket, SUB, thread["id"], "ai", "Пульс 150.",
                         {"thread_summary": "Пульс 150 из Garmin", "garmin_data": True})
    body = _body(api(FakeRequest("POST", f"/ai-coach/threads/{thread['id']}/messages",
                                 {"text": "А что завтра?"})))
    answer = body["messages"][1]
    assert answer["thread_summary"] == "Пульс 150 из Garmin"
    assert answer["garmin_data"] is True


def test_reply_after_garmin_reply_is_flagged(api, patched_api, ai_coach_store_module,
                                             garmin_store_module, fake_bucket, monkeypatch):
    """Сценарий «Ответ после ответа с данными Garmin» (14.2): пробежек Garmin в
    ходе нет, модель дала новое краткое содержание, но в истории — ответ с
    данными Garmin."""
    ai = ai_coach_store_module
    patched_api.write_llm_config_version(fake_bucket, "anthropic", "claude-test", "sk-test")
    garmin_store_module.write_consent(fake_bucket, SUB, True, "2026-12-12", "athlete")
    monkeypatch.setattr(patched_api, "call_llm", lambda *a, **k: {
        "text": json.dumps({"reply": "Ок.", "summary": "Про завтра"}, ensure_ascii=False),
        "input_tokens": 1, "output_tokens": 1})
    thread = _thread(api)
    ai.append_ai_message(fake_bucket, SUB, thread["id"], "athlete", "Как пробежка?")
    ai.append_ai_message(fake_bucket, SUB, thread["id"], "ai", "Пульс 150.",
                         {"thread_summary": "Пульс 150 из Garmin", "garmin_data": True})
    body = _body(api(FakeRequest("POST", f"/ai-coach/threads/{thread['id']}/messages",
                                 {"text": "А что завтра?"})))
    assert body["messages"][1]["garmin_data"] is True


def test_plain_thread_reply_is_not_flagged(api, patched_api, ai_coach_store_module,
                                           garmin_store_module, fake_bucket, monkeypatch):
    ai = ai_coach_store_module
    patched_api.write_llm_config_version(fake_bucket, "anthropic", "claude-test", "sk-test")
    garmin_store_module.write_consent(fake_bucket, SUB, True, "2026-12-12", "athlete")
    monkeypatch.setattr(patched_api, "call_llm", lambda *a, **k: {
        "text": json.dumps({"reply": "Ок.", "summary": "Про завтра"}, ensure_ascii=False),
        "input_tokens": 1, "output_tokens": 1})
    thread = _thread(api)
    ai.append_ai_message(fake_bucket, SUB, thread["id"], "athlete", "Как неделя?")
    ai.append_ai_message(fake_bucket, SUB, thread["id"], "ai", "Ровно.",
                         {"thread_summary": "Неделя", "garmin_data": False})
    body = _body(api(FakeRequest("POST", f"/ai-coach/threads/{thread['id']}/messages",
                                 {"text": "А что завтра?"})))
    assert body["messages"][1]["garmin_data"] is False


def test_plan_draft_from_garmin_outline_is_flagged(ai_coach_store_module, fake_bucket):
    ai = ai_coach_store_module
    thread = ai.create_ai_thread(fake_bucket, SUB, None, kind="plan")
    brief = ai.append_ai_message(fake_bucket, SUB, thread["id"], "ai", "Бриф",
                                 {"brief": {"goal": "10к"}, "garmin_data": True})
    outline = {"id": "x", "outline": {"brief_message_id": brief["id"]}}
    assert ai.plan_draft_garmin(fake_bucket, SUB, thread["id"], outline) is True
    plain = ai.append_ai_message(fake_bucket, SUB, thread["id"], "ai", "Бриф 2",
                                 {"brief": {"goal": "21к"}})
    assert ai.plan_draft_garmin(fake_bucket, SUB, thread["id"], plain) is False
    assert ai.plan_draft_garmin(fake_bucket, SUB, thread["id"],
                                {"id": "y", "garmin_data": True}) is True


def test_erase_rewrites_garmin_run_thread_and_keeps_athlete_words(
        api, storage_module, ai_coach_store_module, fake_bucket, gm):
    """Сценарий «Разбор пробежки из Garmin»."""
    ai = ai_coach_store_module
    _connect(api)
    _push(api, _with_device("Forerunner 965"))
    assert _process_all(fake_bucket) == ["created"]
    run = next(r for r in _runs(storage_module, fake_bucket) if r.get("source") == "garmin")
    thread = ai.create_ai_thread(fake_bucket, SUB, None, run=run)
    assert thread["kind"] == "run" and thread["run_id"] == run["id"]
    assert thread["run_attribution"] == "Garmin Forerunner 965"
    ai.append_ai_message(fake_bucket, SUB, thread["id"], "athlete", "Болело колено")
    ai.append_ai_message(fake_bucket, SUB, thread["id"], "ai", "Пульс 150.",
                         {"garmin_data": True})
    other = ai.create_ai_thread(fake_bucket, SUB, "Отпуск")

    response = api(FakeRequest("POST", "/garmin/erase", {"confirm": "erase"}))
    assert response[1] == 200
    assert _body(response)["erased"]["ai_threads"] == 1
    card = ai.read_ai_thread(fake_bucket, SUB, thread["id"])
    assert (card["title"], card["run_id"], card["kind"]) == ("Разбор", None, "general")
    assert "run_attribution" not in card
    texts = [m["text"] for m in ai.read_ai_messages(fake_bucket, SUB, thread["id"])]
    assert texts == ["Болело колено"]
    assert ai.read_ai_thread(fake_bucket, SUB, other["id"])["title"] == "Отпуск"
    # модель устройства — данные Garmin: после стирания её нигде не остаётся
    for blob in fake_bucket.list_blobs():
        assert b"Forerunner 965" not in blob.download_as_bytes(), blob.name



# ── 10.11 Местная дата из FIT (13.10) ────────────────────────────────────────

@pytest.fixture(name="fit_generator")
def _fit_generator_fixture():
    from conftest import fit_generator
    return fit_generator()


def test_night_run_gets_the_local_date(fit_generator):
    """Сценарий «Ночная пробежка»: старт 01:30 по Москве = 22:30 UTC накануне."""
    from datetime import datetime
    import fit_parser
    fit = fit_generator.build_activity(start=datetime(2026, 5, 1, 22, 30),
                                       local_offset_sec=3 * 3600)
    parsed = fit_parser.parse_fit_file(fit)
    assert parsed["date"] == "2026-05-02"
    assert parsed["summary"]["start_time"] == "2026-05-01T22:30:00Z"   # дубли — по UTC


def test_fit_without_offset_keeps_utc_date(fit_generator):
    """Сценарий «FIT без смещения»."""
    from datetime import datetime
    import fit_parser
    fit = fit_generator.build_activity(start=datetime(2026, 5, 1, 22, 30))
    assert fit_parser.parse_fit_file(fit)["date"] == "2026-05-01"


@pytest.mark.parametrize("offset,date", [(-5 * 3600, "2026-05-01"),
                                         (3 * 3600 + 7, "2026-05-02"),    # секунды — шум
                                         (20 * 3600, "2026-05-01")])      # не пояс — UTC
def test_local_offset_edge_cases(fit_generator, offset, date):
    from datetime import datetime
    import fit_parser
    fit = fit_generator.build_activity(start=datetime(2026, 5, 1, 22, 30),
                                       local_offset_sec=offset)
    assert fit_parser.parse_fit_file(fit)["date"] == date


def test_committed_fit_samples_keep_their_dates():
    import fit_parser
    from conftest import REPO
    for name, date in (("synthetic_activity.fit", "2026-05-01"),
                       ("synthetic_other_watch.fit", "2026-11-23")):
        data = (REPO / "tests" / "fixtures" / name).read_bytes()
        assert fit_parser.parse_fit_file(data)["date"] == date


def test_garmin_night_run_is_saved_under_the_local_date(api, storage_module, fake_bucket, gm,
                                                        fit_generator):
    from datetime import datetime
    _connect(api)
    gm.client.file = fit_generator.build_activity(start=datetime(2026, 5, 1, 22, 30),
                                                  local_offset_sec=3 * 3600)
    _push(api, _file_notice())
    assert _process_all(fake_bucket) == ["created"]
    assert [r["date"] for r in _runs(storage_module, fake_bucket)] == ["2026-05-02"]



# ── 11. Остаточные следы Garmin (решение 14) ─────────────────────────────────

def test_erase_unlinks_garmin_run_from_questions(api, storage_module, ai_coach_store_module,
                                                 fake_bucket, gm):
    """Сценарий «Вопрос с прикреплённой пробежкой из Garmin» (14.1)."""
    ai = ai_coach_store_module
    _connect(api)
    _push(api, _file_notice())
    assert _process_all(fake_bucket) == ["created"]
    run = next(r for r in _runs(storage_module, fake_bucket) if r.get("source") == "garmin")
    thread = ai.create_ai_thread(fake_bucket, SUB, "Неделя")
    ai.append_ai_message(fake_bucket, SUB, thread["id"], "athlete", "Как эта пробежка?",
                         {"run_id": run["id"], "run_title": "Лёгкий 1.28 км · 2026-12-13",
                          "run_attribution": "Garmin Forerunner 965"})
    ai.append_ai_message(fake_bucket, SUB, thread["id"], "athlete", "А вообще?")

    response = api(FakeRequest("POST", "/garmin/erase", {"confirm": "erase"}))
    assert response[1] == 200 and _body(response)["erased"]["ai_questions"] == 1
    questions = ai.read_ai_messages(fake_bucket, SUB, thread["id"])
    assert [q["text"] for q in questions] == ["Как эта пробежка?", "А вообще?"]
    assert questions[0]["run_id"] is None
    assert "run_title" not in questions[0] and "run_attribution" not in questions[0]


def test_garmin_memory_fact_does_not_flag_the_turn(ai_coach_store_module, fake_bucket):
    """Сценарий «Факт памяти с пометкой Garmin» (14.2)."""
    ai = ai_coach_store_module
    facts = [{"id": "m1", "kind": "health", "text": "болит ахилл", "status": "active",
              "garmin": True}]
    path, body = _memory_version(ai, SUB, facts, 1, None)
    fake_bucket.blob(path).upload_from_string(body)
    fake_bucket.blob(ai.p_ai_memory_manifest(SUB)).upload_from_string(
        json.dumps({"current_version": 1, "gcs_object_path": path}))
    turn = ai.build_ai_turn(fake_bucket, SUB, {"run_id": None}, [], garmin_ok=True)
    assert "болит ахилл" in turn["data"]
    assert turn["garmin_data"] is False


def test_past_garmin_summary_flags_the_turn(ai_coach_store_module, fake_bucket):
    ai = ai_coach_store_module
    _seed_past_thread(ai, fake_bucket, "Пульс", "Пульс 150 из Garmin", True)
    turn = ai.build_ai_turn(fake_bucket, SUB, {"run_id": None}, [], garmin_ok=True)
    assert "Пульс 150 из Garmin" in turn["data"] and turn["garmin_data"] is True
    # без разрешения такое краткое содержание не уходит — и признака нет
    assert ai.build_ai_turn(fake_bucket, SUB, {"run_id": None}, [],
                            garmin_ok=False)["garmin_data"] is False


def _brief_thread(ai, bucket, garmin):
    thread = ai.create_ai_thread(bucket, SUB, None, kind="plan")
    message = ai.append_ai_message(bucket, SUB, thread["id"], "ai", "Каркас",
                                   {"brief": {"goal": "10к"}, "outline": {"weeks": []},
                                    "garmin_data": garmin})
    return thread, message


def test_plan_weeks_from_garmin_brief_without_consent_is_409(api, patched_api,
                                                             ai_coach_store_module,
                                                             fake_bucket, llm):
    """Сценарий «Черновик плана по брифу из хода с Garmin» (14.3)."""
    patched_api.write_llm_config_version(fake_bucket, "openai", "gpt-test", "sk-test")
    thread, message = _brief_thread(ai_coach_store_module, fake_bucket, True)
    response = api(FakeRequest(
        "POST", f"/ai-coach/threads/{thread['id']}/messages/{message['id']}/weeks"))
    assert response[1] == 409 and _body(response)["error"] == "garmin_ai_not_allowed"
    assert patched_api.read_advice_usage(fake_bucket, SUB).get("count", 0) == 0
    assert llm == []


def test_plan_weeks_from_plain_brief_is_not_blocked(api, patched_api, ai_coach_store_module,
                                                    fake_bucket, llm):
    patched_api.write_llm_config_version(fake_bucket, "openai", "gpt-test", "sk-test")
    thread, message = _brief_thread(ai_coach_store_module, fake_bucket, False)
    response = api(FakeRequest(
        "POST", f"/ai-coach/threads/{thread['id']}/messages/{message['id']}/weeks"))
    assert response[1] != 409


def test_erase_cleans_memory_versions_above_current(ai_coach_store_module, fake_bucket):
    """14.4: версия выше текущей (осиротевшая или в полёте) не удаляется, а
    теряет факты Garmin; манифест не указывает на удалённый объект."""
    ai = ai_coach_store_module
    fact_g = {"id": "m1", "kind": "health", "text": "болит ахилл", "status": "active",
              "garmin": True}
    fact = {"id": "m2", "kind": "life", "text": "любит утро", "status": "active"}
    path, body = _memory_version(ai, SUB, [fact], 1, None)
    fake_bucket.blob(path).upload_from_string(body)
    fake_bucket.blob(ai.p_ai_memory_manifest(SUB)).upload_from_string(
        json.dumps({"current_version": 1, "gcs_object_path": path}))
    orphan, orphan_body = _memory_version(ai, SUB, [fact, fact_g], 2, 1)
    fake_bucket.blob(orphan).upload_from_string(orphan_body)

    result = ai.erase_garmin_ai(fake_bucket, SUB, lambda b, p: b.blob(p).delete() or True)
    assert result["memory_versions"] == 1
    assert fake_bucket.blob(orphan).exists()
    kept = json.loads(fake_bucket.blob(orphan).download_as_text())
    assert [f["text"] for f in kept["facts"]] == ["любит утро"]
    doc, version = ai.read_ai_memory(fake_bucket, SUB)
    assert version == 1 and [f["text"] for f in doc["facts"]] == ["любит утро"]
