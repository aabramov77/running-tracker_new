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
    # и код Y остаётся рабочим — на свободном аккаунте
    assert telegram_store_module.link_account(fake_bucket, 44, "stranger", other,
                                              "telegram:44") == "u2"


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


# ── бот: вебхук, команды, задачи (задачи 5.2–5.4) ────────────────────────────

import telegram_client


class FakeQueue:
    def __init__(self, fail=False):
        self.tasks = []
        self.fail = fail

    def enqueue(self, name, body):
        if self.fail:
            raise RuntimeError("tasks down")
        self.tasks.append((name, body))
        return True


@pytest.fixture
def bot_on(patched_api, monkeypatch):
    """Бот включён для всех; секрет вебхука стенда — «whs»."""
    import telegram_bot
    monkeypatch.setattr(telegram_bot, "TELEGRAM_MODE", "all")
    monkeypatch.setattr(patched_api, "TELEGRAM_WEBHOOK_SECRET", "whs")
    return telegram_bot


@pytest.fixture
def sent(monkeypatch):
    """Все отправки Bot API — в ящик: сообщения и «печатает…»."""
    box = {"messages": [], "actions": []}

    def fake_send(chat_id, text, html=False, http=None, token=None):
        box["messages"].append({"chat_id": chat_id, "text": text, "html": html})
        return {"message_id": len(box["messages"])}

    def fake_action(chat_id, http=None, token=None):
        box["actions"].append(chat_id)
        return True

    monkeypatch.setattr(telegram_client, "send_message", fake_send)
    monkeypatch.setattr(telegram_client, "send_chat_action", fake_action)
    return box


@pytest.fixture
def queue(monkeypatch, bot_on):
    fake = FakeQueue()
    monkeypatch.setattr(bot_on, "_QUEUE", fake)
    return fake


@pytest.fixture
def task_token(monkeypatch):
    import gcp_rest
    monkeypatch.setattr(gcp_rest, "verify_task_token", lambda *a, **k: True)


@pytest.fixture
def llm(patched_api, fake_bucket, monkeypatch):
    """Модель подменена: вызовы — в список, ответы — из очереди."""
    patched_api.write_llm_config_version(fake_bucket, "openai", "gpt-test", "sk-test")
    calls, replies = [], []

    def fake(provider, model, api_key, system_prompt, user_prompt, effort=None,
             history=None):
        calls.append({"system": system_prompt, "user": user_prompt, "history": history})
        reply = replies.pop(0) if replies else _reply()
        if isinstance(reply, Exception):
            raise reply
        return reply

    monkeypatch.setattr(patched_api, "call_llm", fake)
    return {"calls": calls, "replies": replies}


def _update(text="/help", tg_id=42, chat_id=42, update_id=100, chat_type="private",
            username="runner"):
    message = {"message_id": 7, "chat": {"id": chat_id, "type": chat_type},
               "from": {"id": tg_id, "username": username}}
    if text is not None:
        message["text"] = text
    return {"update_id": update_id, "message": message}


def _webhook(api, update, secret="whs"):
    return api(FakeRequest("POST", "/telegram/webhook", json_body=update,
                           headers={"X-Telegram-Bot-Api-Secret-Token": secret}))


def _task(api, body):
    return api(FakeRequest("POST", "/telegram/tasks/turn", json_body=body))


def _link(telegram_store_module, fake_bucket, sub=SUB, tg_id=42, username="runner"):
    code, _ = telegram_store_module.issue_link_code(fake_bucket, sub, f"{sub}@x")
    telegram_store_module.link_account(fake_bucket, tg_id, username, code,
                                        f"telegram:{tg_id}")
    return code


def _texts(sent):
    return [m["text"] for m in sent["messages"]]


# ── сценарии спеки telegram-bot: команды и отказы (задача 5.2) ────────────────

def test_group_chat_gets_no_answer(api, bot_on, sent, queue):
    """Сценарий «Бота добавили в группу»: бот молчит, задачи нет."""
    assert _webhook(api, _update(text="вопрос", chat_type="group"))[1] == 200
    assert sent["messages"] == [] and queue.tasks == []


def test_stranger_who_found_the_bot_alone_is_invited_to_the_site(api, bot_on, sent, queue):
    """Сценарий «Пользователь нашёл бота сам»: без привязки — приглашение,
    модель не вызывается, задачи нет."""
    assert _webhook(api, _update(text="/start"))[1] == 200
    assert _webhook(api, _update(text="Привет!"))[1] == 200
    assert all(text.startswith("Чтобы пользоваться ботом") for text in _texts(sent))
    assert queue.tasks == []


def test_successful_link_by_code(api, bot_on, sent, queue, telegram_store_module,
                                  fake_bucket):
    """Сценарий «Успешная привязка»: свежая ссылка — аккаунт привязан, бот
    отвечает приветствием с примерами вопросов и списком команд."""
    code, _ = telegram_store_module.issue_link_code(fake_bucket, SUB, "a@x")
    assert _webhook(api, _update(text=f"/start {code}"))[1] == 200
    assert telegram_store_module.linked_sub(fake_bucket, 42) == SUB
    (answer,) = _texts(sent)
    assert answer.startswith("Готово, аккаунт привязан.")
    assert "Можно завтра лёгкие 8 км?" in answer and "/last" in answer
    assert queue.tasks == []


