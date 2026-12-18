"""ИИ-тренер в Telegram (#43).

Модель не вызывается: ход идёт через ai_turn.run_ai_turn с подменённым ask,
поэтому проверяется то, что уходит провайдеру и что остаётся в хранилище.
"""
import json

import pytest

from conftest import FakeRequest, put_json

SUB = "u1"


def _reply(text="Ок."):
    return {"text": json.dumps({"reply": text}, ensure_ascii=False),
            "input_tokens": 1, "output_tokens": 1}


def _user(sub=SUB, email="runner@example.com", role="user"):
    return {"sub": sub, "email": email, "role": role}


@pytest.fixture
def llm_ask():
    """ask для run_ai_turn: записывает системные промпты и отвечает из очереди."""
    calls, replies = [], []

    def ask(cfg, system, user, history=None):
        calls.append({"system": system, "user": user, "history": history})
        reply = replies.pop(0) if replies else _reply()
        if isinstance(reply, Exception):
            raise reply
        return reply

    ask.calls, ask.replies = calls, replies
    return ask


def _seed_garmin_run(storage_module, fake_bucket, run_id=7, date="2026-05-01"):
    storage_module.save_run(fake_bucket, SUB, {"id": run_id, "date": date, "dist": 12.0,
                                               "type": "easy"},
                            origin={"source": "garmin", "garmin_activity_id": "1"})


# ── причина telegram у данных Garmin (задача 1.3) ─────────────────────────────

def test_telegram_turn_without_the_flag_excludes_garmin_runs(
        patched_api, fake_bucket, storage_module, ai_coach_store_module, llm_ask):
    """TELEGRAM_GARMIN выключен: пробежки Garmin не входят в ход даже при
    согласии, ответ несёт причину telegram (design, решение 9)."""
    import ai_turn
    patched_api.write_llm_config_version(fake_bucket, "anthropic", "claude-test", "sk-test")
    import garmin_store
    garmin_store.write_consent(fake_bucket, SUB, True, "2026-12-12", "athlete")
    _seed_garmin_run(storage_module, fake_bucket)

    thread = ai_coach_store_module.create_ai_thread(fake_bucket, SUB, "Разбор")
    result = ai_turn.run_ai_turn(fake_bucket, _user(), thread, "Как неделя?",
                                 channel="telegram", garmin_allowed=False, ask=llm_ask)

    question, answer = result["messages"]
    assert question["channel"] == "telegram" and answer["channel"] == "telegram"
    assert result["garmin_excluded"] == {"reason": "telegram"}
    assert answer["garmin_excluded"] == "telegram" and answer["garmin_data"] is False
    assert "2026-05-01" not in llm_ask.calls[0]["system"]
    assert result["usage"] == {"count": 1, "limit": 30}


def test_telegram_turn_with_garmin_run_attached_is_409_without_spending(
        patched_api, fake_bucket, storage_module, ai_coach_store_module, llm_ask):
    """Прикреплённая пробежка Garmin при выключенном флаге — отказ до захвата
    попытки (как на сайте), счётчик не меняется."""
    import ai_turn
    patched_api.write_llm_config_version(fake_bucket, "anthropic", "claude-test", "sk-test")
    import garmin_store
    garmin_store.write_consent(fake_bucket, SUB, True, "2026-12-12", "athlete")
    _seed_garmin_run(storage_module, fake_bucket)
    (garmin_run,) = [r for r in storage_module.read_runs(fake_bucket, SUB) if r["id"] == 7]

    thread = ai_coach_store_module.create_ai_thread(fake_bucket, SUB, "Разбор")
    with pytest.raises(ai_turn.TurnError) as exc:
        ai_turn.run_ai_turn(fake_bucket, _user(), thread, "Как пробежка?",
                            run=garmin_run, channel="telegram", garmin_allowed=False,
                            ask=llm_ask)
    assert exc.value.code == "garmin_ai_not_allowed"
    assert exc.value.status == 409 and exc.value.data == {"reason": "telegram"}
    assert llm_ask.calls == []
    assert patched_api.read_advice_usage(fake_bucket, SUB).get("count", 0) == 0