def test_expired_link_is_rejected(api, bot_on, sent, fake_bucket,
                                  telegram_store_module):
    """Сценарий «Ссылка устарела»: бот советует получить новую в профиле."""
    code = _seed_code(telegram_store_module, fake_bucket, SUB, "2020-01-01T00:00:00Z")
    assert _webhook(api, _update(text=f"/start {code}"))[1] == 200
    assert _texts(sent) == ["Ссылка устарела. Получите новую в профиле на сайте"]
    assert telegram_store_module.linked_sub(fake_bucket, 42) is None


def test_used_link_is_rejected_and_changes_nothing(api, bot_on, sent, queue,
                                                    telegram_store_module, fake_bucket):
    """Повторный /start с тем же кодом — «Эта ссылка уже использована»."""
    code = _link(telegram_store_module, fake_bucket)
    assert _webhook(api, _update(text=f"/start {code}"))[1] == 200
    assert _texts(sent) == ["Эта ссылка уже использована"]
    assert telegram_store_module.read_link(fake_bucket, SUB)["version"] == 1


def test_account_busy_for_another_user_is_refused(api, bot_on, sent, queue,
                                                   telegram_store_module, fake_bucket):
    """Сценарий «Аккаунт Telegram занят»: привязка к прежнему владельцу
    не меняется, код второго пользователя не сжигается."""
    _link(telegram_store_module, fake_bucket, sub=SUB, tg_id=42)
    other, _ = telegram_store_module.issue_link_code(fake_bucket, "u2", "b@x")
    assert _webhook(api, _update(text=f"/start {other}"))[1] == 200
    assert _texts(sent) == ["Этот Telegram уже привязан к другому аккаунту. "
                            "Сначала отвяжите его там"]
    assert telegram_store_module.linked_sub(fake_bucket, 42) == SUB
    assert telegram_store_module.read_link(fake_bucket, "u2") is None


def test_unlink_from_the_bot(api, bot_on, sent, telegram_store_module, fake_bucket):
    """Сценарий «Отвязка из бота»: команда без подтверждения, разборы из
    Telegram на сайте остаются."""
    ai = __import__("ai_coach_store")
    _link(telegram_store_module, fake_bucket)
    thread = ai.create_ai_thread(fake_bucket, SUB, "Telegram · 18.12.2026",
                                 channel="telegram")
    ai.append_ai_message(fake_bucket, SUB, thread["id"], "athlete", "вопрос")

    assert _webhook(api, _update(text="/unlink"))[1] == 200
    assert _texts(sent) == ["Аккаунт отвязан. Подключить снова можно в профиле на сайте"]
    assert telegram_store_module.linked_sub(fake_bucket, 42) is None
    assert ai.read_ai_thread(fake_bucket, SUB, thread["id"]) is not None


@pytest.mark.real_terms
def test_new_terms_revision_suspends_the_bot(api, bot_on, sent, queue, llm,
                                             telegram_store_module, fake_bucket):
    """Сценарий «Вышла новая редакция соглашения»: ответ с причиной, модель
    не вызывается, суточный счётчик не меняется, привязка остаётся."""
    import terms_store
    _link(telegram_store_module, fake_bucket)
    terms_store.accept(fake_bucket, SUB, "old-revision", "a@x")

    assert _webhook(api, _update(text="Можно завтра 10 км?"))[1] == 200
    (answer,) = _texts(sent)
    assert answer.startswith("Доступ приостановлен: зайдите на сайт")
    assert "соглашения" in answer
    assert llm["calls"] == [] and queue.tasks == []
    assert patched_usage_count(fake_bucket) == 0
    assert telegram_store_module.linked_sub(fake_bucket, 42) == SUB


def patched_usage_count(fake_bucket):
    import storage
    return storage.read_advice_usage(fake_bucket, SUB).get("count", 0)


def test_usage_reports_the_day_counter(api, bot_on, sent, queue, storage_module,
                                       fake_bucket, telegram_store_module):
    """Сценарий «Остаток лимита»: «Сегодня использовано 7 из 30» — без
    расхода попытки."""
    _link(telegram_store_module, fake_bucket)
    for _ in range(7):
        storage_module.reserve_advice_usage(fake_bucket, SUB, limit=10 ** 6)
    assert _webhook(api, _update(text="/usage"))[1] == 200
    assert _texts(sent) == ["Сегодня использовано 7 из 30"]
    assert patched_usage_count(fake_bucket) == 7


def test_voice_message_is_not_understood(api, bot_on, sent, queue, telegram_store_module,
                                         fake_bucket):
    """Сценарий «Голосовое сообщение»: «Пока понимаю только текст»."""
    _link(telegram_store_module, fake_bucket)
    update = _update(text=None, tg_id=42)
    update["message"]["voice"] = {"duration": 3}
    assert _webhook(api, update)[1] == 200
    assert _texts(sent) == ["Пока понимаю только текст"]


def test_unknown_command_and_help_list_the_commands(api, bot_on, sent, queue,
                                                     telegram_store_module, fake_bucket):
    _link(telegram_store_module, fake_bucket)
    assert _webhook(api, _update(text="/что-то"))[1] == 200
    assert _webhook(api, _update(text="/help"))[1] == 200
    for text in _texts(sent):
        assert "/new —" in text and "/unlink —" in text
    assert queue.tasks == []


def test_too_long_question_is_refused_without_a_task(api, bot_on, sent, queue,
                                                      telegram_store_module, fake_bucket):
    _link(telegram_store_module, fake_bucket)
    assert _webhook(api, _update(text="в" * 2001))[1] == 200
    assert _texts(sent) == ["Слишком длинно, сократите до 2000 символов"]
    assert queue.tasks == []


def test_new_command_starts_a_thread_once(api, bot_on, sent, queue,
                                          telegram_store_module, fake_bucket):
    """Сценарий «Новый разбор»: /new заводит пустой разбор; повторный /new,
    пока в нём нет реплик, — тот же ответ без второго разбора."""
    import telegram_bot
    _link(telegram_store_module, fake_bucket)
    assert _webhook(api, _update(text="/new"))[1] == 200
    thread = telegram_bot.current_telegram_thread(fake_bucket, SUB)
    assert thread["title"].startswith("Telegram · ")
    assert _webhook(api, _update(text="/new", update_id=101))[1] == 200
    assert _texts(sent) == ["Начат новый разбор"] * 2
    threads = [n for n in fake_bucket._store if n.endswith("/thread.json")
               and json.loads(fake_bucket._store[n]).get("channel") == "telegram"]
    assert len(threads) == 1


def test_failed_enqueue_answers_500(api, bot_on, sent, monkeypatch,
                                     telegram_store_module, fake_bucket):
    _link(telegram_store_module, fake_bucket)
    monkeypatch.setattr(bot_on, "_QUEUE", FakeQueue(fail=True))
    assert _webhook(api, _update(text="Вопрос"))[1] == 500


# ── разбор Telegram (задача 5.3) ───────────────────────────────────────────────

def test_first_question_creates_the_telegram_thread(api, bot_on, queue, task_token,
                                                     llm, sent, telegram_store_module,
                                                     fake_bucket):
    """Сценарий «Первый вопрос в боте»: заводится разбор «Telegram · дата»,
    вопрос и ответ идут в него и видны на сайте с каналом telegram."""
    _link(telegram_store_module, fake_bucket)
    assert _webhook(api, _update(text="Можно завтра лёгкие 10?", update_id=500))[1] == 200
    (name, body), = queue.tasks
    assert name == "tg-500" and body["text"] == "Можно завтра лёгкие 10?"

    assert _task(api, body)[1] == 200
    view = json.loads(api(FakeRequest("GET", "/ai-coach/threads"))[0])
    (thread,) = view["threads"]
    assert thread["title"].startswith("Telegram · ")
    assert thread["channel"] == "telegram"
    opened = json.loads(api(FakeRequest("GET", f"/ai-coach/threads/{thread['id']}"))[0])
    question, answer = opened["messages"]
    assert question["channel"] == "telegram" and answer["channel"] == "telegram"
    assert question["telegram_update_id"] == 500
    assert question["role"] == "athlete" and answer["role"] == "ai"
    assert view["usage"]["count"] == 1


def test_hidden_thread_is_not_current_any_more(api, bot_on, queue, task_token, llm,
                                               sent, telegram_store_module, fake_bucket):
    """Сценарий «Разбор скрыт на сайте»: следующий вопрос идёт в новый разбор."""
    _link(telegram_store_module, fake_bucket)
    _webhook(api, _update(text="первый", update_id=500))
    assert _task(api, queue.tasks[-1][1])[1] == 200
    api(FakeRequest("POST", "/ai-coach/threads/"
                    + current_thread_id(fake_bucket) + "/archive"))

    _webhook(api, _update(text="второй", update_id=501))
    assert _task(api, queue.tasks[-1][1])[1] == 200
    threads = json.loads(api(FakeRequest("GET", "/ai-coach/threads"))[0])["threads"]
    assert len(threads) == 1                       # скрытый в списке не виден
    messages = json.loads(api(FakeRequest(
        "GET", f"/ai-coach/threads/{threads[0]['id']}"))[0])["messages"]
    assert [m["text"] for m in messages] == ["второй", "Ок."]


def current_thread_id(fake_bucket):
    import ai_coach_store
    return ai_coach_store.current_telegram_thread(fake_bucket, SUB)["id"]