def test_telegram_turn_with_the_flag_on_takes_garmin_runs(
        patched_api, fake_bucket, storage_module, ai_coach_store_module, llm_ask):
    """TELEGRAM_GARMIN включён и согласие есть: данные Garmin входят в ход,
    ответ подписан признаком garmin_data (сценарий «Флаг включён»)."""
    import ai_turn
    patched_api.write_llm_config_version(fake_bucket, "anthropic", "claude-test", "sk-test")
    import garmin_store
    garmin_store.write_consent(fake_bucket, SUB, True, "2026-12-12", "athlete")
    _seed_garmin_run(storage_module, fake_bucket)

    thread = ai_coach_store_module.create_ai_thread(fake_bucket, SUB, "Разбор")
    result = ai_turn.run_ai_turn(fake_bucket, _user(), thread, "Как неделя?",
                                 channel="telegram", garmin_allowed=True, ask=llm_ask)

    assert "garmin_excluded" not in result
    assert result["messages"][1]["garmin_data"] is True
    assert "2026-05-01" in llm_ask.calls[0]["system"]


# ── хранилище привязок (задача 3.2) ───────────────────────────────────────────

import hashlib


def _tg_path(telegram_store, name, *args):
    return getattr(telegram_store, f"p_telegram_{name}")(*args)


def _seed_code(telegram_store, fake_bucket, sub, expires_at, code="x" * 32):
    """Кладёт код привязки напрямую — для сценариев «истёк» и «полузапись»."""
    digest = hashlib.sha256(code.encode()).hexdigest()
    put_json(fake_bucket, _tg_path(telegram_store, "code", digest),
             {"sub": sub, "created_by": sub, "created_at": "2026-12-18T00:00:00Z",
              "expires_at": expires_at})
    return code


def test_link_code_is_stored_only_as_a_hash(telegram_store_module, fake_bucket):
    code, expires_at = telegram_store_module.issue_link_code(fake_bucket, SUB, "a@x")
    digest = hashlib.sha256(code.encode()).hexdigest()
    path = _tg_path(telegram_store_module, "code", digest)
    assert path in fake_bucket._store
    # открытого кода нет ни в одном объекте, и находится запись только по хешу
    assert all(code not in raw.decode("utf-8") for raw in fake_bucket._store.values())
    assert telegram_store_module.read_code(fake_bucket, code)["sub"] == SUB
    assert telegram_store_module.read_code(fake_bucket, "не-наш-код") is None
    assert expires_at.endswith("Z")


def test_unknown_code_is_rejected_without_any_writes(telegram_store_module, fake_bucket):
    with pytest.raises(telegram_store_module.LinkCodeInvalid) as err:
        telegram_store_module.link_account(fake_bucket, 42, "runner", "не-наш-код",
                                           "telegram:42")
    assert err.value.reason == "unknown"
    assert fake_bucket._store == {}


def test_expired_code_is_rejected_without_any_writes(telegram_store_module, fake_bucket):
    code = _seed_code(telegram_store_module, fake_bucket, SUB, "2020-01-01T00:00:00Z")
    before = set(fake_bucket._store)
    with pytest.raises(telegram_store_module.LinkCodeInvalid) as err:
        telegram_store_module.link_account(fake_bucket, 42, "runner", code, "telegram:42")
    assert err.value.reason == "expired"
    # никаких записей сверх самого кода: ни used, ни привязки
    assert set(fake_bucket._store) == before


def test_used_code_is_rejected_and_changes_nothing(telegram_store_module, fake_bucket):
    code, _ = telegram_store_module.issue_link_code(fake_bucket, SUB, "a@x")
    digest = hashlib.sha256(code.encode()).hexdigest()
    put_json(fake_bucket, _tg_path(telegram_store_module, "code_used", digest),
             {"telegram_user_id": 42, "used_at": "2026-12-18T00:05:00Z"})
    before = dict(fake_bucket._store)

    with pytest.raises(telegram_store_module.LinkCodeInvalid) as err:
        telegram_store_module.link_account(fake_bucket, 42, "runner", code, "telegram:42")
    assert err.value.reason == "used"
    assert fake_bucket._store == before