def test_new_command_routes_the_next_question_to_the_new_thread(
        api, bot_on, queue, task_token, llm, sent, telegram_store_module, fake_bucket):
    """Сценарий «Новый разбор»: после /new вопрос идёт в новый разбор,
    прежний остаётся на сайте без изменений."""
    _link(telegram_store_module, fake_bucket)
    _webhook(api, _update(text="старый вопрос", update_id=500))
    assert _task(api, queue.tasks[-1][1])[1] == 200
    old_id = current_thread_id(fake_bucket)

    _webhook(api, _update(text="/new", update_id=501))
    _webhook(api, _update(text="новый вопрос", update_id=502))
    assert _task(api, queue.tasks[-1][1])[1] == 200

    assert current_thread_id(fake_bucket) != old_id
    old = json.loads(api(FakeRequest("GET", f"/ai-coach/threads/{old_id}"))[0])["messages"]
    assert [m["text"] for m in old] == ["старый вопрос", "Ок."]


# ── обработчик задачи: ход и идемпотентность (задача 5.4) ─────────────────────

def test_question_from_telegram_is_visible_on_the_site(api, bot_on, queue, task_token,
                                                        llm, sent, telegram_store_module,
                                                        fake_bucket):
    """Сценарий «Вопрос из Telegram виден на сайте»: общий суточный счётчик
    вырос на одно сообщение, ответ пришёл в чат."""
    _link(telegram_store_module, fake_bucket)
    _webhook(api, _update(text="Можно завтра лёгкие 10?", update_id=600))
    assert _task(api, queue.tasks[-1][1])[1] == 200
    assert llm["calls"][0]["user"] == "Можно завтра лёгкие 10?"
    assert sent["actions"] == [42]                       # «печатает…» перед ответом
    assert _texts(sent) == ["Ок."]
    assert patched_usage_count(fake_bucket) == 1


def test_last_command_reviews_the_latest_run(api, bot_on, queue, task_token, llm,
                                              sent, storage_module, fake_bucket,
                                              telegram_store_module):
    """Сценарий «Разбор последней пробежки»: подпись до ответа, вопрос и
    пробежка в фокусе модели; без текста — «Разбери эту тренировку»."""
    _link(telegram_store_module, fake_bucket)
    api(FakeRequest("POST", "/", json_body={"id": 1, "date": "2026-12-10", "dist": 14.2,
                                            "type": "long", "time": "1:20:00"}))
    _webhook(api, _update(text="/last как темп?", update_id=601))
    name, body = queue.tasks[-1]
    assert body["last"] is True and body["text"] == "как темп?"

    assert _task(api, body)[1] == 200
    assert "Разбираю пробежку: Длительный 14.2 км · 2026-12-10" in _texts(sent)
    assert llm["calls"][0]["user"] == "как темп?"
    assert "2026-12-10" in llm["calls"][0]["system"]

    _webhook(api, _update(text="/last", update_id=602))
    assert _task(api, queue.tasks[-1][1])[1] == 200
    assert llm["calls"][1]["user"] == "Разбери эту тренировку"


def test_last_on_a_garmin_run_is_refused_without_spending(api, bot_on, queue, task_token,
                                                           llm, sent, storage_module,
                                                           fake_bucket,
                                                           telegram_store_module):
    """Сценарий «/last на пробежке из Garmin»: отказ без хода, попытка не
    расходуется, модель не вызывается."""
    _link(telegram_store_module, fake_bucket)
    storage_module.save_run(fake_bucket, SUB, {"id": 9, "date": "2026-12-15", "dist": 10.0},
                            origin={"source": "garmin", "garmin_activity_id": "x"})
    _webhook(api, _update(text="/last", update_id=603))
    assert _task(api, queue.tasks[-1][1])[1] == 200
    assert _texts(sent)[-1].startswith("Пробежки из Garmin в Telegram пока не разбираются")
    assert llm["calls"] == [] and patched_usage_count(fake_bucket) == 0


def test_last_on_a_garmin_run_carries_the_attribution(api, bot_on, queue, task_token, llm,
                                                      sent, storage_module, fake_bucket,
                                                      monkeypatch, telegram_store_module,
                                                      garmin_store_module):
    """Сценарий «Разбор последней пробежки из Garmin» (спека telegram-bot):
    флаг включён, согласие есть — в конце строки атрибуция «Garmin [модель]»."""
    import garmin_store
    _link(telegram_store_module, fake_bucket)
    garmin_store.write_consent(fake_bucket, SUB, True, "2026-12-12", "athlete")
    storage_module.save_run(fake_bucket, SUB,
                            {"id": 9, "date": "2026-12-14", "dist": 14.2, "type": "long",
                             "time": "1:20:00", "pace": "5:38", "feel": "good"},
                            origin={"source": "garmin", "garmin_activity_id": "1",
                                    "device": "Forerunner 965"})
    monkeypatch.setattr(bot_on, "TELEGRAM_GARMIN", "on")
    _webhook(api, _update(text="/last", update_id=613))
    assert _task(api, queue.tasks[-1][1])[1] == 200
    assert "Разбираю пробежку: Длительный 14.2 км · 2026-12-14 · Garmin Forerunner 965" \
        in _texts(sent)
    assert llm["calls"][0]["user"] == "Разбери эту тренировку"