def test_link_account_binds_and_repeat_start_changes_nothing(telegram_store_module,
                                                             fake_bucket):
    code, _ = telegram_store_module.issue_link_code(fake_bucket, SUB, "a@x")
    assert telegram_store_module.link_account(fake_bucket, 42, "@runner", code,
                                              "telegram:42") == SUB
    assert telegram_store_module.linked_sub(fake_bucket, 42) == SUB
    link = telegram_store_module.read_link(fake_bucket, SUB)
    assert link["status"] == "linked" and link["username"] == "runner"
    assert link["telegram_user_id"] == 42

    # повторный /start с тем же кодом — «уже использована», привязка одна
    with pytest.raises(telegram_store_module.LinkCodeInvalid) as err:
        telegram_store_module.link_account(fake_bucket, 42, "runner", code, "telegram:42")
    assert err.value.reason == "used"
    assert telegram_store_module.read_state_record(
        fake_bucket, _tg_path(telegram_store_module, "account_manifest", 42))["version"] == 1


def test_race_of_two_starts_with_one_code_leaves_one_binding(
        telegram_store_module, fake_bucket, monkeypatch):
    """Оба /start прошли проверку отметки, но used создаётся с предусловием:
    выигрывает один, второй получает «уже использована»."""
    code, _ = telegram_store_module.issue_link_code(fake_bucket, SUB, "a@x")
    real_create, fired = telegram_store_module.create_json, [False]

    def racing_create(bucket, path, obj):
        if not fired[0] and path.endswith("used.json"):
            fired[0] = True                     # конкурент успел поставить отметку первым
            real_create(bucket, path, {"telegram_user_id": 99, "used_at": "2026-12-18T00:05:00Z"})
        return real_create(bucket, path, obj)

    monkeypatch.setattr(telegram_store_module, "create_json", racing_create)
    with pytest.raises(telegram_store_module.LinkCodeInvalid) as err:
        telegram_store_module.link_account(fake_bucket, 42, "runner", code, "telegram:42")
    assert err.value.reason == "used"
    assert telegram_store_module.linked_sub(fake_bucket, 42) is None
    assert telegram_store_module.read_link(fake_bucket, SUB) is None


def test_account_busy_for_another_user_is_refused_without_burning_the_code(
        telegram_store_module, fake_bucket):
    code, _ = telegram_store_module.issue_link_code(fake_bucket, SUB, "a@x")
    telegram_store_module.link_account(fake_bucket, 42, "runner", code, "telegram:42")

    other, _ = telegram_store_module.issue_link_code(fake_bucket, "u2", "b@x")
    digest = hashlib.sha256(other.encode()).hexdigest()
    with pytest.raises(telegram_store_module.TelegramAccountInUse):
        telegram_store_module.link_account(fake_bucket, 42, "stranger", other, "telegram:42")
    # отказ не сжёг код второго пользователя и ничего не записал
    assert _tg_path(telegram_store_module, "code_used", digest) not in fake_bucket._store
    assert telegram_store_module.read_link(fake_bucket, "u2") is None
    assert telegram_store_module.linked_sub(fake_bucket, 42) == SUB


def test_relink_to_another_account_closes_the_old_one(telegram_store_module, fake_bucket):
    first, _ = telegram_store_module.issue_link_code(fake_bucket, SUB, "a@x")
    telegram_store_module.link_account(fake_bucket, 42, "runner", first, "telegram:42")
    second, _ = telegram_store_module.issue_link_code(fake_bucket, SUB, "a@x")
    telegram_store_module.link_account(fake_bucket, 43, "runner2", second, "telegram:43")

    # прежний аккаунт закрыт, новый — действует
    assert telegram_store_module.linked_sub(fake_bucket, 42) is None
    assert telegram_store_module.linked_sub(fake_bucket, 43) == SUB
    old = telegram_store_module.read_state_record(
        fake_bucket, _tg_path(telegram_store_module, "account_manifest", 42))
    assert old["status"] == "unlinked" and old["version"] == 2
    link = telegram_store_module.read_link(fake_bucket, SUB)
    assert (link["version"], link["telegram_user_id"], link["username"]) == (2, 43, "runner2")


def test_unlink_writes_new_versions_of_both_records(telegram_store_module, fake_bucket):
    code, _ = telegram_store_module.issue_link_code(fake_bucket, SUB, "a@x")
    telegram_store_module.link_account(fake_bucket, 42, "runner", code, "telegram:42")
    link_path = _tg_path(telegram_store_module, "link_ver", SUB, 1)

    assert telegram_store_module.unlink_account(fake_bucket, SUB, "a@x") is not None
    assert telegram_store_module.read_link(fake_bucket, SUB)["status"] == "unlinked"
    assert telegram_store_module.linked_sub(fake_bucket, 42) is None
    index = telegram_store_module.read_state_record(
        fake_bucket, _tg_path(telegram_store_module, "account_manifest", 42))
    assert index["status"] == "unlinked" and index["version"] == 2
    # прежние версии остались, объекты не переписаны
    assert json.loads(fake_bucket._store[link_path])["status"] == "linked"

    # повтор отвязки ничего не пишет
    assert telegram_store_module.unlink_account(fake_bucket, SUB, "a@x") is None
    assert telegram_store_module.read_link(fake_bucket, SUB)["version"] == 2
    assert telegram_store_module.read_state_record(
        fake_bucket, _tg_path(telegram_store_module, "account_manifest", 42))["version"] == 2


def test_link_unlink_link_history(telegram_store_module, fake_bucket):
    """Сценарий «История привязки»: привязал, отвязал, привязал снова — три
    версии, текущая «привязан»."""
    first, _ = telegram_store_module.issue_link_code(fake_bucket, SUB, "a@x")
    telegram_store_module.link_account(fake_bucket, 42, "runner", first, "telegram:42")
    telegram_store_module.unlink_account(fake_bucket, SUB, "a@x")
    second, _ = telegram_store_module.issue_link_code(fake_bucket, SUB, "a@x")
    telegram_store_module.link_account(fake_bucket, 43, "runner", second, "telegram:43")

    history = telegram_store_module.state_record_history(
        fake_bucket, _tg_path(telegram_store_module, "link_manifest", SUB),
        lambda v: _tg_path(telegram_store_module, "link_ver", SUB, v))
    assert [h["version"] for h in history] == [1, 2, 3]
    assert [h["status"] for h in history] == ["linked", "unlinked", "linked"]
    assert history[-1]["change_reason"] == "link"          # после отвязки — новая привязка


def test_half_written_binding_is_not_bound_until_the_pair_agrees(
        telegram_store_module, fake_bucket):
    """Сбой посередине (индекс есть, записи пользователя нет): аккаунт не
    считается привязанным, повтор операции доводит пару до согласия."""
    code = _seed_code(telegram_store_module, fake_bucket, SUB, "2999-12-31T00:00:00Z")
    # только индекс аккаунта, как если бы запись пользователя не дошла
    telegram_store_module._write_index(fake_bucket, SUB, 42, "telegram:42", "link")
    assert telegram_store_module.linked_sub(fake_bucket, 42) is None

    telegram_store_module.link_account(fake_bucket, 42, "runner", code, "telegram:42")
    assert telegram_store_module.linked_sub(fake_bucket, 42) == SUB
    # индекс уже был «наш» — вторая версия не понадобилась
    assert telegram_store_module.read_state_record(
        fake_bucket, _tg_path(telegram_store_module, "account_manifest", 42))["version"] == 1


# ── клиент Bot API (задача 4.1) ───────────────────────────────────────────────