def test_flag_off_notes_that_garmin_runs_are_excluded(api, bot_on, queue, task_token,
                                                       llm, sent, storage_module,
                                                       fake_bucket, monkeypatch,
                                                       telegram_store_module,
                                                       garmin_store_module):
    """Сценарий «Флаг выключен»: пробежки Garmin не в контексте, под ответом
    пометка с причиной telegram."""
    import garmin_store
    _link(telegram_store_module, fake_bucket)
    garmin_store.write_consent(fake_bucket, SUB, True, "2026-12-12", "athlete")
    storage_module.save_run(fake_bucket, SUB, {"id": 7, "date": "2026-12-14", "dist": 12.0,
                                               "type": "easy"},
                            origin={"source": "garmin", "garmin_activity_id": "1"})
    monkeypatch.setattr(bot_on, "TELEGRAM_GARMIN", "")
    _webhook(api, _update(text="Как неделя?", update_id=604))
    assert _task(api, queue.tasks[-1][1])[1] == 200
    assert "2026-12-14" not in llm["calls"][0]["system"]
    assert _texts(sent) == ["Ок.", "Пробежки из Garmin не учтены: "
                                "в Telegram они пока не передаются"]


def test_flag_on_takes_garmin_runs_and_notes_that(api, bot_on, queue, task_token, llm,
                                                  sent, storage_module, fake_bucket,
                                                  monkeypatch, telegram_store_module,
                                                  garmin_store_module):
    """Сценарий «Флаг включён»: с согласием данные Garmin входят в ход, ответ
    подписан строкой про устройства Garmin."""
    import garmin_store
    _link(telegram_store_module, fake_bucket)
    garmin_store.write_consent(fake_bucket, SUB, True, "2026-12-12", "athlete")
    storage_module.save_run(fake_bucket, SUB, {"id": 7, "date": "2026-12-14", "dist": 12.0,
                                               "type": "easy"},
                            origin={"source": "garmin", "garmin_activity_id": "1"})
    monkeypatch.setattr(bot_on, "TELEGRAM_GARMIN", "on")
    _webhook(api, _update(text="Как неделя?", update_id=605))
    assert _task(api, queue.tasks[-1][1])[1] == 200
    assert "2026-12-14" in llm["calls"][0]["system"]
    assert _texts(sent)[-1] == "Ответ учитывает данные с устройств Garmin"


def test_limit_ended_is_a_phrase_not_an_error(api, bot_on, queue, task_token, llm,
                                              sent, storage_module, fake_bucket,
                                              telegram_store_module):
    """Сценарий «Лимит исчерпан»: 31-й вопрос — фраза про счётчик, модель
    не вызывается."""
    _link(telegram_store_module, fake_bucket)
    for _ in range(30):
        storage_module.reserve_advice_usage(fake_bucket, SUB, limit=10 ** 6)
    _webhook(api, _update(text="ещё вопросик", update_id=606))
    assert _task(api, queue.tasks[-1][1])[1] == 200
    assert _texts(sent) == ["На сегодня сообщения закончились (30 из 30). "
                            "Счётчик обнулится в 03:00 по Москве"]
    assert llm["calls"] == []


def test_repeated_delivery_only_resends_the_recorded_answer(api, bot_on, queue,
                                                             task_token, llm, sent,
                                                             telegram_store_module,
                                                             fake_bucket):
    """Сценарий «Telegram повторил доставку»: повтор задачи после записанного
    хода только отправляет ответ, счётчик +1, модель — один вызов."""
    _link(telegram_store_module, fake_bucket)
    _webhook(api, _update(text="двойной вопрос", update_id=607))
    body = queue.tasks[-1][1]
    assert _task(api, body)[1] == 200
    assert _task(api, body)[1] == 200
    assert len(llm["calls"]) == 1
    assert _texts(sent) == ["Ок.", "Ок."]
    assert patched_usage_count(fake_bucket) == 1


def test_model_failure_returns_the_attempt_and_answers_200(api, bot_on, queue,
                                                           task_token, llm, sent,
                                                           telegram_store_module,
                                                           fake_bucket):
    """Сбой модели: фраза пользователю, попытка возвращена, задача — 200,
    чтобы Cloud Tasks не повторял бесполезно."""
    _link(telegram_store_module, fake_bucket)
    llm["replies"].append(RuntimeError("timeout"))
    _webhook(api, _update(text="вопрос", update_id=608))
    assert _task(api, queue.tasks[-1][1])[1] == 200
    assert _texts(sent) == ["Тренер сейчас не может ответить, попробуйте позже"]
    assert patched_usage_count(fake_bucket) == 0


def test_send_failure_answers_500_and_the_retry_only_resends(api, bot_on, queue,
                                                             task_token, llm,
                                                             monkeypatch, fake_bucket,
                                                             telegram_store_module):
    """Сбой отправки — 500: Cloud Tasks повторит, повтор найдёт записанный
    ход и второй ход не сделает."""
    _link(telegram_store_module, fake_bucket)
    _webhook(api, _update(text="вопрос", update_id=609))
    body = queue.tasks[-1][1]

    def broken(chat_id, text, html=False, http=None, token=None):
        raise telegram_client.TelegramError(429, "telegram sendMessage failed", retry=True)

    monkeypatch.setattr(telegram_client, "send_message", broken)
    assert _task(api, body)[1] == 500
    assert len(llm["calls"]) == 1 and patched_usage_count(fake_bucket) == 1

    box = []

    def ok(chat_id, text, html=False, http=None, token=None):
        box.append(text)
        return {"message_id": 1}

    monkeypatch.setattr(telegram_client, "send_message", ok)
    assert _task(api, body)[1] == 200
    assert box == ["Ок."] and len(llm["calls"]) == 1
    assert patched_usage_count(fake_bucket) == 1


def test_admin_mode_denies_a_regular_user(api, bot_on, sent, queue, llm,
                                           telegram_store_module, fake_bucket, monkeypatch):
    """Сценарий «Режим admin»: обычному пользователю бот недоступен, без
    обращения к модели."""
    monkeypatch.setattr(bot_on, "TELEGRAM_MODE", "admin")
    _link(telegram_store_module, fake_bucket)
    assert _webhook(api, _update(text="вопрос"))[1] == 200
    (answer,) = _texts(sent)
    assert answer.startswith("Доступ приостановлен: зайдите на сайт")
    assert "недоступен" in answer
    assert llm["calls"] == [] and queue.tasks == []


# ── маршруты профиля (задача 6.1) ──────────────────────────────────────────────

import datetime as dt


def _profile_routes(api, monkeypatch, mode="all", bot="run_helper_bot"):
    import telegram_bot
    monkeypatch.setattr(telegram_bot, "TELEGRAM_MODE", mode)
    monkeypatch.setattr(__import__("api"), "TELEGRAM_BOT_USERNAME", bot)
    return telegram_bot


def test_off_mode_hides_the_profile_routes_and_the_me_flag(api, patched_api):
    """Сценарий «Режим off»: маршруты профиля — 404, в /me поля telegram нет."""
    body, code, _ = api(FakeRequest("GET", "/telegram"))
    assert code == 404
    assert api(FakeRequest("POST", "/telegram/link"))[1] == 404
    assert api(FakeRequest("POST", "/telegram/unlink"))[1] == 404
    assert json.loads(api(FakeRequest("GET", "/me"))[0])["telegram"] is False


def test_admin_mode_hides_the_routes_from_a_regular_user(api, patched_api, monkeypatch):
    """Сценарий «Режим admin»: обычному пользователю — 404 и telegram: false,
    администратору маршруты открыты."""
    _profile_routes(api, monkeypatch, mode="admin")
    assert api(FakeRequest("GET", "/telegram"))[1] == 404
    assert api(FakeRequest("POST", "/telegram/link"))[1] == 404
    assert json.loads(api(FakeRequest("GET", "/me"))[0])["telegram"] is False

    admin = {"sub": "admin-sub", "email": "aabramov77@gmail.com"}
    assert api(FakeRequest("GET", "/telegram"), **admin)[1] == 200
    assert json.loads(api(FakeRequest("GET", "/me"), **admin)[0])["telegram"] is True


def test_without_a_link_the_status_is_empty(api, patched_api, monkeypatch):
    """Сценарий «Привязки нет» + «Данные Garmin в боте выключены»: linked
    false, имени и времени нет, бот назван, garmin false."""
    _profile_routes(api, monkeypatch)
    body, code, _ = api(FakeRequest("GET", "/telegram"))
    assert code == 200
    assert json.loads(body) == {"linked": False, "username": None, "linked_at": None,
                                "bot": "run_helper_bot", "garmin": False}


def test_telegram_status_reports_the_garmin_flag(api, patched_api, monkeypatch):
    """Поле garmin из GET /telegram — флаг стенда TELEGRAM_GARMIN: по нему
    профиль решает, показывать ли строку про пробежки Garmin."""
    _profile_routes(api, monkeypatch)
    body, _, _ = api(FakeRequest("GET", "/telegram"))
    assert json.loads(body)["garmin"] is False
    monkeypatch.setattr(patched_api, "TELEGRAM_GARMIN", "on")
    body, _, _ = api(FakeRequest("GET", "/telegram"))
    assert json.loads(body)["garmin"] is True