class FakeTelegramHttp:
    """Заглушка http для telegram_client: ответы из очереди, вызовы — в список."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def post(self, url, **kwargs):
        self.calls.append({"url": url, **kwargs})
        if isinstance(self.responses[0], Exception):
            raise self.responses.pop(0)
        return self.responses.pop(0)


class TgResponse:
    def __init__(self, status_code=200, body=None, text=""):
        self.status_code = status_code
        self._body = body
        self.text = text

    def json(self):
        return self._body


def _ok(body=None):
    return TgResponse(200, body if body is not None else {"ok": True, "result": {"message_id": 5}})


def test_send_message_request_shape():
    import telegram_client
    http = FakeTelegramHttp([_ok(), _ok()])
    result = telegram_client.send_message(42, "привет", html=True, http=http, token="bot-tok")
    assert result == {"message_id": 5}
    call = http.calls[0]
    assert call["url"] == "https://api.telegram.org/botbot-tok/sendMessage"
    assert call["json"] == {"chat_id": 42, "text": "привет", "parse_mode": "HTML"}
    # без html Telegram не получает parse_mode
    telegram_client.send_message(42, "ещё", http=http, token="bot-tok")
    assert http.calls[1]["json"] == {"chat_id": 42, "text": "ещё"}


def test_send_chat_action_request_shape():
    import telegram_client
    http = FakeTelegramHttp([_ok({"ok": True, "result": True})])
    assert telegram_client.send_chat_action(42, http=http, token="bot-tok") is True
    call = http.calls[0]
    assert call["url"] == "https://api.telegram.org/botbot-tok/sendChatAction"
    assert call["json"] == {"chat_id": 42, "action": "typing"}


def test_error_text_hides_the_token_and_the_response_body():
    """Провайдер описывает отказ телом — в исключение попадают только
    операция и код: ни токена, ни echo параметров."""
    import telegram_client
    body = {"ok": False, "description": "Unauthorized: bot token bot-tok is invalid"}
    http = FakeTelegramHttp([TgResponse(403, body, text=str(body))])
    with pytest.raises(telegram_client.TelegramError) as err:
        telegram_client.send_message(42, "в", http=http, token="bot-tok")
    assert err.value.status == 403 and err.value.retry is False
    assert "bot-tok" not in str(err.value) and "Unauthorized" not in str(err.value)
    assert str(err.value) == "telegram sendMessage failed: HTTP 403" \
        or str(err.value).startswith("telegram sendMessage failed")


@pytest.mark.parametrize("status, retry", [(429, True), (500, True), (503, True),
                                          (400, False), (403, False)])
def test_retryable_and_permanent_errors(status, retry):
    import telegram_client
    http = FakeTelegramHttp([TgResponse(status, {"ok": False})])
    with pytest.raises(telegram_client.TelegramError) as err:
        telegram_client.send_message(42, "в", http=http, token="bot-tok")
    assert err.value.retry is retry


def test_network_error_is_retryable_and_hides_the_url():
    import httpx
    import telegram_client
    http = FakeTelegramHttp([httpx.ConnectError("connection to api.telegram.org failed")])
    with pytest.raises(telegram_client.TelegramError) as err:
        telegram_client.send_message(42, "в", http=http, token="bot-tok")
    assert err.value.retry is True and err.value.status is None
    assert "bot-tok" not in str(err.value)


def test_unconfigured_token_raises_without_a_request():
    import telegram_client
    http = FakeTelegramHttp([])
    with pytest.raises(telegram_client.TelegramError):
        telegram_client.send_message(42, "в", http=http, token="")
    assert http.calls == []


# ── оформление ответа (задача 4.2) ────────────────────────────────────────────

def test_bold_and_list_marks_become_html():
    import telegram_bot
    reply = "**Вывод**: неделя прошла ровно\n- первый пункт\n- второй пункт"
    (html, plain), = telegram_bot.reply_html_parts(reply)
    assert "<b>Вывод</b>: неделя прошла ровно" in html
    assert "**" not in html
    assert "• первый пункт\n• второй пункт" in html
    # запасная отправка — без звёздочек
    assert plain == "Вывод: неделя прошла ровно\n- первый пункт\n- второй пункт"


def test_angle_brackets_from_the_model_stay_literal():
    """Сценарий «Угловые скобки в ответе»: <b> из текста модели показывается
    буквально, без жирного; экранирование до замены это гарантирует."""
    import telegram_bot
    reply = "текст <b>пульс</b> < 150 и & тоже"
    (html, _), = telegram_bot.reply_html_parts(reply)
    assert "&lt;b&gt;пульс&lt;/b&gt; &lt; 150 и &amp; тоже" in html
    assert "<b>пульс</b>" not in html


def test_long_reply_is_split_by_paragraph_boundaries():
    """Сценарий «Длинный ответ»: 6000 символов — два сообщения по границе
    абзацев (design, решение 12)."""
    import telegram_bot
    first, second = "а" * 3500, "б" * 2500
    parts = telegram_bot.split_reply(first + "\n\n" + second)
    assert parts == [first, second]
    assert [len(p) for p in telegram_bot.reply_html_parts(first + "\n\n" + second)[0][0:1]] \
        == [len(first)]


def test_oversized_paragraph_is_split_by_lines_and_hard():
    import telegram_bot
    paragraph = "x" * 3000 + "\n" + "y" * 2000
    assert telegram_bot.split_reply(paragraph) == ["x" * 3000, "y" * 2000]
    assert telegram_bot.split_reply("z" * 5000) == ["z" * 4096, "z" * 904]


def test_send_reply_resends_a_part_without_html_on_parse_failure():
    import telegram_bot
    body = {"ok": False, "description": "Bad Request: can't parse entities"}
    http = FakeTelegramHttp([TgResponse(400, body, text=str(body)), _ok()])
    telegram_bot.send_reply(42, "**Вывод**: ок", http=http, token="bot-tok")
    assert http.calls[0]["json"]["parse_mode"] == "HTML"
    assert "parse_mode" not in http.calls[1]["json"]
    assert http.calls[1]["json"]["text"] == "Вывод: ок"


def test_send_reply_raises_retryable_errors_to_the_task():
    import telegram_bot
    http = FakeTelegramHttp([TgResponse(429, {"ok": False})])
    with pytest.raises(Exception) as err:
        telegram_bot.send_reply(42, "ответ", http=http, token="bot-tok")
    assert getattr(err.value, "retry", False) is True


def test_proposal_message_lists_changes_with_the_thread_link():
    import telegram_bot
    proposal = {"changes": [
        {"week": 2, "day": "wed", "old": "8 км", "text": "6 км легко"},
        {"week": 3, "day": "sun", "old": "", "text": "отдых"}]}
    text = telegram_bot.proposal_text(proposal, "t-1", "https://app.example")
    assert text.splitlines()[0] == "Неделя 2, ср: 8 км → 6 км легко"
    assert text.splitlines()[1] == "Неделя 3, вс: — → отдых"
    assert "Применить или отклонить можно в приложении: " \
           "https://app.example?thread=t-1" in text
    assert telegram_bot.proposal_text(None, "t-1", "https://app") == ""


def test_proposal_message_lists_at_most_ten_changes():
    import telegram_bot
    changes = [{"week": 1, "day": "mon", "old": "", "text": f"правка {i}"}
               for i in range(12)]
    text = telegram_bot.proposal_text({"changes": changes}, "t", "https://app")
    listed = [line for line in text.splitlines() if line.startswith("Неделя")]
    assert len(listed) == 10
    assert "правка 11" not in text and "правка 9" in text


def test_garmin_notes_follow_the_reason():
    import telegram_bot
    assert telegram_bot.garmin_note("telegram") == \
        "Пробежки из Garmin не учтены: в Telegram они пока не передаются"
    assert telegram_bot.garmin_note("consent").startswith("Пробежки из Garmin не учтены")
    assert telegram_bot.garmin_note("provider").startswith("Пробежки из Garmin не учтены")
    assert telegram_bot.garmin_note(None) == ""
    assert telegram_bot.GARMIN_DATA_NOTE == "Ответ учитывает данные с устройств Garmin"