def test_linked_status_names_the_account_and_the_date(api, patched_api, monkeypatch,
                                                      telegram_store_module, fake_bucket):
    """Сценарий «Привязанный пользователь открывает профиль» (данные для
    «Подключён: @runner с 18.12.2026»)."""
    _profile_routes(api, monkeypatch)
    code, _ = telegram_store_module.issue_link_code(fake_bucket, SUB, "a@x")
    telegram_store_module.link_account(fake_bucket, 42, "runner", code, "telegram:42")
    body, code, _ = api(FakeRequest("GET", "/telegram"))
    status = json.loads(body)
    assert status["linked"] is True and status["username"] == "@runner"
    assert dt.datetime.fromisoformat(status["linked_at"].replace("Z", "+00:00"))


def test_link_route_issues_a_one_time_url(api, patched_api, monkeypatch, fake_bucket,
                                           telegram_store_module):
    """Сценарий «Получение ссылки»: URL вида https://t.me/<бот>?start=<32
    символа>, срок — через 10 минут; в бакете только хеш кода."""
    _profile_routes(api, monkeypatch)
    body, code, _ = api(FakeRequest("POST", "/telegram/link"))
    assert code == 201
    issued = json.loads(body)
    url, expires_at = issued["url"], issued["expires_at"]
    prefix = "https://t.me/run_helper_bot?start="
    assert url.startswith(prefix) and len(url[len(prefix):]) == 32
    moment = dt.datetime.fromisoformat(expires_at.replace("Z", "+00:00")).replace(tzinfo=None)
    assert dt.timedelta(seconds=540) < moment - dt.datetime.utcnow() \
        <= dt.timedelta(seconds=600)
    # код по ссылке находит своего пользователя, открытого кода в бакете нет
    code_value = url[len(prefix):]
    assert telegram_store_module.read_code(fake_bucket, code_value)["sub"] == SUB
    assert all(code_value not in raw.decode("utf-8") for raw in fake_bucket._store.values())


def test_unlink_from_the_profile_writes_versions_and_notifies_the_chat(
        api, patched_api, monkeypatch, telegram_store_module, fake_bucket, sent):
    """Отвязка из профиля: новые версии обеих записей, сообщение в чат."""
    _profile_routes(api, monkeypatch)
    code, _ = telegram_store_module.issue_link_code(fake_bucket, SUB, "a@x")
    telegram_store_module.link_account(fake_bucket, 42, "runner", code, "telegram:42")

    body, code_, _ = api(FakeRequest("POST", "/telegram/unlink"))
    assert code_ == 200 and json.loads(body) == {"linked": False}
    assert telegram_store_module.linked_sub(fake_bucket, 42) is None
    assert telegram_store_module.read_link(fake_bucket, SUB)["version"] == 2
    assert telegram_store_module.read_state_record(
        fake_bucket, telegram_store_module.p_telegram_account_manifest(42))["version"] == 2
    assert [m["chat_id"] for m in sent["messages"]] == [42]
    assert sent["messages"][0]["text"] == "Аккаунт отвязан. " \
                                          "Подключить снова можно в профиле на сайте"


def test_unlink_survives_a_chat_delivery_failure(api, patched_api, monkeypatch,
                                                  telegram_store_module, fake_bucket,
                                                  monkeypatch_to_fail_send):
    """Сбой отправки сообщения в чат отвязку не отменяет."""
    _profile_routes(api, monkeypatch)
    code, _ = telegram_store_module.issue_link_code(fake_bucket, SUB, "a@x")
    telegram_store_module.link_account(fake_bucket, 42, "runner", code, "telegram:42")
    monkeypatch_to_fail_send()

    assert api(FakeRequest("POST", "/telegram/unlink"))[1] == 200
    assert telegram_store_module.linked_sub(fake_bucket, 42) is None


@pytest.fixture
def monkeypatch_to_fail_send(monkeypatch):
    def fail():
        def broken(chat_id, text, html=False, http=None, token=None):
            raise telegram_client.TelegramError(429, "telegram sendMessage failed",
                                                retry=True)
        monkeypatch.setattr(telegram_client, "send_message", broken)
    return fail


# ── исправления по ревью кода (группа 10) ──────────────────────────────────────

from pathlib import Path

REPO = Path(__file__).resolve().parent.parent


def test_account_after_interrupted_relink_is_free_for_a_new_owner(
        telegram_store_module, fake_bucket, monkeypatch):
    """Сценарий «Аккаунт после прерванной перепривязки»: сбой закрытия индекса
    прежнего аккаунта оставил «хвост», но правило привязки (обе записи) его
    не считает — аккаунт свободен, а прежний владелец остаётся на втором."""
    first, _ = telegram_store_module.issue_link_code(fake_bucket, SUB, "a@x")
    telegram_store_module.link_account(fake_bucket, 42, "runner", first, "telegram:42")
    second, _ = telegram_store_module.issue_link_code(fake_bucket, SUB, "a@x")
    real = telegram_store_module.write_state_record

    def failing(bucket, manifest_path, ver_path, state, author, reason, guard=None):
        if manifest_path == telegram_store_module.p_telegram_account_manifest(42) \
                and state.get("status") == "unlinked":
            raise RuntimeError("сбой при закрытии прежнего индекса")
        return real(bucket, manifest_path, ver_path, state, author, reason, guard=guard)

    monkeypatch.setattr(telegram_store_module, "write_state_record", failing)
    with pytest.raises(RuntimeError):
        telegram_store_module.link_account(fake_bucket, 43, "runner", second,
                                           "telegram:43")
    monkeypatch.setattr(telegram_store_module, "write_state_record", real)

    # X уже на втором аккаунте; «хвост» в индексе первого привязкой не считается
    assert telegram_store_module.linked_sub(fake_bucket, 43) == SUB
    assert telegram_store_module.linked_sub(fake_bucket, 42) is None

    # аккаунт 42 свободен: Y привязывает его своим кодом
    code_y, _ = telegram_store_module.issue_link_code(fake_bucket, "u2", "b@x")
    assert telegram_store_module.link_account(fake_bucket, 42, "stranger", code_y,
                                              "telegram:42") == "u2"
    assert telegram_store_module.linked_sub(fake_bucket, 42) == "u2"
    assert telegram_store_module.linked_sub(fake_bucket, 43) == SUB


def test_current_telegram_thread_reads_cards_lazily(ai_coach_store_module, fake_bucket,
                                                     monkeypatch):
    """Карточки читаются по одной, от новой к старой, до первого telegram:
    у активного пользователя карточек десятки, а нужна обычно первая."""
    real, reads = ai_coach_store_module._read_json, []

    def counting(bucket, path):
        reads.append(path)
        return real(bucket, path)

    monkeypatch.setattr(ai_coach_store_module, "_read_json", counting)
    for i in range(10):                     # разборы с сайта — новее
        tid = f"20261218T1100000000{i:02d}-{i:08x}"
        put_json(fake_bucket, ai_coach_store_module.p_ai_thread(SUB, tid),
                 {"id": tid, "kind": "general", "channel": "web", "title": "сайт",
                  "status": "active", "created_at": "2026-12-18T11:00:00Z",
                  "created_by": "a@x"})
    tg = "20261218T090000000000-0000000a"
    put_json(fake_bucket, ai_coach_store_module.p_ai_thread(SUB, tg),
             {"id": tg, "kind": "general", "channel": "telegram",
              "title": "Telegram · 18.12.2026", "status": "active",
              "created_at": "2026-12-18T09:00:00Z", "created_by": "telegram:42"})

    card = ai_coach_store_module.current_telegram_thread(fake_bucket, SUB)
    assert card["id"] == tg
    assert len(reads) == 11                 # десять «сайтовых» и один telegram


def test_storage_failure_repeats_and_farewells_on_the_last_attempt(
        api, patched_api, bot_on, queue, task_token, llm, sent,
        telegram_store_module, fake_bucket, monkeypatch):
    """Сценарий «Сбой сервиса на всех попытках»: сбой сборки — 500 без
    сообщения пользователю; на последней попытке очереди — фраза и 200,
    иначе после всех повторов не пришло бы ничего."""
    _link(telegram_store_module, fake_bucket)
    _webhook(api, _update(text="вопрос", update_id=700))
    body = queue.tasks[-1][1]

    def broken(*args, **kwargs):
        raise patched_api.StorageBusy()

    monkeypatch.setattr(patched_api, "build_ai_turn", broken)

    response = api(FakeRequest("POST", "/telegram/tasks/turn", json_body=body))
    assert response[1] == 500 and _texts(sent) == []

    response = api(FakeRequest("POST", "/telegram/tasks/turn", json_body=body,
                               headers={"X-CloudTasks-TaskRetryCount": "4"}))
    assert response[1] == 200
    assert _texts(sent) == ["Тренер сейчас не может ответить, попробуйте позже"]


def test_send_message_shares_one_http_client(monkeypatch):
    """Клиент Bot API — один на модуль (design, решение 4): новый на каждое
    сообщение копил бы незакрытые соединения."""
    import telegram_client
    made = []

    class FakeClient:
        def __init__(self, timeout=None):
            made.append(self)

        def post(self, url, **kwargs):
            return TgResponse(200, {"ok": True, "result": {}})

    monkeypatch.setattr(telegram_client.httpx, "Client", FakeClient, raising=False)
    monkeypatch.setattr(telegram_client, "_HTTP", None)
    telegram_client.send_message(1, "первое", token="t")
    telegram_client.send_message(2, "второе", token="t")
    assert len(made) == 1


def test_task_attempts_limit_is_shared_by_config_and_deploy():
    """Предел попыток из config равен --max-attempts очереди в DEPLOY.md:
    на последней попытке обработчик прощается с пользователем."""
    import config
    assert config.TELEGRAM_TASK_MAX_ATTEMPTS == 5
    deploy_md = (REPO / "DEPLOY.md").read_text(encoding="utf-8")
    assert f"--max-attempts={config.TELEGRAM_TASK_MAX_ATTEMPTS}" in deploy_md
    assert "TELEGRAM_TASK_MAX_ATTEMPTS" in deploy_md
